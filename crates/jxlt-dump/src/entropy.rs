//! Entropy decoding (Annex C), traced. Ported from jxl-oxide/libjxl.

use crate::trace::{Disp, LiveSym, Mark, Part, R, Reader, Tok, c, d};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HybridCfg {
    pub split_exponent: u32,
    pub msb_in_token: u32,
    pub lsb_in_token: u32,
}

impl HybridCfg {
    pub fn split(&self) -> u32 {
        1 << self.split_exponent
    }
}

/// Number of bits needed to store values in `0..=x`.
pub fn add_log2_ceil(x: u32) -> u32 {
    if x >= 0x8000_0000 { 32 } else { (x + 1).next_power_of_two().trailing_zeros() }
}

fn hybrid_cfg(r: &mut Reader, log_alpha: u32) -> R<HybridCfg> {
    r.begin("HybridUintConfig");
    let split_exponent = r.bits_dec(add_log2_ceil(log_alpha), "split_exponent")? as u32;
    let (mut msb, mut lsb) = (0, 0);
    if split_exponent != log_alpha {
        msb = r.bits_dec(add_log2_ceil(split_exponent), "msb_in_token")? as u32;
        if msb > split_exponent {
            return r.invalid("msb_in_token > split_exponent");
        }
        lsb = r.bits_dec(add_log2_ceil(split_exponent - msb), "lsb_in_token")? as u32;
    }
    if msb + lsb > split_exponent {
        return r.invalid("msb_in_token + lsb_in_token > split_exponent");
    }
    r.end();
    Ok(HybridCfg { split_exponent, msb_in_token: msb, lsb_in_token: lsb })
}

// ---------------------------------------------------------------- ANS

#[derive(Debug, Clone, Copy, Default)]
struct Bucket {
    alias_symbol: u16,
    alias_cutoff: u16,
    alias_offset: u16,
    dist: u16,
    alias_dist: u16,
}

#[derive(Debug, Clone)]
pub struct AnsHist {
    pub dist: Vec<u16>,
    buckets: Vec<Bucket>,
    log_bucket_size: u32,
}

fn read_u8_untraced(r: &mut Reader) -> R<u32> {
    Ok(if r.read_untraced(1)? == 1 {
        let n = r.read_untraced(3)? as u32;
        (1 << n) + r.read_untraced(n)? as u32
    } else {
        0
    })
}

fn read_logcount(r: &mut Reader) -> R<u16> {
    Ok(match r.read_untraced(3)? {
        0 => 10,
        1 => {
            for v in [4, 0, 11, 13] {
                if r.read_untraced(1)? == 1 {
                    return Ok(v);
                }
            }
            12
        }
        2 => 7,
        3 => {
            if r.read_untraced(1)? == 1 {
                1
            } else {
                3
            }
        }
        4 => 6,
        5 => 8,
        6 => 9,
        _ => {
            if r.read_untraced(1)? == 1 {
                2
            } else {
                5
            }
        }
    })
}

impl AnsHist {
    fn parse(r: &mut Reader, log_alpha: u32) -> R<AnsHist> {
        let table_size = 1usize << log_alpha;
        let log_bucket_size = 12 - log_alpha;
        let mut dist = vec![0u16; table_size];
        r.begin("AnsHistogram");
        let alphabet_size;
        if r.bool("is_simple")? {
            if r.bool("is_binary")? {
                let v0 = r.coded("symbol", read_u8_untraced)? as usize;
                let v1 = r.coded("symbol", read_u8_untraced)? as usize;
                if v0 == v1 {
                    return r.invalid("binary histogram with equal symbols");
                }
                alphabet_size = v0.max(v1) + 1;
                if alphabet_size > table_size {
                    return r.invalid("histogram symbol out of range");
                }
                let p = r.bits_dec(12, "prob")? as u16;
                dist[v0] = p;
                dist[v1] = 4096 - p;
            } else {
                let v = r.coded("symbol", read_u8_untraced)? as usize;
                alphabet_size = v + 1;
                if alphabet_size > table_size {
                    return r.invalid("histogram symbol out of range");
                }
                dist[v] = 4096;
            }
        } else if r.bool("is_flat")? {
            alphabet_size = r.coded("alphabet_size_minus_1", read_u8_untraced)? as usize + 1;
            if alphabet_size > table_size {
                return r.invalid("histogram alphabet too large");
            }
            let base = 4096 / alphabet_size;
            let left = 4096 % alphabet_size;
            for (i, x) in dist.iter_mut().take(alphabet_size).enumerate() {
                *x = (base + (i < left) as usize) as u16;
            }
        } else {
            let shift = r.coded("shift", |r| {
                let mut len = 0;
                while len < 3 && r.read_untraced(1)? == 1 {
                    len += 1;
                }
                Ok((r.read_untraced(len)? + (1 << len) - 1) as u32)
            })? as i32;
            if shift > 13 {
                return r.invalid("histogram shift > 13");
            }
            alphabet_size = r.coded("alphabet_size_minus_3", read_u8_untraced)? as usize + 3;
            if alphabet_size > table_size {
                return r.invalid("histogram alphabet too large");
            }
            let mut repeat_ranges = Vec::new();
            let mut omit: Option<(u16, usize)> = None;
            let mut idx = 0;
            while idx < alphabet_size {
                dist[idx] = r.coded("logcount", read_logcount)?;
                if dist[idx] == 13 {
                    let rc = r.coded("repeat_minus_4", read_u8_untraced)? as usize + 4;
                    if idx + rc > alphabet_size {
                        return r.invalid("histogram repeat runs past the alphabet");
                    }
                    repeat_ranges.push(idx..idx + rc);
                    idx += rc;
                    continue;
                }
                match &mut omit {
                    Some((log, pos)) => {
                        if dist[idx] > *log {
                            *log = dist[idx];
                            *pos = idx;
                        }
                    }
                    None => omit = Some((dist[idx], idx)),
                }
                idx += 1;
            }
            let Some((_, omit_pos)) = omit else {
                return r.invalid("histogram without any explicit logcount");
            };
            if dist.get(omit_pos + 1) == Some(&13) {
                return r.invalid("histogram omitted position followed by a repeat");
            }
            let mut rr = 0;
            let mut acc: u32 = 0;
            let mut prev = 0u16;
            for i in 0..table_size {
                if rr < repeat_ranges.len() && repeat_ranges[rr].start <= i {
                    if repeat_ranges[rr].end == i {
                        rr += 1;
                    } else {
                        dist[i] = prev;
                        acc += prev as u32;
                        if acc > 4096 {
                            return r.invalid("histogram sum exceeds 4096");
                        }
                        continue;
                    }
                }
                let code = dist[i];
                if code == 0 || i == omit_pos {
                    prev = 0;
                    continue;
                }
                if code > 1 {
                    let zeros = code as i32 - 1;
                    let bitcount = (shift - ((12 - zeros) >> 1)).clamp(0, zeros);
                    let extra = if bitcount > 0 { r.bits_dec(bitcount as u32, "mantissa")? as u16 } else { 0 };
                    dist[i] = (1 << zeros) + (extra << (zeros - bitcount));
                } else {
                    dist[i] = 1;
                }
                prev = dist[i];
                acc += dist[i] as u32;
                if acc > 4096 {
                    return r.invalid("histogram sum exceeds 4096");
                }
            }
            dist[omit_pos] = (4096 - acc) as u16;
        }
        r.note(format!("dist={}", crate::trace::compact_list(&dist[..alphabet_size])));
        r.end();
        Ok(Self::with_dist(dist, log_bucket_size))
    }

    pub fn with_dist(dist: Vec<u16>, log_bucket_size: u32) -> AnsHist {
        let bucket_size = 1u16 << log_bucket_size;
        let table_size = dist.len();
        if let Some(single) = dist.iter().position(|&x| x == 4096) {
            let buckets = (0..table_size)
                .map(|i| Bucket {
                    alias_symbol: single as u16,
                    alias_cutoff: 0,
                    alias_offset: bucket_size * i as u16,
                    dist: dist[i],
                    alias_dist: 4096,
                })
                .collect();
            return AnsHist { dist, buckets, log_bucket_size };
        }
        struct W {
            dist: u16,
            sym: u16,
            off: u16,
            cutoff: u16,
        }
        let mut w: Vec<W> =
            dist.iter().enumerate().map(|(i, &x)| W { dist: x, sym: i as u16, off: 0, cutoff: x }).collect();
        let mut under = Vec::new();
        let mut over = Vec::new();
        for (i, b) in w.iter().enumerate() {
            match b.dist.cmp(&bucket_size) {
                std::cmp::Ordering::Less => under.push(i),
                std::cmp::Ordering::Equal => {}
                std::cmp::Ordering::Greater => over.push(i),
            }
        }
        while let (Some(o), Some(u)) = (over.pop(), under.pop()) {
            let by = bucket_size - w[u].cutoff;
            w[o].cutoff -= by;
            w[u].sym = o as u16;
            w[u].off = w[o].cutoff;
            match w[o].cutoff.cmp(&bucket_size) {
                std::cmp::Ordering::Less => under.push(o),
                std::cmp::Ordering::Equal => {}
                std::cmp::Ordering::Greater => over.push(o),
            }
        }
        let buckets = (0..table_size)
            .map(|i| {
                let b = &w[i];
                if b.cutoff == bucket_size {
                    Bucket { alias_symbol: i as u16, alias_cutoff: 0, alias_offset: 0, dist: b.dist, alias_dist: b.dist }
                } else {
                    Bucket {
                        alias_symbol: b.sym,
                        alias_cutoff: b.cutoff,
                        alias_offset: b.off.wrapping_sub(b.cutoff),
                        dist: b.dist,
                        alias_dist: w[b.sym as usize].dist,
                    }
                }
            })
            .collect();
        AnsHist { dist, buckets, log_bucket_size }
    }

    /// Maps the low 12 bits of the state to (symbol, offset within symbol).
    pub fn lookup(&self, idx: u32) -> (u32, u32, u32) {
        let i = (idx >> self.log_bucket_size) as usize;
        let pos = idx & ((1 << self.log_bucket_size) - 1);
        let b = self.buckets[i];
        if pos >= b.alias_cutoff as u32 {
            (b.alias_symbol as u32, (b.alias_offset as u32).wrapping_add(pos) & 0xffff, b.alias_dist as u32)
        } else {
            (i as u32, pos, b.dist as u32)
        }
    }
}

// ---------------------------------------------------------------- prefix

#[derive(Debug, Clone)]
pub struct PrefixHist {
    pub lengths: Vec<u8>,
    /// Canonical decoding tables.
    first_code: [u32; 16],
    count: [u32; 16],
    offset: [u32; 16],
    sorted: Vec<u16>,
    single: Option<u16>,
}

impl PrefixHist {
    /// The symbol of a zero-bit single-symbol code.
    pub fn single_symbol(&self) -> Option<u16> {
        self.single
    }

    fn single(sym: u16, alphabet: usize) -> Self {
        let mut lengths = vec![0; alphabet];
        if (sym as usize) < alphabet {
            lengths[sym as usize] = 0;
        }
        PrefixHist { lengths, first_code: [0; 16], count: [0; 16], offset: [0; 16], sorted: vec![], single: Some(sym) }
    }

    fn from_lengths(lengths: Vec<u8>) -> Option<Self> {
        let mut count = [0u32; 16];
        for &l in &lengths {
            count[l as usize] += 1;
        }
        count[0] = 0;
        // Kraft check: must be complete.
        let kraft: u64 = (1..16).map(|l| (count[l] as u64) << (15 - l)).sum();
        if kraft != 1 << 15 {
            return None;
        }
        let mut first_code = [0u32; 16];
        let mut offset = [0u32; 16];
        let mut code = 0u32;
        let mut off = 0u32;
        for l in 1..16 {
            code = (code + count[l - 1]) << 1;
            if l == 1 {
                code = 0;
            }
            first_code[l] = code;
            offset[l] = off;
            off += count[l];
        }
        let mut sorted = Vec::with_capacity(off as usize);
        for l in 1..16u8 {
            for (s, &x) in lengths.iter().enumerate() {
                if x == l {
                    sorted.push(s as u16);
                }
            }
        }
        Some(PrefixHist { lengths, first_code, count, offset, sorted, single: None })
    }

    fn read_untraced(&self, r: &mut Reader) -> R<u32> {
        if let Some(s) = self.single {
            return Ok(s as u32);
        }
        let mut code = 0u32;
        for l in 1..16 {
            code = (code << 1) | r.read_untraced(1)? as u32;
            if code.wrapping_sub(self.first_code[l]) < self.count[l] {
                return Ok(self.sorted[(self.offset[l] + code - self.first_code[l]) as usize] as u32);
            }
        }
        unreachable!("complete prefix code")
    }

    fn parse(r: &mut Reader, alphabet: u32) -> R<Self> {
        r.begin("PrefixCode");
        r.note(format!("alphabet={alphabet}"));
        let h = Self::parse_inner(r, alphabet)?;
        r.end();
        Ok(h)
    }

    fn parse_inner(r: &mut Reader, alphabet: u32) -> R<Self> {
        if alphabet == 1 {
            return Ok(Self::single(0, 1));
        }
        if alphabet > 1 << 15 {
            return r.invalid("prefix alphabet too large");
        }
        let hskip = r.bits(2, "hskip")?;
        if hskip == 1 {
            let abits = alphabet.next_power_of_two().trailing_zeros();
            let nsym = r.bits(2, "nsym_minus_1")? + 1;
            let mut syms = Vec::new();
            for _ in 0..nsym {
                let s = r.bits_dec(abits, "symbol")? as usize;
                if s >= alphabet as usize {
                    return r.invalid("prefix symbol out of range");
                }
                syms.push(s);
            }
            if nsym == 1 {
                return Ok(Self::single(syms[0] as u16, alphabet as usize));
            }
            let lens: Vec<u8> = match nsym {
                2 => vec![1, 1],
                3 => vec![1, 2, 2],
                _ => {
                    if r.bool("tree_select")? {
                        vec![1, 2, 3, 3]
                    } else {
                        vec![2, 2, 2, 2]
                    }
                }
            };
            let mut lengths = vec![0u8; alphabet as usize];
            for (s, l) in syms.iter().zip(lens) {
                if lengths[*s] != 0 {
                    return r.invalid("duplicate symbol in simple prefix code");
                }
                lengths[*s] = l;
            }
            return Self::from_lengths(lengths).map_or_else(|| r.invalid("invalid simple prefix code"), Ok);
        }
        const ORDER: [usize; 18] = [1, 2, 3, 4, 0, 5, 17, 6, 16, 7, 8, 9, 10, 11, 12, 13, 14, 15];
        let mut cl_lens = [0u8; 18];
        let mut acc = 0u32;
        let mut nonzero = 0;
        let mut nonzero_sym = 0;
        for &idx in ORDER.iter().skip(hskip as usize) {
            let len = r.coded("code_length_code_length", |r| {
                let base = match r.read_untraced(2)? {
                    0 => 0,
                    1 => 4,
                    2 => 3,
                    _ => 8,
                };
                Ok(if base == 8 {
                    if r.read_untraced(1)? == 1 {
                        if r.read_untraced(1)? == 1 { 5u8 } else { 1 }
                    } else {
                        2
                    }
                } else {
                    base as u8
                })
            })?;
            cl_lens[idx] = len;
            if len != 0 {
                nonzero += 1;
                nonzero_sym = idx;
                acc += 32 >> len;
                if acc == 32 {
                    break;
                }
                if acc > 32 {
                    return r.invalid("code length code over-subscribed");
                }
            }
        }
        let cl_hist = if nonzero == 1 {
            Self::single(nonzero_sym as u16, 18)
        } else if acc != 32 {
            return r.invalid("incomplete code length code");
        } else {
            let mut l = cl_lens.to_vec();
            // from_lengths expects lengths up to 15; code length codes are <= 5.
            l.truncate(18);
            Self::from_lengths(l).ok_or_else(|| crate::trace::Error::Invalid { at: r.pos(), msg: "bad code length code".into() })?
        };
        let mut lengths = vec![0u8; alphabet as usize];
        let mut acc = 0u32;
        let mut prev_sym = 8u8;
        let mut last_nonzero = 8u8;
        let mut last_repeat = 0usize;
        let mut repeat = 0usize;
        let mut repeat_sym = 0u8;
        let mut i = 0;
        while i < lengths.len() {
            if repeat > 0 {
                lengths[i] = repeat_sym;
                repeat -= 1;
            } else {
                let sym = r.coded("code_length", |r| cl_hist.read_untraced(r))? as u8;
                match sym {
                    0 => {}
                    1..=15 => {
                        lengths[i] = sym;
                        last_nonzero = sym;
                    }
                    16 | 17 => {
                        let nb = if sym == 16 { 2 } else { 3 };
                        repeat = r.bits_dec(nb, "repeat")? as usize + 3;
                        if prev_sym == sym {
                            let mul = if sym == 16 { 3 } else { 7 };
                            let sub = if sym == 16 { 8 } else { 16 };
                            repeat = (repeat + last_repeat * mul).checked_sub(sub).unwrap_or(0);
                            last_repeat += repeat;
                        } else {
                            last_repeat = repeat;
                        }
                        repeat_sym = if sym == 16 { last_nonzero } else { 0 };
                        if repeat == 0 {
                            return r.invalid("invalid code length repeat");
                        }
                        lengths[i] = repeat_sym;
                        repeat -= 1;
                    }
                    _ => unreachable!(),
                }
                prev_sym = sym;
            }
            if lengths[i] != 0 {
                acc += 1 << (15 - lengths[i] as u32);
                if acc > 1 << 15 {
                    return r.invalid("prefix code over-subscribed");
                }
                if acc == 1 << 15 && repeat == 0 {
                    break;
                }
            }
            i += 1;
        }
        if acc != 1 << 15 || repeat > 0 {
            return r.invalid("incomplete prefix code");
        }
        Self::from_lengths(lengths).map_or_else(|| r.invalid("invalid prefix code"), Ok)
    }
}

// ---------------------------------------------------------------- code

#[derive(Debug, Clone)]
pub struct Lz77Cfg {
    pub min_symbol: u32,
    pub min_length: u32,
    pub len_cfg: HybridCfg,
}

#[derive(Debug, Clone)]
pub enum Hists {
    Prefix(Vec<PrefixHist>),
    Ans { log_alpha: u32, hists: Vec<AnsHist> },
}

#[derive(Debug, Clone)]
pub struct Code {
    /// Index in `Reader::codes`.
    pub id: usize,
    /// Contexts requested by the caller (without the LZ77 distance context).
    pub num_ctx: u32,
    pub lz77: Option<Lz77Cfg>,
    pub clusters: Vec<u8>,
    pub configs: Vec<HybridCfg>,
    pub hists: Hists,
}

pub fn context_map(r: &mut Reader, num_dist: u32) -> R<Vec<u8>> {
    if num_dist == 1 {
        return Ok(vec![0]);
    }
    r.begin("ContextMap");
    let map = if r.bool("is_simple")? {
        let nbits = r.bits(2, "nbits")? as u32;
        let mut m = Vec::with_capacity(num_dist as usize);
        for _ in 0..num_dist {
            m.push(if nbits > 0 { r.bits(nbits, "cluster")? as u8 } else {
                0
            });
        }
        m
    } else {
        let use_mtf = r.bool("use_mtf")?;
        let code = Code::parse_inner(r, 1, num_dist > 2)?;
        let mut s = Stream::begin(&code, r)?;
        let mut m = Vec::with_capacity(num_dist as usize);
        for _ in 0..num_dist {
            let v = s.read(r, 0)?;
            if v > 255 {
                return r.invalid(format!("cluster index {v} too large"));
            }
            m.push(v as u8);
        }
        s.finish(r)?;
        if use_mtf {
            let mut mtf: Vec<u8> = (0..=255).collect();
            for x in m.iter_mut() {
                let i = *x as usize;
                let v = mtf[i];
                mtf.copy_within(0..i, 1);
                mtf[0] = v;
                *x = v;
            }
        }
        m
    };
    let n = *map.iter().max().unwrap() as usize + 1;
    let mut seen = vec![false; n];
    for &x in &map {
        seen[x as usize] = true;
    }
    if seen.iter().any(|s| !s) {
        return r.invalid("context map has a hole");
    }
    r.note(format!("map={}", crate::trace::compact_list(&map)));
    r.end();
    Ok(map)
}

impl Code {
    /// The only token a context can produce, if its histogram is degenerate.
    pub fn degenerate(&self, ctx: u32) -> Option<u32> {
        let cl = self.clusters[ctx as usize] as usize;
        match &self.hists {
            Hists::Prefix(h) => h[cl].single.map(|s| s as u32),
            Hists::Ans { hists, .. } => hists[cl].dist.iter().position(|&d| d == 4096).map(|p| p as u32),
        }
    }

    /// Reads an entropy code for `num_ctx` contexts.
    pub fn parse(r: &mut Reader, num_ctx: u32) -> R<Code> {
        Self::parse_inner(r, num_ctx, true)
    }

    fn parse_inner(r: &mut Reader, num_ctx: u32, allow_lz77: bool) -> R<Code> {
        let id = r.codes.len();
        r.codes.push(None);
        let pos = r.pos();
        r.push(Tok::Mark(Mark::CodeBegin { id, pos }));
        let code = Self::parse_header(r, num_ctx, allow_lz77, id)?;
        let pos = r.pos();
        r.push(Tok::Mark(Mark::CodeEnd { pos }));
        r.codes[id] = Some(code.clone());
        Ok(code)
    }

    fn parse_header(r: &mut Reader, num_ctx: u32, allow_lz77: bool, id: usize) -> R<Code> {
        r.begin("EntropyCode");
        r.note(format!("ctxs={num_ctx}"));
        let lz77 = if r.bool("lz77_enabled")? {
            if !allow_lz77 {
                return r.invalid("LZ77 is not allowed here");
            }
            let min_symbol = r.u32([c(224), c(512), c(4096), d(15, 8)], "min_symbol")?;
            let min_length = r.u32([c(3), c(4), d(2, 5), d(8, 9)], "min_length")?;
            let len_cfg = hybrid_cfg(r, 8)?;
            Some(Lz77Cfg { min_symbol, min_length, len_cfg })
        } else {
            None
        };
        let num_dist = num_ctx + lz77.is_some() as u32;
        let clusters = context_map(r, num_dist)?;
        let num_clusters = *clusters.iter().max().unwrap() as u32 + 1;
        let prefix = r.bool("use_prefix_code")?;
        let log_alpha = if prefix { 15 } else { r.bits(2, "log_alpha_size_minus_5")? as u32 + 5 };
        let mut configs = Vec::new();
        for _ in 0..num_clusters {
            configs.push(hybrid_cfg(r, log_alpha)?);
        }
        let hists = if prefix {
            let mut counts = Vec::new();
            for _ in 0..num_clusters {
                let n = r.coded("alphabet_size", |r| {
                    Ok(if r.read_untraced(1)? == 1 {
                        let n = r.read_untraced(4)? as u32;
                        1 + (1u32 << n) + r.read_untraced(n)? as u32
                    } else {
                        1
                    })
                })?;
                if n > 1 << 15 {
                    return r.invalid("prefix alphabet too large");
                }
                counts.push(n);
            }
            let mut v = Vec::new();
            for n in counts {
                v.push(PrefixHist::parse(r, n)?);
            }
            Hists::Prefix(v)
        } else {
            let mut v = Vec::new();
            for _ in 0..num_clusters {
                v.push(AnsHist::parse(r, log_alpha)?);
            }
            Hists::Ans { log_alpha, hists: v }
        };
        r.end();
        Ok(Code { id, num_ctx, lz77, clusters, configs, hists })
    }
}

// ---------------------------------------------------------------- streams

const SPECIAL_DISTANCES: [[i8; 2]; 120] = [
    [0, 1], [1, 0], [1, 1], [-1, 1], [0, 2], [2, 0], [1, 2], [-1, 2], [2, 1], [-2, 1],
    [2, 2], [-2, 2], [0, 3], [3, 0], [1, 3], [-1, 3], [3, 1], [-3, 1], [2, 3], [-2, 3],
    [3, 2], [-3, 2], [0, 4], [4, 0], [1, 4], [-1, 4], [4, 1], [-4, 1], [3, 3], [-3, 3],
    [2, 4], [-2, 4], [4, 2], [-4, 2], [0, 5], [3, 4], [-3, 4], [4, 3], [-4, 3], [5, 0],
    [1, 5], [-1, 5], [5, 1], [-5, 1], [2, 5], [-2, 5], [5, 2], [-5, 2], [4, 4], [-4, 4],
    [3, 5], [-3, 5], [5, 3], [-5, 3], [0, 6], [6, 0], [1, 6], [-1, 6], [6, 1], [-6, 1],
    [2, 6], [-2, 6], [6, 2], [-6, 2], [4, 5], [-4, 5], [5, 4], [-5, 4], [3, 6], [-3, 6],
    [6, 3], [-6, 3], [0, 7], [7, 0], [1, 7], [-1, 7], [5, 5], [-5, 5], [7, 1], [-7, 1],
    [4, 6], [-4, 6], [6, 4], [-6, 4], [2, 7], [-2, 7], [7, 2], [-7, 2], [3, 7], [-3, 7],
    [7, 3], [-7, 3], [5, 6], [-5, 6], [6, 5], [-6, 5], [8, 0], [4, 7], [-4, 7], [7, 4],
    [-7, 4], [8, 1], [8, 2], [6, 6], [-6, 6], [8, 3], [5, 7], [-5, 7], [7, 5], [-7, 5],
    [8, 4], [6, 7], [-6, 7], [7, 6], [-7, 6], [8, 5], [7, 7], [-7, 7], [8, 6], [8, 7],
];

/// One symbol stream (the lifetime of one ANS state).
pub struct Stream<'c> {
    code: &'c Code,
    state: u32,
    window: Vec<u32>,
    num_to_copy: u32,
    copy_pos: u32,
    num_decoded: u32,
    pub dist_multiplier: u32,
}

impl<'c> Stream<'c> {
    pub fn begin(code: &'c Code, r: &mut Reader) -> R<Self> {
        let pos = r.pos();
        r.push(Tok::Mark(Mark::StreamBegin { code: code.id, pos }));
        let mut state = 0;
        if matches!(code.hists, Hists::Ans { .. }) {
            state = r.bits(32, "ans_state")? as u32;
            r.set_disp(Disp::Hex);
        }
        Ok(Stream { code, state, window: Vec::new(), num_to_copy: 0, copy_pos: 0, num_decoded: 0, dist_multiplier: 0 })
    }

    fn token(&mut self, r: &mut Reader, cluster: usize, parts: &mut Vec<Part>) -> R<u32> {
        match &self.code.hists {
            Hists::Prefix(h) => {
                let pos = r.pos();
                let t = h[cluster].read_untraced(r)?;
                let n = r.pos() - pos;
                if n > 0 {
                    parts.push(Part::Bits { pos, nbits: n });
                }
                Ok(t)
            }
            Hists::Ans { hists, .. } => {
                let (sym, off, dist) = hists[cluster].lookup(self.state & 0xfff);
                let next = (self.state >> 12) * dist + off;
                if next < 1 << 16 {
                    let v = r.read_untraced(16)?;
                    parts.push(Part::U { n: 16, v });
                    self.state = (next << 16) | v as u32;
                } else {
                    self.state = next;
                }
                Ok(sym)
            }
        }
    }

    fn uint(&self, r: &mut Reader, cfg: &HybridCfg, token: u32, parts: &mut Vec<Part>) -> R<u32> {
        if token < cfg.split() {
            return Ok(token);
        }
        let ml = cfg.msb_in_token + cfg.lsb_in_token;
        let n = cfg.split_exponent - ml + ((token - cfg.split()) >> ml);
        if n >= 32 {
            return r.invalid(format!("hybrid uint needs {n} extra bits"));
        }
        let rest = r.read_untraced(n)?;
        if n > 0 {
            parts.push(Part::U { n, v: rest });
        }
        let low = (token & ((1 << cfg.lsb_in_token) - 1)) as u64;
        let t = ((token >> cfg.lsb_in_token) & ((1 << cfg.msb_in_token) - 1)) | (1 << cfg.msb_in_token);
        let v = ((((t as u64) << n) | rest) << cfg.lsb_in_token) | low;
        if v > u32::MAX as u64 {
            return r.invalid("hybrid uint value overflows 32 bits");
        }
        Ok(v as u32)
    }

    /// Reads one value with context `ctx`, recording a symbol token.
    pub fn read(&mut self, r: &mut Reader, ctx: u32) -> R<u32> {
        if ctx >= self.code.num_ctx {
            return r.invalid(format!("context {ctx} out of range"));
        }
        let cluster = self.code.clusters[ctx as usize] as usize;
        let mut parts = Vec::new();
        let annot;
        let mut live = None;
        let v;
        if let Some(lz) = &self.code.lz77 {
            if self.num_to_copy > 0 {
                v = self.window[(self.copy_pos & 0xfffff) as usize];
                self.copy_pos += 1;
                self.num_to_copy -= 1;
                annot = format!("c={ctx} v={v} copied");
            } else {
                let token = self.token(r, cluster, &mut parts)?;
                if token >= lz.min_symbol {
                    if self.num_decoded == 0 {
                        return r.invalid("LZ77 copy before any symbol");
                    }
                    let len = self.uint(r, &lz.len_cfg, token - lz.min_symbol, &mut parts)?;
                    let Some(len) = len.checked_add(lz.min_length) else {
                        return r.invalid("LZ77 length overflow");
                    };
                    let dc = *self.code.clusters.last().unwrap() as usize;
                    let dt = self.token(r, dc, &mut parts)?;
                    let raw = self.uint(r, &self.code.configs[dc], dt, &mut parts)?;
                    let dist = if self.dist_multiplier == 0 {
                        raw
                    } else if raw < 120 {
                        let [o, dd] = SPECIAL_DISTANCES[raw as usize];
                        (o as i32 + self.dist_multiplier as i32 * dd as i32 - 1).max(0) as u32
                    } else {
                        raw - 120
                    };
                    let dist = ((1 << 20) - 1).min(dist).saturating_add(1).min(self.num_decoded);
                    self.copy_pos = self.num_decoded - dist;
                    self.num_to_copy = len;
                    v = self.window[(self.copy_pos & 0xfffff) as usize];
                    self.copy_pos += 1;
                    self.num_to_copy -= 1;
                    annot = format!("c={ctx} lz len={len} dist={raw} v={v}");
                    live = Some(LiveSym::Lz(len as u64, raw as u64));
                } else {
                    v = self.uint(r, &self.code.configs[cluster], token, &mut parts)?;
                    annot = format!("c={ctx} v={v}");
                    live = Some(LiveSym::Val(v as u64));
                }
            }
            let off = (self.num_decoded & 0xfffff) as usize;
            if self.window.len() <= off {
                self.window.push(v);
            } else {
                self.window[off] = v;
            }
            self.num_decoded += 1;
        } else {
            let token = self.token(r, cluster, &mut parts)?;
            v = self.uint(r, &self.code.configs[cluster], token, &mut parts)?;
            annot = format!("c={ctx} v={v}");
            live = Some(LiveSym::Val(v as u64));
        }
        r.push(Tok::Sym { annot, parts, ctx, live, label: String::new() });
        Ok(v)
    }

    /// Checks the final ANS state.
    pub fn finish(self, r: &mut Reader) -> R<()> {
        if matches!(self.code.hists, Hists::Ans { .. }) && self.state != 0x130000 {
            return r.invalid(format!("ANS final state {:#x} != 0x130000", self.state));
        }
        let pos = r.pos();
        r.push(Tok::Mark(Mark::StreamEnd { pos }));
        Ok(())
    }
}

/// Context for permutation and similar varint reads.
pub fn perm_ctx(x: u32) -> u32 {
    add_log2_ceil(x).min(7)
}

/// Reads a permutation of `size` elements, skipping the first `skip`.
pub fn permutation(r: &mut Reader, s: &mut Stream, size: u32, skip: u32) -> R<Vec<u32>> {
    let end = s.read(r, perm_ctx(size))?;
    r.note_sym("perm_end");
    if end > size - skip {
        return r.invalid("invalid permutation length");
    }
    let mut lehmer = Vec::with_capacity(end as usize);
    let mut prev = 0;
    for i in 0..end {
        let v = s.read(r, perm_ctx(prev))?;
        if v >= size - skip - i {
            return r.invalid("invalid permutation entry");
        }
        lehmer.push(v);
        prev = v;
    }
    let mut temp: Vec<u32> = (skip..size).collect();
    let mut perm: Vec<u32> = (0..skip).collect();
    for l in lehmer {
        perm.push(temp.remove(l as usize));
    }
    perm.extend(temp);
    Ok(perm)
}
