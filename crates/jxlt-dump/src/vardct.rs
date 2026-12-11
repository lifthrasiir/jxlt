//! VarDCT-specific section contents, ported from libjxl's decoder
//! (`dec_frame.cc`, `dec_modular.cc`, `dec_group.cc`, `quant_weights.cc`,
//! `coeff_order.cc`, `entropy_coder.cc`).
//!
//! Only the syntax is followed: nothing is dequantized or transformed, but
//! everything that influences how later bits are interpreted (block context
//! map, quantized LF values, AC strategies, quantization field, coefficient
//! orders, histograms) is kept in [`GlobalState`].

use crate::quant::{DctParams, QuantParams};
use crate::entropy::{self, Code, Stream};
use crate::frame::{FLAG_USE_DC_FRAME, FrameInfo};
use crate::modular::{self, Channel, Image};
use crate::sections::FrameState;
use crate::trace::{Error, R, Reader, c, d};

const NUM_QUANT_TABLES: u64 = 17;
const NUM_ORDERS: u32 = 13;
const NUM_STRATEGIES: usize = 27;
const MAX_BLOCKS: u64 = 1 << 26;
const ALMOST_ZERO: f32 = 1e-8;
const QUANT_MAX: i32 = 256;
const EPF_SHARP_ENTRIES: i32 = 8;
/// Marker for a block without AC strategy.
const INVALID_ACS: u8 = 0xff;
/// Width of an AC group in blocks (not dependent on the group size shift,
/// which is fixed for VarDCT frames).
const GROUP_DIM_IN_BLOCKS: usize = 32;

const NON_ZERO_BUCKETS: usize = 37;
const ZERO_DENSITY_CONTEXT_COUNT: usize = 458;

const COEFF_FREQ_CONTEXT: [u16; 64] = [
    0xBAD, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 15, 16, 16, 17, 17, 18, 18, 19, 19, 20, 20, 21, 21, 22, 22,
    23, 23, 23, 23, 24, 24, 24, 24, 25, 25, 25, 25, 26, 26, 26, 26, 27, 27, 27, 27, 28, 28, 28, 28, 29, 29, 29, 29, 30, 30,
    30, 30,
];

const COEFF_NUM_NONZERO_CONTEXT: [u16; 64] = [
    0xBAD, 0, 31, 62, 62, 93, 93, 93, 93, 123, 123, 123, 123, 152, 152, 152, 152, 152, 152, 152, 152, 180, 180, 180, 180, 180,
    180, 180, 180, 180, 180, 180, 180, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206,
    206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206, 206,
];

const DEFAULT_CTX_MAP: [u8; 39] = [
    0, 1, 2, 2, 3, 3, 4, 5, 6, 6, 6, 6, 6, //
    7, 8, 9, 9, 10, 11, 12, 13, 14, 14, 14, 14, 14, //
    7, 8, 9, 9, 10, 11, 12, 13, 14, 14, 14, 14, 14,
];

// Per AC strategy (libjxl's `AcStrategy` lookup tables).
const COVERED_X: [u8; NUM_STRATEGIES] = [1, 1, 1, 1, 2, 4, 1, 2, 1, 4, 2, 4, 1, 1, 1, 1, 1, 1, 8, 4, 8, 16, 8, 16, 32, 16, 32];
const COVERED_Y: [u8; NUM_STRATEGIES] = [1, 1, 1, 1, 2, 4, 2, 1, 4, 1, 4, 2, 1, 1, 1, 1, 1, 1, 8, 8, 4, 16, 16, 8, 32, 32, 16];
const LOG2_COVERED: [u8; NUM_STRATEGIES] = [0, 0, 0, 0, 2, 4, 1, 1, 2, 2, 3, 3, 0, 0, 0, 0, 0, 0, 6, 5, 5, 8, 7, 7, 10, 9, 9];
/// Coefficient order class of each strategy.
const STRATEGY_ORDER: [u8; NUM_STRATEGIES] = [0, 1, 1, 1, 2, 3, 4, 4, 5, 5, 6, 6, 1, 1, 1, 1, 1, 1, 7, 8, 8, 9, 10, 10, 11, 12, 12];

/// Size of each quantization table in blocks (x, y).
const QUANT_TABLE_X: [usize; NUM_QUANT_TABLES as usize] = [1, 1, 1, 1, 2, 4, 1, 1, 2, 1, 1, 8, 4, 16, 8, 32, 16];
const QUANT_TABLE_Y: [usize; NUM_QUANT_TABLES as usize] = [1, 1, 1, 1, 2, 4, 2, 4, 4, 1, 1, 8, 8, 16, 16, 32, 32];

const QUANT_MODES: [&str; 8] = ["Library", "ID", "DCT2", "DCT4", "DCT4X8", "AFV", "DCT", "RAW"];

/// The HF block context map (`BlockCtxMap` in libjxl).
#[derive(Debug, Clone)]
pub struct BlockCtxMap {
    pub dc_thresholds: [Vec<i32>; 3],
    pub qf_thresholds: Vec<u32>,
    pub ctx_map: Vec<u8>,
    pub num_ctxs: usize,
    pub num_dc_ctxs: usize,
}

impl Default for BlockCtxMap {
    fn default() -> Self {
        BlockCtxMap {
            dc_thresholds: Default::default(),
            qf_thresholds: Vec::new(),
            ctx_map: DEFAULT_CTX_MAP.to_vec(),
            num_ctxs: 15,
            num_dc_ctxs: 1,
        }
    }
}

impl BlockCtxMap {
    fn context(&self, dc_idx: usize, qf: u32, ord: usize, c: usize) -> usize {
        let qf_idx = self.qf_thresholds.iter().filter(|&&t| qf > t).count();
        let mut idx = if c < 2 { c ^ 1 } else { 2 };
        idx = idx * NUM_ORDERS as usize + ord;
        idx = idx * (self.qf_thresholds.len() + 1) + qf_idx;
        idx = idx * self.num_dc_ctxs + dc_idx;
        self.ctx_map[idx] as usize
    }

    fn non_zero_context(&self, non_zeros: u32, block_ctx: usize) -> usize {
        let nz = non_zeros.min(64) as usize;
        let ctx = if nz < 8 { nz } else { 4 + nz / 2 };
        ctx * self.num_ctxs + block_ctx
    }

    fn zero_density_offset(&self, block_ctx: usize) -> usize {
        self.num_ctxs * NON_ZERO_BUCKETS + ZERO_DENSITY_CONTEXT_COUNT * block_ctx
    }

    pub fn num_ac_contexts(&self) -> usize {
        self.num_ctxs * (NON_ZERO_BUCKETS + ZERO_DENSITY_CONTEXT_COUNT)
    }
}

/// VarDCT state shared across the sections of a frame (block context map,
/// quantizer, HF metadata, coefficient orders, HF histograms, ...).
#[derive(Debug, Default)]
pub struct GlobalState {
    pub global_scale: u32,
    pub quant_lf: u32,
    pub block_ctx: BlockCtxMap,
    /// LfGlobal was parsed (and the per-block arrays allocated).
    pub have_lf_global: bool,
    /// Width of the per-block arrays below (the frame width in blocks).
    pub stride: usize,
    /// Bucket of the quantized LF values of each block, used as part of the
    /// block context (all zero without LF thresholds or with a DC frame).
    pub quant_dc: Vec<u8>,
    /// Per block: `raw_strategy << 1 | is_first_block`, or `INVALID_ACS`.
    pub ac_strategy: Vec<u8>,
    /// Raw quantization field (`1 + qf`) of the first block of each varblock.
    pub raw_quant_field: Vec<i32>,
    pub epf_sharpness: Vec<u8>,
    /// Which DC groups' LF coefficients / HF metadata have been parsed.
    pub lf_done: Vec<bool>,
    pub meta_done: Vec<bool>,
    /// Bit set of the AC strategies used anywhere in the frame.
    pub used_acs: u32,
    pub num_histograms: u32,
    /// Quantization table 0 is a raw table with JPEG's denominator, as JPEG
    /// reconstruction needs (known once the DequantMatrices are parsed).
    pub quant_jpeg_ok: bool,
    /// Every entry of that table is below 65536 (`dec_group.cc`).
    pub quant_jpeg_range_ok: bool,
    /// One entropy code per pass for the AC coefficients.
    pub codes: Vec<Code>,
    pub hf_global_done: bool,
}

fn ceil_log2_nonzero(x: u64) -> u32 {
    if x <= 1 { 0 } else { 64 - (x - 1).leading_zeros() }
}

/// Reads an F16 (libjxl's `F16Coder::Read`: no infinity/NaN).
pub fn f16(r: &mut Reader, name: &str) -> R<f32> {
    r.f16(name)
}

fn unpack_signed(v: u32) -> i32 {
    modular::unpack_signed(v)
}

/// A rectangle of the frame in blocks.
#[derive(Debug, Clone, Copy)]
struct Rect {
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
}

fn dc_group_rect(f: &FrameInfo, g: u64) -> Rect {
    let dim = f.group_dim as usize;
    let gx = (g % f.xsize_dc_groups) as usize;
    let gy = (g / f.xsize_dc_groups) as usize;
    let (x0, y0) = (gx * dim, gy * dim);
    Rect {
        x0,
        y0,
        w: dim.min((f.xsize_blocks as usize).saturating_sub(x0)),
        h: dim.min((f.ysize_blocks as usize).saturating_sub(y0)),
    }
}

fn ac_group_rect(f: &FrameInfo, g: u64) -> Rect {
    let dim = GROUP_DIM_IN_BLOCKS;
    let gx = (g % f.xsize_groups) as usize;
    let gy = (g / f.xsize_groups) as usize;
    let (x0, y0) = (gx * dim, gy * dim);
    Rect {
        x0,
        y0,
        w: dim.min((f.xsize_blocks as usize).saturating_sub(x0)),
        h: dim.min((f.ysize_blocks as usize).saturating_sub(y0)),
    }
}

fn is_444(f: &FrameInfo) -> bool {
    (0..3).all(|c| f.hshift(c) == 0 && f.vshift(c) == 0)
}

// ---------------------------------------------------------------- LfGlobal

fn block_ctx_map(r: &mut Reader) -> R<BlockCtxMap> {
    r.begin("HfBlockContext");
    if r.bool("use_default")? {
        r.end();
        return Ok(BlockCtxMap::default());
    }
    let mut m = BlockCtxMap { num_dc_ctxs: 1, ..Default::default() };
    for j in 0..3 {
        let n = r.bits_dec(4, "nb_lf_thr")? as usize;
        m.num_dc_ctxs *= n + 1;
        for _ in 0..n {
            let v = r.u32([d(4, 0), d(8, 16), d(16, 272), d(32, 65808)], "lf_thr")?;
            let s = unpack_signed(v);
            r.note(format!("signed={s}"));
            m.dc_thresholds[j].push(s);
        }
    }
    let nq = r.bits_dec(4, "nb_qf_thr")? as usize;
    for _ in 0..nq {
        let v = r.u32([d(2, 0), d(3, 4), d(5, 12), d(8, 44)], "qf_thr")?;
        m.qf_thresholds.push(v.wrapping_add(1));
        r.note(format!("threshold={}", v.wrapping_add(1)));
    }
    if m.num_dc_ctxs * (nq + 1) > 64 {
        return r.invalid("Invalid block context map: too big");
    }
    let n = 3 * NUM_ORDERS as usize * m.num_dc_ctxs * (nq + 1);
    m.ctx_map = entropy::context_map(r, n as u32)?.0;
    m.num_ctxs = *m.ctx_map.iter().max().unwrap() as usize + 1;
    if m.num_ctxs > 16 {
        return r.invalid("Invalid block context map: too many distinct contexts");
    }
    r.end();
    Ok(m)
}

/// Returns (base_correlation_x, base_correlation_b) and whether the map is
/// JPEG-compatible (`ColorCorrelation::IsJPEGCompatible`).
fn lf_channel_correlation(r: &mut Reader) -> R<((f32, f32), bool)> {
    r.begin("LfChannelCorrelation");
    let mut base = [0.0, 1.0];
    let mut jpeg_ok = false;
    if !r.bool("all_default")? {
        let factor = r.u32([c(84), c(256), d(8, 2), d(16, 258)], "colour_factor")?;
        for (n, b) in ["base_correlation_x", "base_correlation_b"].into_iter().zip(&mut base) {
            *b = f16(r, n)?;
            if b.abs() > 4.0 {
                return r.invalid("base correlation is out of range");
            }
        }
        let x = r.bits_dec(8, "x_factor_lf")?;
        let b = r.bits_dec(8, "b_factor_lf")?;
        jpeg_ok = factor == 84 && base == [0.0, 0.0] && x == 128 && b == 128;
    }
    r.end();
    Ok(((base[0], base[1]), jpeg_ok))
}

pub fn lf_global(r: &mut Reader, st: &mut FrameState) -> R<()> {
    let f = st.f;
    r.begin("Quantizer");
    let global_scale = r.u32([d(11, 1), d(11, 2049), d(12, 4097), d(16, 8193)], "global_scale")?;
    let quant_lf = r.u32([c(16), d(5, 1), d(8, 1), d(16, 1)], "quant_lf")?;
    r.end();
    let bctx = block_ctx_map(r)?;
    (st.cfl_base, st.cfl_jpeg_ok) = lf_channel_correlation(r)?;
    let nblocks = f.xsize_blocks * f.ysize_blocks;
    if nblocks > MAX_BLOCKS {
        return r.unsupported("frame is too large");
    }
    let n = nblocks as usize;
    st.vardct = GlobalState {
        global_scale,
        quant_lf,
        block_ctx: bctx,
        have_lf_global: true,
        stride: f.xsize_blocks as usize,
        quant_dc: vec![0; n],
        ac_strategy: vec![INVALID_ACS; n],
        raw_quant_field: vec![0; n],
        epf_sharpness: vec![0; n],
        lf_done: vec![false; f.num_dc_groups as usize],
        meta_done: vec![false; f.num_dc_groups as usize],
        ..Default::default()
    };
    Ok(())
}

// ---------------------------------------------------------------- LfGroup

pub fn lf_coefficients(r: &mut Reader, st: &mut FrameState, group: u64) -> R<()> {
    let f = st.f;
    if !st.vardct.have_lf_global {
        return r.unsupported("depends on LfGlobal, which failed");
    }
    let rect = dc_group_rect(f, group);
    r.begin("LfCoefficients");
    r.bits_dec(2, "extra_precision")?;
    // libjxl stores the channels as Y, X, B (and does not update the
    // channel shifts when shrinking them for chroma subsampling).
    let mut img = Image { bitdepth: st.img.bits_per_sample, channels: Vec::new(), ..Default::default() };
    for ci in 0..3 {
        let c = if ci < 2 { ci ^ 1 } else { ci };
        img.channels.push(Channel::new(rect.w >> f.hshift(c), rect.h >> f.vshift(c), 0, 0));
    }
    modular::decode(r, &mut img, 1 + group, &modular::Options::default(), &st.modular)?;
    modular::undo_transforms(r, &mut img)?;
    r.end();
    let bctx = &st.vardct.block_ctx;
    if bctx.num_dc_ctxs > 1 {
        if img.channels.len() != 3 {
            return r.invalid("LF image has the wrong number of channels");
        }
        // `in.channel[c < 2 ? c ^ 1 : c]` holds channel c (X, Y, B).
        let chans = [&img.channels[1], &img.channels[0], &img.channels[2]];
        for y in 0..rect.h {
            for x in 0..rect.w {
                let mut bucket = [0usize; 3];
                for cc in 0..3 {
                    let ch = chans[cc];
                    let (sx, sy) = (x >> f.hshift(cc), y >> f.vshift(cc));
                    let Some(&q) = ch.data.get(sy * ch.w + sx).filter(|_| sx < ch.w && sy < ch.h) else {
                        return r.invalid("LF image has the wrong size");
                    };
                    bucket[cc] = bctx.dc_thresholds[cc].iter().filter(|&&t| q > t).count();
                }
                let b = (bucket[0] * (bctx.dc_thresholds[2].len() + 1) + bucket[2]) * (bctx.dc_thresholds[1].len() + 1) + bucket[1];
                st.vardct.quant_dc[(rect.y0 + y) * st.vardct.stride + rect.x0 + x] = b as u8;
            }
        }
    }
    st.vardct.lf_done[group as usize] = true;
    Ok(())
}

pub fn hf_metadata(r: &mut Reader, st: &mut FrameState, group: u64) -> R<()> {
    let f = st.f;
    if !st.vardct.have_lf_global {
        return r.unsupported("depends on LfGlobal, which failed");
    }
    let rect = dc_group_rect(f, group);
    r.begin("HfMetadata");
    let upper_bound = (rect.w * rect.h) as u64;
    let count = r.bits_dec(ceil_log2_nonzero(upper_bound), "nb_blocks")? as usize + 1;
    r.note(format!("count={count}"));
    // YToX, YToB, (AC strategy, quant field), EPF sharpness.
    let (cw, ch_) = (rect.w.div_ceil(8), rect.h.div_ceil(8));
    let mut img = Image {
        bitdepth: st.img.bits_per_sample,
        channels: vec![
            Channel::new(cw, ch_, 3, 3),
            Channel::new(cw, ch_, 3, 3),
            Channel::new(count, 2, 0, 0),
            Channel::new(rect.w, rect.h, 0, 0),
        ],
        ..Default::default()
    };
    let stream_id = 1 + 2 * f.num_dc_groups + group;
    modular::decode(r, &mut img, stream_id, &modular::Options::default(), &st.modular)?;
    modular::undo_transforms(r, &mut img)?;
    r.end();
    if img.channels.len() != 4
        || (img.channels[2].w, img.channels[2].h) != (count, 2)
        || (img.channels[3].w, img.channels[3].h) != (rect.w, rect.h)
        || img.channels[2].data.len() != count * 2
        || img.channels[3].data.len() != rect.w * rect.h
    {
        return r.invalid("HF metadata image has the wrong shape");
    }
    let is444 = is_444(f);
    let v = &mut st.vardct;
    let (acs_row, qf_row) = (&img.channels[2].data[..count], &img.channels[2].data[count..]);
    let sharp = &img.channels[3];
    let xlim = rect.x0 + rect.w;
    let ylim = rect.y0 + rect.h;
    let mut num = 0;
    let mut used = 0u32;
    for iy in 0..rect.h {
        let y = rect.y0 + iy;
        for ix in 0..rect.w {
            let x = rect.x0 + ix;
            let pos = y * v.stride + x;
            let sharpness = sharp.data[iy * rect.w + ix];
            if !(0..EPF_SHARP_ENTRIES).contains(&sharpness) {
                return r.invalid("Corrupted sharpness field");
            }
            v.epf_sharpness[pos] = sharpness as u8;
            if v.ac_strategy[pos] != INVALID_ACS {
                continue;
            }
            if num >= count {
                return r.invalid("Corrupted stream");
            }
            let raw = acs_row[num];
            if !(0..NUM_STRATEGIES as i32).contains(&raw) {
                return r.invalid("Invalid AC strategy");
            }
            let raw = raw as usize;
            used |= 1 << raw;
            let (cx, cy) = (COVERED_X[raw] as usize, COVERED_Y[raw] as usize);
            if (cx > 1 || cy > 1) && !is444 {
                return r.invalid("AC strategy not compatible with chroma subsampling");
            }
            // Ensure that blocks do not overflow *AC* groups.
            let next_x_ac = (x / GROUP_DIM_IN_BLOCKS + 1) * GROUP_DIM_IN_BLOCKS;
            let next_y_ac = (y / GROUP_DIM_IN_BLOCKS + 1) * GROUP_DIM_IN_BLOCKS;
            if x + cx > next_x_ac || x + cx > xlim {
                return r.invalid("Invalid AC strategy, x overflow");
            }
            if y + cy > next_y_ac || y + cy > ylim {
                return r.invalid("Invalid AC strategy, y overflow");
            }
            for jy in 0..cy {
                for jx in 0..cx {
                    let p = (y + jy) * v.stride + x + jx;
                    if v.ac_strategy[p] != INVALID_ACS {
                        return r.invalid("Invalid AC strategy: block overlap");
                    }
                    v.ac_strategy[p] = (raw as u8) << 1 | (jy | jx == 0) as u8;
                }
            }
            v.raw_quant_field[pos] = 1 + qf_row[num].clamp(0, QUANT_MAX - 1);
            num += 1;
        }
    }
    v.used_acs |= used;
    v.meta_done[group as usize] = true;
    Ok(())
}

// ---------------------------------------------------------------- HfGlobal

fn dct_params(r: &mut Reader, what: &str) -> R<DctParams> {
    r.begin(what);
    let n = r.bits_dec(4, "num_distance_bands_minus_1")? as usize + 1;
    let mut p = DctParams::default();
    for bands in &mut p.bands {
        for i in 0..n {
            let v = f16(r, "distance_band")?;
            if i == 0 && v < ALMOST_ZERO {
                return r.invalid("Distance band seed is too small");
            }
            bands.push(if i == 0 { v * 64.0 } else { v });
        }
    }
    r.end();
    Ok(p)
}

fn quant_encoding(r: &mut Reader, st: &FrameState, idx: usize) -> R<QuantParams> {
    r.begin("QuantEncoding");
    r.note(format!("table={idx}"));
    let single = QUANT_TABLE_X[idx] * QUANT_TABLE_Y[idx] == 1;
    let mode = r.bits_dec(3, "mode")? as usize;
    r.note(QUANT_MODES[mode]);
    if (1..=5).contains(&mode) && !single {
        return r.invalid("Invalid mode");
    }
    // Reads n F16 values that must not be (nearly) zero, scaled by `scale`.
    let nonzero = |r: &mut Reader, out: &mut [f32], name: &str, msg: &str, scale: f32| -> R<()> {
        for o in out {
            let v = f16(r, name)?;
            if v.abs() < ALMOST_ZERO {
                return r.invalid(msg.to_string());
            }
            *o = v * scale;
        }
        Ok(())
    };
    let p = match mode {
        // The predefined table index takes ceil(log2(1)) = 0 bits.
        0 => QuantParams::Library,
        1 => {
            let mut w = [[0f32; 3]; 3];
            for c in &mut w {
                nonzero(r, c, "idweight", "ID Quantizer is too small", 64.0)?;
            }
            QuantParams::Id(w)
        }
        2 => {
            let mut w = [[0f32; 6]; 3];
            for c in &mut w {
                nonzero(r, c, "dct2weight", "Quantizer is too small", 64.0)?;
            }
            QuantParams::Dct2(w)
        }
        3 => {
            let mut m = [[0f32; 2]; 3];
            for c in &mut m {
                nonzero(r, c, "dct4multiplier", "DCT4 multiplier is too small", 1.0)?;
            }
            QuantParams::Dct4 { mult: m, dct: dct_params(r, "DctParams")? }
        }
        4 => {
            let mut m = [0f32; 3];
            nonzero(r, &mut m, "dct4x8multiplier", "DCT4X8 multiplier is too small", 1.0)?;
            QuantParams::Dct4x8 { mult: m, dct: dct_params(r, "DctParams")? }
        }
        5 => {
            let mut w = [[0f32; 9]; 3];
            for c in &mut w {
                for (i, o) in c.iter_mut().enumerate() {
                    *o = f16(r, "afv_weight")? * if i < 6 { 64.0 } else { 1.0 };
                }
            }
            let dct = dct_params(r, "DctParams")?;
            QuantParams::Afv { weights: w, dct, dct4x4: dct_params(r, "DctParamsAfv4x4")? }
        }
        6 => QuantParams::Dct(dct_params(r, "DctParams")?),
        _ => {
            let den = f16(r, "qtable_den")?;
            if den < ALMOST_ZERO {
                return r.invalid("Invalid qtable_den: value too small");
            }
            let (w, h) = (QUANT_TABLE_X[idx] * 8, QUANT_TABLE_Y[idx] * 8);
            let mut img = Image { bitdepth: 8, channels: vec![Channel::new(w, h, 0, 0); 3], ..Default::default() };
            let stream_id = 1 + 3 * st.f.num_dc_groups + idx as u64;
            modular::decode(r, &mut img, stream_id, &modular::Options::default(), &st.modular)?;
            modular::undo_transforms(r, &mut img)?;
            if img.channels.iter().any(|ch| ch.data.iter().any(|&v| v <= 0)) {
                return r.invalid("Invalid raw quantization table");
            }
            let table = img.channels.iter().flat_map(|ch| ch.data.iter().copied()).collect();
            QuantParams::Raw { den, table }
        }
    };
    r.end();
    Ok(p)
}

/// Reads the coefficient orders of one pass (`DecodeCoeffOrders`). Only the
/// syntax matters here, so the permutations themselves are discarded.
fn coeff_orders(r: &mut Reader, used_orders: u32) -> R<()> {
    if used_orders == 0 {
        return Ok(());
    }
    let code = Code::parse(r, 8)?;
    let mut s = Stream::begin(&code, r)?;
    let mut computed = 0u32;
    for o in 0..NUM_STRATEGIES {
        let ord = STRATEGY_ORDER[o] as u32;
        if computed & (1 << ord) != 0 {
            continue;
        }
        computed |= 1 << ord;
        if used_orders & (1 << ord) == 0 {
            continue;
        }
        let llf = COVERED_X[o] as u32 * COVERED_Y[o] as u32;
        for ch in 0..3 {
            r.begin("CoeffOrder");
            r.note(format!("order={ord} c={ch}"));
            entropy::permutation(r, &mut s, 64 * llf, llf)?;
            r.end();
        }
    }
    s.finish(r)
}

pub fn hf_global(r: &mut Reader, st: &mut FrameState) -> R<()> {
    let f = st.f;
    if !st.vardct.have_lf_global {
        return r.unsupported("depends on LfGlobal, which failed");
    }
    if st.vardct.meta_done.iter().any(|&d| !d) {
        return r.unsupported("depends on HF metadata of an LF group that failed");
    }
    r.begin("DequantMatrices");
    if !r.bool("all_default")? {
        let mut params = Vec::new();
        for idx in 0..NUM_QUANT_TABLES as usize {
            params.push(quant_encoding(r, st, idx)?);
        }
        st.vardct.quant_jpeg_ok =
            matches!(&params[0], QuantParams::Raw { den, .. } if (den - 1.0 / (8.0 * 255.0)).abs() <= 1e-8);
        st.vardct.quant_jpeg_range_ok =
            !matches!(&params[0], QuantParams::Raw { table, .. } if table.iter().any(|&v| v >= 65536));
        // `EnsureComputed`: only the tables of used AC strategies.
        for (acs, &table) in crate::quant::ACS_TO_TABLE.iter().enumerate() {
            if st.vardct.used_acs & (1 << acs) != 0
                && let Err(e) = crate::quant::check(&params[table], table)
            {
                return r.invalid(format!("{e} (table {table})"));
            }
        }
    }
    r.end();
    let nbits = ceil_log2_nonzero(f.num_groups);
    let num_histograms = r.bits_dec(nbits, "num_hf_presets_minus_1")? as u32 + 1;
    let num_contexts = num_histograms as usize * st.vardct.block_ctx.num_ac_contexts();
    let mut codes = Vec::new();
    for pass in 0..f.num_passes {
        r.begin("HfPass");
        r.note(format!("pass={pass}"));
        let used_orders = r.u32([c(0x5f), c(0x13), c(0), d(NUM_ORDERS, 0)], "used_orders")?;
        r.set_disp(crate::trace::Disp::Hex);
        coeff_orders(r, used_orders)?;
        codes.push(Code::parse(r, num_contexts as u32)?);
        r.end();
    }
    st.vardct.num_histograms = num_histograms;
    st.vardct.codes = codes;
    st.vardct.hf_global_done = true;
    Ok(())
}

// ---------------------------------------------------------------- PassGroup

/// `ZeroDensityContext` from libjxl's `ac_context.h`.
fn zero_density_context(nonzeros_left: usize, k: usize, covered: usize, log2_covered: usize, prev: usize) -> usize {
    let nzl = (nonzeros_left + covered - 1) >> log2_covered;
    let k = k >> log2_covered;
    (COEFF_NUM_NONZERO_CONTEXT[nzl] as usize + COEFF_FREQ_CONTEXT[k] as usize) * 2 + prev
}

/// Like libjxl, reads past the end of the section give zeros: the per-block
/// checks and the ANS final state come before the bounds check.
pub fn pass_group(r: &mut Reader, st: &mut FrameState, pass: u32, group: u64) -> R<()> {
    r.zero_fill = true;
    let res = pass_group_inner(r, st, pass, group);
    r.zero_fill = false;
    res?;
    if r.pos() > r.limit() {
        return Err(Error::Eof { at: r.limit(), want: r.pos() - r.limit(), limit: r.limit() });
    }
    Ok(())
}

fn pass_group_inner(r: &mut Reader, st: &mut FrameState, pass: u32, group: u64) -> R<()> {
    let f = st.f;
    let v = &st.vardct;
    if !v.have_lf_global || !v.hf_global_done {
        return r.unsupported("depends on a section that failed");
    }
    let rect = ac_group_rect(f, group);
    // The DC group holding this group's blocks.
    let dcg = (rect.y0 / f.group_dim as usize) as u64 * f.xsize_dc_groups + (rect.x0 / f.group_dim as usize) as u64;
    if !v.meta_done[dcg as usize]
        || (v.block_ctx.num_dc_ctxs > 1 && f.flags & FLAG_USE_DC_FRAME == 0 && !v.lf_done[dcg as usize])
    {
        return r.unsupported("depends on an LF group that failed");
    }
    let Some(code) = v.codes.get(pass as usize) else {
        return r.invalid("pass out of range");
    };
    let bctx = &v.block_ctx;
    r.begin("HfCoefficients");
    let sel_bits = ceil_log2_nonzero(v.num_histograms as u64);
    let hist = r.bits_dec(sel_bits, "hist_idx")? as u32;
    if hist >= v.num_histograms {
        return r.invalid("Invalid histogram selector");
    }
    let ctx_offset = hist as usize * bctx.num_ac_contexts();
    let mut s = Stream::begin(code, r)?;
    let (hs, vs): ([u32; 3], [u32; 3]) = (std::array::from_fn(|c| f.hshift(c)), std::array::from_fn(|c| f.vshift(c)));
    // Number of nonzero coefficients (per 8x8 block) of each channel.
    let (gw, gh) = (rect.w, rect.h);
    // An AC coefficient of Y beyond the JPEG range (+-4095) cannot be written
    // as JPEG; X and B can still be brought back by chroma-from-luma.
    let mut overflow = false;
    let mut nzs = [vec![0i32; gw * gh], vec![0i32; gw * gh], vec![0i32; gw * gh]];
    let mut by = 0;
    while by < gh {
        let mut bx = 0;
        while bx < gw {
            let pos = (rect.y0 + by) * v.stride + rect.x0 + bx;
            let acs = v.ac_strategy[pos];
            if acs == INVALID_ACS {
                return r.invalid("block without AC strategy");
            }
            let raw = (acs >> 1) as usize;
            let (cx, cy) = (COVERED_X[raw] as usize, COVERED_Y[raw] as usize);
            // Can only happen in the second or lower rows of a varblock.
            if acs & 1 == 0 {
                bx += cx;
                continue;
            }
            let log2 = LOG2_COVERED[raw] as usize;
            let covered = 1usize << log2;
            let size = covered * 64;
            let ord = STRATEGY_ORDER[raw] as usize;
            for ch in [1usize, 0, 2] {
                let (sbx, sby) = (bx >> hs[ch], by >> vs[ch]);
                if sbx << hs[ch] != bx || sby << vs[ch] != by {
                    continue;
                }
                let nz = &mut nzs[ch];
                // PredictFromTopAndLeft
                let predicted = if sbx == 0 {
                    if sby == 0 { 32 } else { nz[(sby - 1) * gw] }
                } else if sby == 0 {
                    nz[sby * gw + sbx - 1]
                } else {
                    (nz[(sby - 1) * gw + sbx] + nz[sby * gw + sbx - 1] + 1) / 2
                };
                // libjxl indexes the quantization field with the subsampled
                // block column (but the full-resolution row).
                let qf = v.raw_quant_field[(rect.y0 + by) * v.stride + rect.x0 + sbx] as u32;
                let qdc = v.quant_dc[pos] as usize;
                let block_ctx = bctx.context(qdc, qf, ord, ch);
                let nzero_ctx = bctx.non_zero_context(predicted as u32, block_ctx) + ctx_offset;
                let mut nzeros = s.read(r, nzero_ctx as u32)? as usize;
                r.note_sym(&format!("nz c{ch} b{},{}", rect.x0 + bx, rect.y0 + by));
                if nzeros > size - covered {
                    return r.invalid(format!("Invalid AC: nzeros {nzeros} too large for {covered} 8x8 blocks"));
                }
                let val = ((nzeros + covered - 1) >> log2) as i32;
                if sby + cy > gh || sbx + cx > gw {
                    return r.invalid("block exceeds its group");
                }
                for yy in 0..cy {
                    for xx in 0..cx {
                        nz[(sby + yy) * gw + sbx + xx] = val;
                    }
                }
                let histo_offset = ctx_offset + bctx.zero_density_offset(block_ctx);
                let mut prev = if nzeros > size / 16 { 0 } else { 1 };
                let mut k = covered;
                while k < size && nzeros != 0 {
                    let ctx = histo_offset + zero_density_context(nzeros, k, covered, log2, prev);
                    let u = s.read(r, ctx as u32)?;
                    overflow |= ch == 1 && u.div_ceil(2) > 4095;
                    prev = (u != 0) as usize;
                    nzeros -= prev;
                    k += 1;
                }
                if nzeros != 0 {
                    return r.invalid(format!(
                        "Invalid AC: nzeros at end of block is {nzeros}, should be 0 (block {bx},{by}, channel {ch})"
                    ));
                }
            }
            bx += cx;
        }
        by += 1;
    }
    s.finish(r)?;
    r.end();
    st.jpeg_coeff_overflow |= overflow;
    Ok(())
}
