//! Modular image decoding (Annex H), ported from libjxl.
//!
//! Pixels are reconstructed exactly because MA tree contexts depend on
//! them; inverse transforms are only applied where later sections need
//! the values (VarDCT LF coefficients and HF metadata).

use crate::entropy::{Code, Stream};
use crate::sections::FrameState;
use crate::trace::{R, Reader, c, d};

const MAX_TREE_SIZE: u64 = 1 << 22;
const NUM_NONREF_PROPS: usize = 16;
const WP_PROP: usize = 15;
const PRED_WEIGHTED: u32 = 6;

#[derive(Debug, Clone, Default)]
pub struct Channel {
    pub w: usize,
    pub h: usize,
    pub hshift: i32,
    pub vshift: i32,
    pub data: Vec<i32>,
}

impl Channel {
    pub fn new(w: usize, h: usize, hshift: i32, vshift: i32) -> Self {
        Channel { w, h, hshift, vshift, data: Vec::new() }
    }

    fn alloc(&mut self) {
        self.data = vec![0; self.w * self.h];
    }

    #[inline]
    pub fn at(&self, x: usize, y: usize) -> i32 {
        self.data[y * self.w + x]
    }

    fn same_shape(&self, o: &Channel) -> bool {
        self.w == o.w && self.h == o.h && self.hshift == o.hshift && self.vshift == o.vshift
    }
}

#[derive(Debug, Clone, Copy)]
pub struct WpHeader {
    p1c: i64,
    p2c: i64,
    p3c: [i64; 5],
    w: [u32; 4],
}

impl Default for WpHeader {
    fn default() -> Self {
        WpHeader { p1c: 16, p2c: 10, p3c: [7, 7, 7, 0, 0], w: [0xd, 0xc, 0xc, 0xc] }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct SqueezeParams {
    horizontal: bool,
    in_place: bool,
    begin_c: u32,
    num_c: u32,
}

#[derive(Debug, Clone)]
pub enum Transform {
    Rct { begin_c: u32, rct_type: u32 },
    Palette { begin_c: u32, num_c: u32, nb_colors: u32, nb_deltas: u32, predictor: u32 },
    Squeeze(Vec<SqueezeParams>),
}

#[derive(Debug, Clone, Default)]
pub struct Image {
    pub channels: Vec<Channel>,
    pub nb_meta: usize,
    pub bitdepth: u32,
    pub transforms: Vec<Transform>,
    pub wp: WpHeader,
    /// Set once `decode` has started reading entropy-coded channel data.
    pub streamed: bool,
}

#[derive(Debug, Clone, Copy)]
pub enum Node {
    Split { prop: usize, val: i32, left: usize, right: usize },
    Leaf { ctx: u32, pred: u32, offset: i32, mul: u32 },
}

#[derive(Debug, Clone, Default)]
pub struct Tree {
    pub nodes: Vec<Node>,
    num_props: usize,
    uses_wp: bool,
}

/// Modular state shared across the sections of a frame.
#[derive(Debug, Default)]
pub struct GlobalState {
    pub tree: Option<Tree>,
    pub code: Option<Code>,
    /// The global image after the meta-transforms of GlobalModular.
    pub full: Option<Image>,
}

pub struct Options {
    pub max_chan_size: usize,
    pub group_dim: usize,
}

impl Default for Options {
    fn default() -> Self {
        Options { max_chan_size: 0xFF_FFFF, group_dim: 0x1FFF_FFFF }
    }
}

pub fn unpack_signed(v: u32) -> i32 {
    ((v >> 1) as i32) ^ -((v & 1) as i32)
}

fn ceil_log2(x: u64) -> u32 {
    if x <= 1 { 0 } else { 64 - (x - 1).leading_zeros() }
}

// ---------------------------------------------------------------- headers

const BEGIN_C: [jxlt_asm::ast::Dist; 4] = [d(3, 0), d(6, 8), d(10, 72), d(13, 1096)];

fn wp_header(r: &mut Reader) -> R<WpHeader> {
    r.begin("WPHeader");
    let mut h = WpHeader::default();
    if !r.bool("all_default")? {
        h.p1c = r.bits_dec(5, "p1C")? as i64;
        h.p2c = r.bits_dec(5, "p2C")? as i64;
        for (i, n) in ["p3Ca", "p3Cb", "p3Cc", "p3Cd", "p3Ce"].iter().enumerate() {
            h.p3c[i] = r.bits_dec(5, n)? as i64;
        }
        for i in 0..4 {
            h.w[i] = r.bits_dec(4, &format!("w{i}"))? as u32;
        }
    }
    r.end();
    Ok(h)
}

fn transform(r: &mut Reader) -> R<Transform> {
    r.begin("Transform");
    let id = r.u32([c(0), c(1), c(2), c(3)], "id")?;
    let t = match id {
        0 => {
            r.note("RCT");
            let begin_c = r.u32(BEGIN_C, "begin_c")?;
            let rct_type = r.u32([c(6), d(2, 0), d(4, 2), d(6, 10)], "rct_type")?;
            if rct_type >= 42 {
                return r.invalid("invalid RCT type");
            }
            Transform::Rct { begin_c, rct_type }
        }
        1 => {
            r.note("Palette");
            let begin_c = r.u32(BEGIN_C, "begin_c")?;
            let num_c = r.u32([c(1), c(3), c(4), d(13, 1)], "num_c")?;
            let nb_colors = r.u32([d(8, 0), d(10, 256), d(12, 1280), d(16, 5376)], "nb_colors")?;
            let nb_deltas = r.u32([c(0), d(8, 1), d(10, 257), d(16, 1281)], "nb_deltas")?;
            let predictor = r.bits_dec(4, "d_pred")? as u32;
            if predictor >= 14 {
                return r.invalid("invalid palette predictor");
            }
            Transform::Palette { begin_c, num_c, nb_colors, nb_deltas, predictor }
        }
        2 => {
            r.note("Squeeze");
            let n = r.u32([c(0), d(4, 1), d(6, 9), d(8, 41)], "num_sq")?;
            let mut v = Vec::new();
            for _ in 0..n {
                r.begin("SqueezeParams");
                let horizontal = r.bool("horizontal")?;
                let in_place = r.bool("in_place")?;
                let begin_c = r.u32(BEGIN_C, "begin_c")?;
                let num_c = r.u32([c(1), c(2), c(3), d(4, 4)], "num_c")?;
                r.end();
                v.push(SqueezeParams { horizontal, in_place, begin_c, num_c });
            }
            Transform::Squeeze(v)
        }
        _ => return r.invalid("invalid transform ID"),
    };
    r.end();
    Ok(t)
}

// ---------------------------------------------------------------- meta-transforms

fn check_equal_channels(r: &Reader, img: &Image, c1: usize, c2: usize) -> R<()> {
    if c1 > img.channels.len() || c2 >= img.channels.len() || c2 < c1 {
        return r.invalid(format!("invalid channel range {c1}..{c2} ({} channels)", img.channels.len()));
    }
    if c1 < img.nb_meta && c2 >= img.nb_meta {
        return r.invalid("transform mixes meta and non-meta channels");
    }
    for ch in &img.channels[c1 + 1..=c2] {
        if !ch.same_shape(&img.channels[c1]) {
            return r.invalid("transform over channels of different shapes");
        }
    }
    Ok(())
}

fn default_squeeze(img: &Image) -> Vec<SqueezeParams> {
    let nb = img.channels.len() - img.nb_meta;
    let mut v = Vec::new();
    let first = &img.channels[img.nb_meta];
    let (mut w, mut h) = (first.w, first.h);
    if nb > 2 && img.channels[img.nb_meta + 1].w == w && img.channels[img.nb_meta + 1].h == h {
        let base = SqueezeParams { horizontal: true, in_place: false, begin_c: img.nb_meta as u32 + 1, num_c: 2 };
        v.push(base);
        v.push(SqueezeParams { horizontal: false, ..base });
    }
    let p = SqueezeParams { horizontal: false, in_place: true, begin_c: img.nb_meta as u32, num_c: nb as u32 };
    if w <= h && h > 8 {
        v.push(p);
        h = h.div_ceil(2);
    }
    while w > 8 || h > 8 {
        if w > 8 {
            v.push(SqueezeParams { horizontal: true, ..p });
            w = w.div_ceil(2);
        }
        if h > 8 {
            v.push(SqueezeParams { horizontal: false, ..p });
            h = h.div_ceil(2);
        }
    }
    v
}

fn check_squeeze(r: &Reader, p: &SqueezeParams, n: usize) -> R<(usize, usize)> {
    let c1 = p.begin_c as usize;
    let c2 = c1 + p.num_c as usize - 1;
    if c1 >= n || c2 >= n {
        return r.invalid("invalid squeeze channel range");
    }
    Ok((c1, c2))
}

fn meta_apply(r: &Reader, img: &mut Image, t: &mut Transform) -> R<()> {
    match t {
        Transform::Rct { begin_c, .. } => {
            let b = *begin_c as usize;
            check_equal_channels(r, img, b, b + 2)
        }
        Transform::Palette { begin_c, num_c, nb_colors, nb_deltas, .. } => {
            let b = *begin_c as usize;
            let e = b + *num_c as usize - 1;
            check_equal_channels(r, img, b, e)?;
            let nb = e - b + 1;
            if b >= img.nb_meta {
                img.nb_meta += 1;
            } else {
                if e >= img.nb_meta {
                    return r.invalid("palette over meta channels out of range");
                }
                img.nb_meta = img.nb_meta + 2 - nb;
            }
            img.channels.drain(b + 1..=e);
            let size = *nb_colors as usize + *nb_deltas as usize;
            img.channels.insert(0, Channel::new(size, nb, -1, -1));
            Ok(())
        }
        Transform::Squeeze(params) => {
            if params.is_empty() {
                if img.channels.len() <= img.nb_meta {
                    return r.invalid("default squeeze without channels");
                }
                *params = default_squeeze(img);
            }
            for p in params.iter() {
                let (b, e) = check_squeeze(r, p, img.channels.len())?;
                if b < img.nb_meta {
                    if e >= img.nb_meta {
                        return r.invalid("squeeze mixes meta and non-meta channels");
                    }
                    if !p.in_place {
                        return r.invalid("squeezing meta channels needs in-place residuals");
                    }
                    img.nb_meta += p.num_c as usize;
                }
                let offset = if p.in_place { e + 1 } else { img.channels.len() };
                for c in b..=e {
                    let ch = &mut img.channels[c];
                    if ch.hshift > 30 || ch.vshift > 30 {
                        return r.invalid("too many squeezes");
                    }
                    let (w, h) = (ch.w, ch.h);
                    if w == 0 || h == 0 {
                        return r.invalid("squeezing an empty channel");
                    }
                    let (rw, rh);
                    if p.horizontal {
                        ch.w = w.div_ceil(2);
                        if ch.hshift >= 0 {
                            ch.hshift += 1;
                        }
                        (rw, rh) = (w - ch.w, h);
                    } else {
                        ch.h = h.div_ceil(2);
                        if ch.vshift >= 0 {
                            ch.vshift += 1;
                        }
                        (rw, rh) = (w, h - ch.h);
                    }
                    let res = Channel::new(rw, rh, ch.hshift, ch.vshift);
                    img.channels.insert(offset + (c - b), res);
                }
            }
            Ok(())
        }
    }
}

// ---------------------------------------------------------------- inverse transforms

fn inv_rct(r: &Reader, img: &mut Image, begin_c: usize, rct_type: u32) -> R<()> {
    check_equal_channels(r, img, begin_c, begin_c + 2)?;
    if rct_type == 0 {
        return Ok(());
    }
    let perm = (rct_type / 7) as usize;
    let custom = rct_type % 7;
    let m = begin_c;
    let mut chs: Vec<Vec<i32>> = (0..3).map(|i| std::mem::take(&mut img.channels[m + i].data)).collect();
    if custom != 0 {
        let second = custom >> 1;
        let third = custom & 1;
        for i in 0..chs[0].len() {
            let (a, b, cc) = (chs[0][i], chs[1][i], chs[2][i]);
            let (o0, o1, o2);
            if custom == 6 {
                let tmp = a.wrapping_sub(cc >> 1);
                let g = cc.wrapping_add(tmp);
                let bb = tmp.wrapping_sub(b >> 1);
                (o0, o1, o2) = (bb.wrapping_add(b), g, bb);
            } else {
                let mut t = cc;
                let mut s = b;
                if third == 1 {
                    t = t.wrapping_add(a);
                }
                if second == 1 {
                    s = s.wrapping_add(a);
                } else if second == 2 {
                    s = s.wrapping_add(a.wrapping_add(t) >> 1);
                }
                (o0, o1, o2) = (a, s, t);
            }
            chs[0][i] = o0;
            chs[1][i] = o1;
            chs[2][i] = o2;
        }
    }
    let [c0, c1, c2]: [Vec<i32>; 3] = chs.try_into().unwrap();
    img.channels[m + perm % 3].data = c0;
    img.channels[m + (perm + 1 + perm / 3) % 3].data = c1;
    img.channels[m + (perm + 2 - perm / 3) % 3].data = c2;
    Ok(())
}

const DELTA_PALETTE: [[i32; 3]; 72] = [
    [0, 0, 0], [4, 4, 4], [11, 0, 0], [0, 0, -13], [0, -12, 0], [-10, -10, -10],
    [-18, -18, -18], [-27, -27, -27], [-18, -18, 0], [0, 0, -32], [-32, 0, 0], [-37, -37, -37],
    [0, -32, -32], [24, 24, 45], [50, 50, 50], [-45, -24, -24], [-24, -45, -45], [0, -24, -24],
    [-34, -34, 0], [-24, 0, -24], [-45, -45, -24], [64, 64, 64], [-32, 0, -32], [0, -32, 0],
    [-32, 0, 32], [-24, -45, -24], [45, 24, 45], [24, -24, -45], [-45, -24, 24], [80, 80, 80],
    [64, 0, 0], [0, 0, -64], [0, -64, -64], [-24, -24, 45], [96, 96, 96], [64, 64, 0],
    [45, -24, -24], [34, -34, 0], [112, 112, 112], [24, -45, -45], [45, 45, -24], [0, -32, 32],
    [24, -24, 45], [0, 96, 96], [45, -24, 24], [24, -45, -24], [-24, -45, 24], [0, -64, 0],
    [96, 0, 0], [128, 128, 128], [64, 0, 64], [144, 144, 144], [96, 96, 0], [-36, -36, 36],
    [45, -24, -45], [45, -45, -24], [0, 0, -96], [0, 128, 128], [0, 96, 0], [45, 24, -45],
    [-128, 0, 0], [24, -45, 24], [-45, 24, -45], [64, 0, -64], [64, -64, -64], [96, 0, 96],
    [45, -45, 24], [24, 45, -45], [64, 64, -64], [128, 128, 0], [0, 0, -128], [-24, 45, -45],
];

fn palette_value(pal: &Channel, index: i32, c: usize, bit_depth: u32) -> i32 {
    let size = pal.w as i32;
    if index < 0 {
        if c >= 3 {
            return 0;
        }
        let mut i = -(index as i64 + 1);
        i %= 1 + 2 * (DELTA_PALETTE.len() as i64 - 1);
        let mul = if i & 1 == 1 { 1 } else { -1 };
        let mut res = DELTA_PALETTE[((i + 1) >> 1) as usize][c] * mul;
        if bit_depth > 8 {
            res = res.wrapping_mul(1 << (bit_depth - 8));
        }
        res
    } else if index >= size && index < size + 64 {
        if c >= 3 {
            return 0;
        }
        let i = (index - size) >> (c * 2);
        // Scale<4>: (v * (2^bd - 1)) >> 2
        (((i % 4) as i64 * ((1i64 << bit_depth) - 1)) >> 2) as i32 + (1 << bit_depth.saturating_sub(3))
    } else if index >= size + 64 {
        if c >= 3 {
            return 0;
        }
        let mut i = index - size - 64;
        i /= [1, 5, 25][c];
        (((i % 5) as i64 * ((1i64 << bit_depth) - 1)) >> 2) as i32
    } else {
        pal.at(index as usize, c)
    }
}

fn inv_palette(r: &Reader, img: &mut Image, begin_c: usize, nb_deltas: u32, predictor: u32) -> R<()> {
    if img.nb_meta < 1 {
        return r.invalid("palette transform without palette");
    }
    let nb = img.channels[0].h;
    let c0 = begin_c + 1;
    if c0 >= img.channels.len() {
        return r.invalid("palette channel out of range");
    }
    if nb < 1 {
        return r.invalid("corrupted palette");
    }
    let (w, h, hs, vs) = {
        let ch = &img.channels[c0];
        (ch.w, ch.h, ch.hshift, ch.vshift)
    };
    for _ in 1..nb {
        let mut ch = Channel::new(w, h, hs, vs);
        ch.alloc();
        img.channels.insert(c0 + 1, ch);
    }
    let bit_depth = img.bitdepth.min(24);
    let pal = img.channels[0].clone();
    if w == 0 {
    } else if nb_deltas == 0 && predictor == 0 {
        if nb == 1 {
            let ch = &mut img.channels[c0];
            for v in ch.data.iter_mut() {
                let idx = (*v).clamp(0, pal.w as i32 - 1);
                *v = palette_value(&pal, idx, 0, bit_depth);
            }
        } else {
            let idx = img.channels[c0].data.clone();
            for c in 0..nb {
                let ch = &mut img.channels[c0 + c];
                for (o, &i) in ch.data.iter_mut().zip(&idx) {
                    *o = palette_value(&pal, i, c, bit_depth);
                }
            }
        }
    } else {
        let idx = img.channels[c0].data.clone();
        let wp = img.wp;
        for c in 0..nb {
            let ch = &mut img.channels[c0 + c];
            let mut wps = if predictor == PRED_WEIGHTED { Some(WpState::new(wp, w)) } else { None };
            for y in 0..h {
                for x in 0..w {
                    let index = idx[y * w + x];
                    let entry = palette_value(&pal, index, c, bit_depth) as i64;
                    let nb = Neighbors::get(ch, x, y);
                    let val = if let Some(s) = &mut wps {
                        let g = s.predict(x, y, w, &nb, None);
                        if index < nb_deltas as i32 { g + entry } else { entry }
                    } else if index < nb_deltas as i32 {
                        predict_one(predictor, &nb, 0) + entry
                    } else {
                        entry
                    };
                    ch.data[y * w + x] = val as i32;
                    if let Some(s) = &mut wps {
                        s.update(val as i32 as i64, x, y, w);
                    }
                }
            }
        }
    }
    if c0 >= img.nb_meta {
        img.nb_meta -= 1;
    } else {
        if img.nb_meta + nb < 2 {
            return r.invalid("corrupted palette");
        }
        img.nb_meta = img.nb_meta + nb - 2;
    }
    img.channels.remove(0);
    Ok(())
}

fn smooth_tendency(b: i64, a: i64, n: i64) -> i64 {
    let mut diff = 0;
    if b >= a && a >= n {
        diff = (4 * b - 3 * n - a + 6) / 12;
        if diff - (diff & 1) > 2 * (b - a) {
            diff = 2 * (b - a) + 1;
        }
        if diff + (diff & 1) > 2 * (a - n) {
            diff = 2 * (a - n);
        }
    } else if b <= a && a <= n {
        diff = (4 * b - 3 * n - a - 6) / 12;
        if diff + (diff & 1) < 2 * (b - a) {
            diff = 2 * (b - a) - 1;
        }
        if diff - (diff & 1) < 2 * (a - n) {
            diff = 2 * (a - n);
        }
    }
    diff
}

fn inv_squeeze(r: &Reader, img: &mut Image, params: &[SqueezeParams]) -> R<()> {
    for p in params.iter().rev() {
        let (b, e) = check_squeeze(r, p, img.channels.len())?;
        let offset = if p.in_place { e + 1 } else { img.channels.len() + b - e - 1 };
        if b < img.nb_meta {
            if img.nb_meta <= p.num_c as usize {
                return r.invalid("corrupted squeeze");
            }
            img.nb_meta -= p.num_c as usize;
        }
        for c in b..=e {
            let rc = offset + c - b;
            if rc >= img.channels.len() {
                return r.invalid("corrupted squeeze");
            }
            let (chin, res) = (&img.channels[c], &img.channels[rc]);
            if chin.w < res.w || chin.h < res.h {
                return r.invalid("corrupted squeeze");
            }
            let out = if p.horizontal {
                if chin.w != (chin.w + res.w).div_ceil(2) || chin.h != res.h || chin.hshift == 0 {
                    return r.invalid("corrupted squeeze");
                }
                let nhs = if chin.hshift > 0 { chin.hshift - 1 } else { chin.hshift };
                let mut out = Channel::new(chin.w + res.w, chin.h, nhs, chin.vshift);
                out.alloc();
                for y in 0..chin.h {
                    for x in 0..res.w {
                        let avg = chin.at(x, y) as i64;
                        let next = if x + 1 < chin.w { chin.at(x + 1, y) as i64 } else { avg };
                        let left = if x > 0 { out.at(2 * x - 1, y) as i64 } else { avg };
                        let diff = res.at(x, y) as i64 + smooth_tendency(left, avg, next);
                        let a = avg + diff / 2;
                        out.data[y * out.w + 2 * x] = a as i32;
                        out.data[y * out.w + 2 * x + 1] = (a - diff) as i32;
                    }
                    if out.w & 1 == 1 {
                        out.data[y * out.w + out.w - 1] = chin.at(chin.w - 1, y);
                    }
                }
                out
            } else {
                if chin.h != (chin.h + res.h).div_ceil(2) || chin.w != res.w || chin.vshift == 0 {
                    return r.invalid("corrupted squeeze");
                }
                let nvs = if chin.vshift > 0 { chin.vshift - 1 } else { chin.vshift };
                let mut out = Channel::new(chin.w, chin.h + res.h, chin.hshift, nvs);
                out.alloc();
                for y in 0..res.h {
                    for x in 0..chin.w {
                        let avg = chin.at(x, y) as i64;
                        let next = if y + 1 < chin.h { chin.at(x, y + 1) as i64 } else { avg };
                        let top = if y > 0 { out.at(x, 2 * y - 1) as i64 } else { avg };
                        let diff = res.at(x, y) as i64 + smooth_tendency(top, avg, next);
                        let a = avg + diff / 2;
                        out.data[2 * y * out.w + x] = a as i32;
                        out.data[(2 * y + 1) * out.w + x] = (a - diff) as i32;
                    }
                }
                if out.h & 1 == 1 {
                    for x in 0..chin.w {
                        out.data[(out.h - 1) * out.w + x] = chin.at(x, chin.h - 1);
                    }
                }
                out
            };
            img.channels[c] = out;
        }
        img.channels.drain(offset..offset + (e - b + 1));
    }
    Ok(())
}

pub fn undo_transforms(r: &Reader, img: &mut Image) -> R<()> {
    while let Some(t) = img.transforms.pop() {
        match t {
            Transform::Rct { begin_c, rct_type } => inv_rct(r, img, begin_c as usize, rct_type)?,
            Transform::Palette { begin_c, nb_deltas, predictor, .. } => {
                inv_palette(r, img, begin_c as usize, nb_deltas, predictor)?
            }
            Transform::Squeeze(p) => inv_squeeze(r, img, &p)?,
        }
    }
    Ok(())
}

// ---------------------------------------------------------------- prediction

struct Neighbors {
    n: i64,
    w: i64,
    nw: i64,
    ne: i64,
    ww: i64,
    nn: i64,
    nee: i64,
}

impl Neighbors {
    #[inline]
    fn get(ch: &Channel, x: usize, y: usize) -> Neighbors {
        let wd = ch.w;
        let p = |x: usize, y: usize| ch.data[y * wd + x] as i64;
        let w = if x > 0 {
            p(x - 1, y)
        } else if y > 0 {
            p(x, y - 1)
        } else {
            0
        };
        let n = if y > 0 { p(x, y - 1) } else { w };
        let nw = if x > 0 && y > 0 { p(x - 1, y - 1) } else { w };
        let ne = if x + 1 < wd && y > 0 { p(x + 1, y - 1) } else { n };
        let ww = if x > 1 { p(x - 2, y) } else { w };
        let nn = if y > 1 { p(x, y - 2) } else { n };
        let nee = if x + 2 < wd && y > 0 { p(x + 2, y - 1) } else { ne };
        Neighbors { n, w, nw, ne, ww, nn, nee }
    }
}

fn clamped_gradient(n: i32, w: i32, l: i32) -> i32 {
    let m = n.min(w);
    let mx = n.max(w);
    let grad = n.wrapping_add(w).wrapping_sub(l);
    if l > mx {
        m
    } else if l < m {
        mx
    } else {
        grad
    }
}

fn predict_one(p: u32, nb: &Neighbors, wp: i64) -> i64 {
    let (l, t, tl, tr) = (nb.w, nb.n, nb.nw, nb.ne);
    match p {
        0 => 0,
        1 => l,
        2 => t,
        3 => (l + t) / 2,
        4 => {
            let p = l + t - tl;
            if (p - l).abs() < (p - t).abs() { l } else { t }
        }
        5 => clamped_gradient(l as i32, t as i32, tl as i32) as i64,
        6 => wp,
        7 => tr,
        8 => tl,
        9 => nb.ww,
        10 => (l + tl) / 2,
        11 => (tl + t) / 2,
        12 => (t + tr) / 2,
        13 => (6 * t - 2 * nb.nn + 7 * l + nb.ww + nb.nee + 3 * tr + 8) / 16,
        _ => 0,
    }
}

const DIVLOOKUP: [u32; 64] = [
    16777216, 8388608, 5592405, 4194304, 3355443, 2796202, 2396745, 2097152, 1864135, 1677721, 1525201, 1398101,
    1290555, 1198372, 1118481, 1048576, 986895, 932067, 883011, 838860, 798915, 762600, 729444, 699050, 671088,
    645277, 621378, 599186, 578524, 559240, 541200, 524288, 508400, 493447, 479349, 466033, 453438, 441505, 430185,
    419430, 409200, 399457, 390167, 381300, 372827, 364722, 356962, 349525, 342392, 335544, 328965, 322638, 316551,
    310689, 305040, 299593, 294337, 289262, 284359, 279620, 275036, 270600, 266305, 262144,
];

struct WpState {
    h: WpHeader,
    prediction: [i64; 4],
    pred: i64,
    pred_errors: [Vec<u32>; 4],
    error: Vec<i32>,
}

impl WpState {
    fn new(h: WpHeader, xsize: usize) -> Self {
        let n = (xsize + 2) * 2;
        WpState { h, prediction: [0; 4], pred: 0, pred_errors: std::array::from_fn(|_| vec![0; n]), error: vec![0; n] }
    }

    fn error_weight(x: u64, maxweight: u32) -> u32 {
        let shift = (63 - (x + 1).leading_zeros() as i32 - 5).max(0);
        4u32.wrapping_add(((maxweight as u64 * DIVLOOKUP[(x >> shift) as usize] as u64) >> shift) as u32)
    }

    fn weighted_average(p: &[i64; 4], mut w: [u32; 4]) -> i64 {
        let sum: u32 = w.iter().fold(0u32, |a, &b| a.wrapping_add(b));
        let log = 31 - sum.leading_zeros();
        let mut ws = 0u32;
        for x in w.iter_mut() {
            *x >>= log - 4;
            ws += *x;
        }
        let mut s: i64 = (ws >> 1) as i64 - 1;
        for i in 0..4 {
            s = s.wrapping_add(p[i].wrapping_mul(w[i] as i64));
        }
        s.wrapping_mul(DIVLOOKUP[(ws - 1) as usize] as i64) >> 24
    }

    /// Returns the prediction; stores the max-error property if `prop` is given.
    fn predict(&mut self, x: usize, y: usize, xsize: usize, nb: &Neighbors, prop: Option<&mut i32>) -> i64 {
        let cur_row = if y & 1 == 1 { 0 } else { xsize + 2 };
        let prev_row = if y & 1 == 1 { xsize + 2 } else { 0 };
        let pos_n = prev_row + x;
        let pos_ne = if x < xsize - 1 { pos_n + 1 } else { pos_n };
        let pos_nw = if x > 0 { pos_n - 1 } else { pos_n };
        let mut weights = [0u32; 4];
        for i in 0..4 {
            let e = &self.pred_errors[i];
            let s = e[pos_n].wrapping_add(e[pos_ne]).wrapping_add(e[pos_nw]);
            weights[i] = Self::error_weight(s as u64, self.h.w[i]);
        }
        let n = nb.n << 3;
        let w = nb.w << 3;
        let ne = nb.ne << 3;
        let nw = nb.nw << 3;
        let nn = nb.nn << 3;
        let te_w = if x == 0 { 0 } else { self.error[cur_row + x - 1] as i64 };
        let te_n = self.error[pos_n] as i64;
        let te_nw = self.error[pos_nw] as i64;
        let sum_wn = te_n + te_w;
        let te_ne = self.error[pos_ne] as i64;
        if let Some(p) = prop {
            let mut m = te_w;
            if te_n.abs() > m.abs() {
                m = te_n;
            }
            if te_nw.abs() > m.abs() {
                m = te_nw;
            }
            if te_ne.abs() > m.abs() {
                m = te_ne;
            }
            *p = m as i32;
        }
        let h = &self.h;
        self.prediction[0] = w + ne - n;
        self.prediction[1] = n - (((sum_wn + te_ne) * h.p1c) >> 5);
        self.prediction[2] = w - (((sum_wn + te_nw) * h.p2c) >> 5);
        self.prediction[3] =
            n - ((te_nw * h.p3c[0] + te_n * h.p3c[1] + te_ne * h.p3c[2] + (nn - n) * h.p3c[3] + (nw - w) * h.p3c[4])
                >> 5);
        self.pred = Self::weighted_average(&self.prediction, weights);
        if ((te_n ^ te_w) | (te_n ^ te_nw)) > 0 {
            return (self.pred + 3) >> 3;
        }
        let mx = w.max(ne.max(n));
        let mn = w.min(ne.min(n));
        self.pred = mn.max(mx.min(self.pred));
        (self.pred + 3) >> 3
    }

    fn update(&mut self, val: i64, x: usize, y: usize, xsize: usize) {
        let cur_row = if y & 1 == 1 { 0 } else { xsize + 2 };
        let prev_row = if y & 1 == 1 { xsize + 2 } else { 0 };
        let val = val << 3;
        self.error[cur_row + x] = (self.pred - val) as i32;
        for i in 0..4 {
            let err = (((self.prediction[i] - val).abs() + 3) >> 3) as u32;
            self.pred_errors[i][cur_row + x] = err;
            let e = &mut self.pred_errors[i][prev_row + x + 1];
            *e = e.wrapping_add(err);
        }
    }
}

// ---------------------------------------------------------------- tree

fn decode_tree(r: &mut Reader, size_limit: u64) -> R<Tree> {
    r.begin("MaTree");
    let code = Code::parse(r, 6)?;
    if code.degenerate(1).is_some_and(|s| s > 0) {
        return r.invalid("infinite MA tree");
    }
    let mut s = Stream::begin(&code, r)?;
    let mut nodes = Vec::new();
    let mut to_decode = 1u64;
    let mut leaf = 0u32;
    while to_decode > 0 {
        if nodes.len() as u64 > size_limit.min(MAX_TREE_SIZE) {
            return r.invalid("MA tree too large");
        }
        to_decode -= 1;
        let prop1 = s.read(r, 1)?;
        if prop1 > 256 {
            return r.invalid("invalid MA tree property");
        }
        if prop1 == 0 {
            r.note_sym("leaf");
            let pred = s.read(r, 2)?;
            r.note_sym("predictor");
            if pred >= 14 {
                return r.invalid("invalid predictor");
            }
            let offset = unpack_signed(s.read(r, 3)?);
            r.note_sym("offset");
            let mul_log = s.read(r, 4)?;
            r.note_sym("mul_log");
            if mul_log >= 31 {
                return r.invalid("invalid multiplier logarithm");
            }
            let mul_bits = s.read(r, 5)?;
            r.note_sym("mul_bits");
            if mul_bits >= (1u32 << (31 - mul_log)) - 1 {
                return r.invalid("invalid multiplier");
            }
            nodes.push(Node::Leaf { ctx: leaf, pred, offset, mul: (mul_bits + 1) << mul_log });
            leaf += 1;
            continue;
        }
        r.note_sym(&format!("property={}", prop1 - 1));
        let val = unpack_signed(s.read(r, 0)?);
        r.note_sym("splitval");
        let n = nodes.len() as u64;
        nodes.push(Node::Split {
            prop: prop1 as usize - 1,
            val,
            left: (n + to_decode + 1) as usize,
            right: (n + to_decode + 2) as usize,
        });
        to_decode += 2;
    }
    s.finish(r)?;
    validate_tree(r, &nodes)?;
    let mut max_prop = 0;
    let mut uses_wp = false;
    for n in &nodes {
        match *n {
            Node::Split { prop, .. } => {
                max_prop = max_prop.max(prop + 1);
                uses_wp |= prop == WP_PROP;
            }
            Node::Leaf { pred, .. } => uses_wp |= pred == PRED_WEIGHTED,
        }
    }
    let num_props = if max_prop > NUM_NONREF_PROPS {
        (max_prop - NUM_NONREF_PROPS).div_ceil(4) * 4 + NUM_NONREF_PROPS
    } else {
        NUM_NONREF_PROPS
    };
    r.note(format!("nodes={} leaves={leaf}", nodes.len()));
    r.end();
    Ok(Tree { nodes, num_props, uses_wp })
}

fn validate_tree(r: &Reader, nodes: &[Node]) -> R<()> {
    // Every split must be satisfiable given the ranges of its ancestors.
    let nprops = nodes
        .iter()
        .map(|n| if let Node::Split { prop, .. } = n { prop + 1 } else { 0 })
        .max()
        .unwrap_or(0);
    let mut ranges = vec![(i32::MIN, i32::MAX); nprops];
    enum Act {
        Go,
        Right(i32, i32),
        Pop(i32),
    }
    let mut stack = vec![(0usize, Act::Go)];
    while let Some((i, act)) = stack.pop() {
        // dec_ma.cc checks the stack size with the current item still on it.
        if stack.len() + 1 >= 2048 {
            return r.invalid("MA tree too tall");
        }
        let Node::Split { prop, val, left, right } = nodes[i] else { continue };
        match act {
            Act::Go => {
                let (l, u) = ranges[prop];
                if l > val || u <= val {
                    return r.invalid("invalid MA tree");
                }
                stack.push((i, Act::Right(l, u)));
                ranges[prop].0 = val + 1;
                stack.push((left, Act::Go));
            }
            Act::Right(l, u) => {
                ranges[prop] = (l, val);
                stack.push((i, Act::Pop(u)));
                stack.push((right, Act::Go));
            }
            Act::Pop(u) => ranges[prop].1 = u,
        }
    }
    Ok(())
}

// ---------------------------------------------------------------- channel decoding

fn decode_channel(
    r: &mut Reader,
    s: &mut Stream,
    tree: &Tree,
    img: &mut Image,
    chan: usize,
    stream_id: u64,
) -> R<()> {
    let (w, h) = (img.channels[chan].w, img.channels[chan].h);
    img.channels[chan].alloc();
    let nrefs = tree.num_props - NUM_NONREF_PROPS;
    // Reference channels: previous channels with the same shape.
    let refs: Vec<usize> = (0..chan)
        .rev()
        .filter(|&j| img.channels[j].same_shape(&img.channels[chan]))
        .take(nrefs / 4)
        .collect();
    let mut props = vec![0i32; tree.num_props];
    props[0] = chan as i32;
    props[1] = stream_id as i32;
    let mut wp = tree.uses_wp.then(|| WpState::new(img.wp, w));
    let (before, rest) = img.channels.split_at_mut(chan);
    let ch = &mut rest[0];
    for y in 0..h {
        props[2] = y as i32;
        let mut prev_grad = 0i32;
        for x in 0..w {
            let nb = Neighbors::get(ch, x, y);
            props[3] = x as i32;
            props[4] = nb.n.abs() as i32;
            props[5] = nb.w.abs() as i32;
            props[6] = nb.n as i32;
            props[7] = nb.w as i32;
            props[8] = (nb.w as i32).wrapping_sub(prev_grad);
            let grad = (nb.w + nb.n - nb.nw) as i32;
            props[9] = grad;
            prev_grad = grad;
            props[10] = (nb.w - nb.nw) as i32;
            props[11] = (nb.nw - nb.n) as i32;
            props[12] = (nb.n - nb.ne) as i32;
            props[13] = (nb.n - nb.nn) as i32;
            props[14] = (nb.w - nb.ww) as i32;
            let mut wp_pred = 0;
            if let Some(st) = &mut wp {
                wp_pred = st.predict(x, y, w, &nb, Some(&mut props[WP_PROP]));
            }
            for (k, &j) in refs.iter().enumerate() {
                let rc = &before[j];
                let v = rc.at(x, y) as i64;
                let vl = if x > 0 { rc.at(x - 1, y) as i64 } else { 0 };
                let vt = if y > 0 { rc.at(x, y - 1) as i64 } else { vl };
                let vtl = if x > 0 && y > 0 { rc.at(x - 1, y - 1) as i64 } else { vl };
                let vp = clamped_gradient(vl as i32, vt as i32, vtl as i32) as i64;
                let o = NUM_NONREF_PROPS + 4 * k;
                props[o] = v.abs() as i32;
                props[o + 1] = v as i32;
                props[o + 2] = (v - vp).abs() as i32;
                props[o + 3] = (v - vp) as i32;
            }
            // Walk the tree.
            let mut i = 0;
            let (ctx, pred, offset, mul) = loop {
                match tree.nodes[i] {
                    Node::Split { prop, val, left, right } => {
                        i = if props[prop] > val { left } else { right };
                    }
                    Node::Leaf { ctx, pred, offset, mul } => break (ctx, pred, offset, mul),
                }
            };
            let guess = offset as i64 + predict_one(pred, &nb, wp_pred);
            let v = s.read(r, ctx)?;
            let val = (unpack_signed(v) as i64).wrapping_mul(mul as i64).wrapping_add(guess) as i32;
            ch.data[y * w + x] = val;
            if let Some(st) = &mut wp {
                st.update(val as i64, x, y, w);
            }
        }
    }
    Ok(())
}

/// Decodes one modular sub-bitstream into `img`, whose channel list must
/// already be set up. Transforms are applied as meta-transforms only.
pub fn decode(
    r: &mut Reader,
    img: &mut Image,
    stream_id: u64,
    opts: &Options,
    global: &GlobalState,
) -> R<()> {
    if img.channels.is_empty() {
        return Ok(());
    }
    r.begin("GroupHeader");
    let use_global_tree = r.bool("use_global_tree")?;
    img.wp = wp_header(r)?;
    let nt = r.u32([c(0), c(1), d(4, 2), d(8, 18)], "num_transforms")?;
    let mut ts = Vec::new();
    for _ in 0..nt {
        ts.push(transform(r)?);
    }
    r.end();
    for t in ts.iter_mut() {
        meta_apply(r, img, t)?;
    }
    img.transforms = ts;
    validate_dims(r, img, opts)?;

    let decodable = |img: &Image, i: usize| {
        let ch = &img.channels[i];
        !(i >= img.nb_meta && (ch.w > opts.max_chan_size || ch.h > opts.max_chan_size))
    };
    let mut chans = Vec::new();
    let mut dist_mult = 0;
    let mut max_tree = 1024u64;
    for i in 0..img.channels.len() {
        if !decodable(img, i) {
            break;
        }
        let ch = &img.channels[i];
        max_tree += (ch.w * ch.h) as u64;
        if ch.w == 0 || ch.h == 0 {
            continue;
        }
        dist_mult = dist_mult.max(ch.w);
        chans.push(i);
    }
    let desc: Vec<String> = img
        .channels
        .iter()
        .map(|ch| format!("{}x{}{}", ch.w, ch.h, if ch.hshift != 0 || ch.vshift != 0 { format!("/{},{}", ch.hshift, ch.vshift) } else { String::new() }))
        .collect();
    r.note(format!("channels=[{}] meta={}", desc.join(" "), img.nb_meta));
    if chans.is_empty() {
        return Ok(());
    }
    let local;
    let (tree, code) = if use_global_tree {
        match (&global.tree, &global.code) {
            (Some(t), Some(c)) if !t.nodes.is_empty() => (t, c),
            _ => return r.invalid("global tree requested but not available"),
        }
    } else {
        let t = decode_tree(r, max_tree.min(1 << 20))?;
        let c = Code::parse(r, (t.nodes.len() as u32).div_ceil(2))?;
        local = (t, c);
        (&local.0, &local.1)
    };
    img.streamed = true;
    let mut s = Stream::begin(code, r)?;
    s.dist_multiplier = dist_mult as u32;
    for i in chans {
        r.begin("Channel");
        let ch = &img.channels[i];
        r.note(format!("{i} {}x{}", ch.w, ch.h));
        decode_channel(r, &mut s, tree, img, i, stream_id)?;
        r.end();
    }
    s.finish(r)?;
    Ok(())
}

fn validate_dims(r: &Reader, img: &Image, opts: &Options) -> R<()> {
    for is_dc in [true, false] {
        let gd = opts.group_dim * if is_dc { 8 } else { 1 };
        let mut c = img.nb_meta;
        while c < img.channels.len() {
            let ch = &img.channels[c];
            if ch.w > opts.group_dim || ch.h > opts.group_dim {
                break;
            }
            c += 1;
        }
        for ch in &img.channels[c..] {
            if ch.w == 0 || ch.h == 0 {
                continue;
            }
            if (ch.hshift.min(ch.vshift) >= 3) != is_dc {
                continue;
            }
            let sh = ch.hshift.max(ch.vshift);
            if sh >= 64 || (gd >> sh.max(0)) == 0 {
                return r.invalid("inconsistent transforms");
            }
        }
    }
    Ok(())
}

// ---------------------------------------------------------------- sections

pub fn global(r: &mut Reader, st: &mut FrameState) -> R<()> {
    let f = st.f;
    let img_info = st.img;
    r.begin("GlobalModular");
    let ycbcr = f.do_ycbcr;
    let mut nb_chans = if img_info.grayscale && !f.xyb && !ycbcr { 1 } else { 3 };
    let nb_extra = img_info.extra.len();
    if r.bool("has_global_tree")? {
        let limit = (1u64 << 22).min(1024 + f.xsize * f.ysize * (nb_chans + nb_extra) as u64 / 16);
        let t = decode_tree(r, limit)?;
        let code = Code::parse(r, (t.nodes.len() as u32).div_ceil(2))?;
        st.modular.tree = Some(t);
        st.modular.code = Some(code);
    }
    if !f.modular {
        nb_chans = 0;
    }
    if img_info.bits_per_sample >= 32 && f.modular && !f.xyb {
        if img_info.bits_per_sample == 32 && !img_info.float_sample {
            return r.unsupported("32-bit integer samples are not supported by libjxl");
        } else if img_info.bits_per_sample > 32 {
            return r.invalid("bits_per_sample > 32");
        }
    }
    let mut img = Image { bitdepth: img_info.bits_per_sample, ..Default::default() };
    for c in 0..nb_chans {
        let (hs, vs) = if ycbcr { (f.hshift(c), f.vshift(c)) } else { (0, 0) };
        img.channels.push(Channel::new(
            f.xsize.div_ceil(1 << hs) as usize,
            f.ysize.div_ceil(1 << vs) as usize,
            hs as i32,
            vs as i32,
        ));
    }
    for ec in 0..nb_extra {
        let up = f.ec_upsampling.get(ec).copied().unwrap_or(1) as u64;
        let sh = ceil_log2(up) as i32 - ceil_log2(f.upsampling as u64) as i32;
        img.channels.push(Channel::new(
            f.xsize_upsampled.div_ceil(up) as usize,
            f.ysize_upsampled.div_ceil(up) as usize,
            sh,
            sh,
        ));
    }
    let gd = f.group_dim as usize;
    let opts = Options { max_chan_size: gd, group_dim: gd };
    decode(r, &mut img, 0, &opts, &st.modular)?;
    if !img.streamed && !img.channels.is_empty() && r.remaining() >= 32 {
        // libjxl's encoder appends an empty ANS stream (just the final
        // state) to a global stream without decodable channels; the decoder
        // never reads it.
        let cp = r.checkpoint();
        if r.bits(32, "ans_state")? == 0x13_0000 {
            r.set_disp(crate::trace::Disp::Hex);
            r.note("encoder padding: not read by decoders");
        } else {
            r.rollback(cp);
        }
    }
    r.end();
    st.modular.full = Some(img);
    Ok(())
}

fn group(r: &mut Reader, st: &mut FrameState, rect: (u64, u64, u64), shifts: (i32, i32), stream_id: u64) -> R<()> {
    let Some(full) = &st.modular.full else {
        return r.invalid("GlobalModular is missing");
    };
    let gd = st.f.group_dim as usize;
    let (x0, y0, dim) = rect;
    let mut img = Image { bitdepth: full.bitdepth, ..Default::default() };
    let mut c = full.nb_meta;
    while c < full.channels.len() && full.channels[c].w <= gd && full.channels[c].h <= gd {
        c += 1;
    }
    for fc in &full.channels[c..] {
        let shift = fc.hshift.min(fc.vshift);
        if shift > shifts.1 || shift < shifts.0 {
            continue;
        }
        let (hs, vs) = (fc.hshift.max(0) as u32, fc.vshift.max(0) as u32);
        let clamp = |o: u64, size: u64, lim: usize| {
            let o = o as usize;
            if o <= lim { (size as usize).min(lim - o) } else { 0 }
        };
        let w = clamp(x0 >> hs, dim >> hs, fc.w);
        let h = clamp(y0 >> vs, dim >> vs, fc.h);
        if w == 0 || h == 0 {
            continue;
        }
        img.channels.push(Channel::new(w, h, fc.hshift, fc.vshift));
    }
    if img.channels.is_empty() {
        return Ok(());
    }
    r.begin("ModularGroup");
    decode(r, &mut img, stream_id, &Options::default(), &st.modular)?;
    r.end();
    Ok(())
}

pub fn lf_group(r: &mut Reader, st: &mut FrameState, g: u64) -> R<()> {
    let f = st.f;
    let dim = f.group_dim * 8;
    let rect = ((g % f.xsize_dc_groups) * dim, (g / f.xsize_dc_groups) * dim, dim);
    group(r, st, rect, (3, 1000), 1 + f.num_dc_groups + g)
}

pub fn pass_group(r: &mut Reader, st: &mut FrameState, pass: u32, g: u64) -> R<()> {
    let f = st.f;
    let dim = f.group_dim;
    let rect = ((g % f.xsize_groups) * dim, (g / f.xsize_groups) * dim, dim);
    let shifts = f.downsampling_bracket(pass);
    group(r, st, rect, shifts, 1 + 3 * f.num_dc_groups + 17 + f.num_groups * pass as u64 + g)
}
