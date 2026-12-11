//! Entropy coding primitives: hybrid uints, distributions, ANS and prefix
//! codes. Every encoder-side choice here is a fixed, documented rule so
//! that independent implementations produce identical bits.

/// Bit builder (LSB-first, like the JXL bit reader).
#[derive(Debug, Default, Clone)]
pub struct Bits(pub Vec<bool>);

impl Bits {
    pub fn put(&mut self, n: u32, v: u64) {
        for i in 0..n {
            self.0.push((v >> i) & 1 == 1);
        }
    }

    pub fn bit(&mut self, b: bool) {
        self.0.push(b);
    }

    /// `n` bits, most significant first (prefix codewords).
    pub fn put_msb(&mut self, n: u32, v: u64) {
        for i in (0..n).rev() {
            self.0.push((v >> i) & 1 == 1);
        }
    }
}

/// Number of bits needed to store values in `0..=x`.
pub fn add_log2_ceil(x: u32) -> u32 {
    if x >= 0x8000_0000 { 32 } else { (x + 1).next_power_of_two().trailing_zeros() }
}

fn floor_log2(x: u64) -> u32 {
    63 - x.leading_zeros()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Hybrid {
    pub split_exponent: u32,
    pub msb: u32,
    pub lsb: u32,
}

impl Hybrid {
    pub fn check(&self, log_alpha: u32) -> Result<(), String> {
        let h = self;
        // The field is add_log2_ceil(log_alpha) bits wide; decoders accept
        // any value that fits, even above log_alpha.
        let max = (1u32 << add_log2_ceil(log_alpha)) - 1;
        if h.split_exponent > max {
            return Err(format!("hybrid split_exponent {} does not fit its field (at most {max} with log_alpha {log_alpha})", h.split_exponent));
        }
        if h.msb + h.lsb > h.split_exponent {
            return Err(format!("hybrid msb {} + lsb {} exceeds split_exponent {}", h.msb, h.lsb, h.split_exponent));
        }
        if h.split_exponent == log_alpha && (h.msb != 0 || h.lsb != 0) {
            return Err("hybrid msb/lsb must be 0 when split_exponent equals log_alpha".into());
        }
        Ok(())
    }

    /// Value → (token, number of extra bits, extra bits).
    pub fn encode(&self, v: u64) -> (u32, u32, u64) {
        let split = 1u64 << self.split_exponent;
        if v < split {
            return (v as u32, 0, 0);
        }
        let n = floor_log2(v);
        let m = v - (1u64 << n);
        let ml = self.msb + self.lsb;
        let token = split
            + (((n - self.split_exponent) as u64) << ml)
            + ((m >> (n - self.msb)) << self.lsb)
            + (m & ((1u64 << self.lsb) - 1));
        let nbits = n - ml;
        (token as u32, nbits, (v >> self.lsb) & ((1u64 << nbits) - 1))
    }

    pub fn write(&self, b: &mut Bits, log_alpha: u32) {
        b.put(add_log2_ceil(log_alpha), self.split_exponent as u64);
        if self.split_exponent != log_alpha {
            b.put(add_log2_ceil(self.split_exponent), self.msb as u64);
            b.put(add_log2_ceil(self.split_exponent - self.msb), self.lsb as u64);
        }
    }
}

// ---------------------------------------------------------------- distributions

/// Counts → distribution summing to 4096 (the normalization rule):
///
/// 1. `f[i] = max(1, floor(c[i] * 4096 / total))` for every nonzero count;
/// 2. while the sum is below 4096, add 1 to entries by decreasing remainder
///    `c[i] * 4096 mod total` (ties: lower index first), cycling;
/// 3. while it is above 4096, subtract 1 from the largest entry greater
///    than 1 (ties: lower index first).
///
/// All-zero counts give `[4096]`.
pub fn normalize(counts: &[u64]) -> Vec<u16> {
    let total: u128 = counts.iter().map(|&c| c as u128).sum();
    if total == 0 {
        return vec![4096];
    }
    let mut f: Vec<i64> = counts
        .iter()
        .map(|&c| if c == 0 { 0 } else { ((c as u128 * 4096 / total) as i64).max(1) })
        .collect();
    let mut sum: i64 = f.iter().sum();
    if sum < 4096 {
        let mut order: Vec<usize> = (0..counts.len()).filter(|&i| counts[i] != 0).collect();
        order.sort_by_key(|&i| (std::cmp::Reverse(counts[i] as u128 * 4096 % total), i));
        let mut k = 0;
        while sum < 4096 {
            f[order[k % order.len()]] += 1;
            sum += 1;
            k += 1;
        }
    }
    while sum > 4096 {
        let mut best = usize::MAX;
        for i in 0..f.len() {
            if f[i] > 1 && (best == usize::MAX || f[i] > f[best]) {
                best = i;
            }
        }
        f[best] -= 1;
        sum -= 1;
    }
    f.into_iter().map(|x| x as u16).collect()
}

// ---------------------------------------------------------------- ANS

#[derive(Debug, Clone, Copy)]
struct Bucket {
    alias_symbol: u16,
    alias_cutoff: u16,
    alias_offset: u16,
}

/// The alias table of Annex C (shared by the assembler and the dumper).
#[derive(Debug, Clone)]
pub struct AliasTable {
    buckets: Vec<Bucket>,
    log_bucket_size: u32,
}

impl AliasTable {
    /// `dist` has `4096 >> log_bucket_size` entries summing to 4096.
    pub fn new(dist: &[u16], log_bucket_size: u32) -> AliasTable {
        let table_size = dist.len();
        let bucket_size = 1u16 << log_bucket_size;
        if let Some(single) = dist.iter().position(|&x| x == 4096) {
            let buckets = (0..table_size)
                .map(|i| Bucket { alias_symbol: single as u16, alias_cutoff: 0, alias_offset: bucket_size * i as u16 })
                .collect();
            return AliasTable { buckets, log_bucket_size };
        }
        struct W {
            sym: u16,
            off: u16,
            cutoff: u16,
        }
        let mut w: Vec<W> = dist.iter().map(|&x| W { sym: 0, off: 0, cutoff: x }).collect();
        let mut under = Vec::new();
        let mut over = Vec::new();
        for (i, b) in w.iter().enumerate() {
            match b.cutoff.cmp(&bucket_size) {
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
        let buckets = w
            .iter()
            .enumerate()
            .map(|(i, b)| {
                if b.cutoff == bucket_size {
                    Bucket { alias_symbol: i as u16, alias_cutoff: 0, alias_offset: 0 }
                } else {
                    Bucket { alias_symbol: b.sym, alias_cutoff: b.cutoff, alias_offset: b.off.wrapping_sub(b.cutoff) }
                }
            })
            .collect();
        AliasTable { buckets, log_bucket_size }
    }

    /// Maps the low 12 bits of the state to (symbol, offset within symbol).
    pub fn lookup(&self, idx: u32) -> (usize, u32) {
        let i = (idx >> self.log_bucket_size) as usize;
        let pos = idx & ((1 << self.log_bucket_size) - 1);
        let b = self.buckets[i];
        if pos >= b.alias_cutoff as u32 {
            (b.alias_symbol as usize, (b.alias_offset as u32).wrapping_add(pos) & 0xffff)
        } else {
            (i, pos)
        }
    }
}

/// The alias table and its inverse, for encoding.
pub struct AnsTable {
    pub dist: Vec<u16>,
    /// `inv[s][o]`: the 12-bit slot decoding to symbol `s` at offset `o`.
    inv: Vec<Vec<u16>>,
}

impl AnsTable {
    pub fn new(mut dist: Vec<u16>, log_alpha: u32) -> AnsTable {
        dist.resize(1usize << log_alpha, 0);
        let alias = AliasTable::new(&dist, 12 - log_alpha);
        let mut inv: Vec<Vec<u16>> = dist.iter().map(|&f| vec![0; f as usize]).collect();
        for idx in 0..4096u32 {
            let (s, o) = alias.lookup(idx);
            if let Some(slot) = inv[s].get_mut(o as usize) {
                *slot = idx as u16;
            }
        }
        AnsTable { dist, inv }
    }

    /// Encodes one symbol backwards: returns the refill word, if the
    /// decoder reads one after this symbol.
    pub fn push(&self, state: &mut u32, sym: usize) -> Result<Option<u16>, String> {
        let f = self.dist.get(sym).copied().unwrap_or(0) as u32;
        if f == 0 {
            return Err(format!("token {sym} has zero frequency"));
        }
        let mut refill = None;
        if *state as u64 >= (f as u64) << 20 {
            refill = Some((*state & 0xffff) as u16);
            *state >>= 16;
        }
        *state = ((*state / f) << 12) | self.inv[sym][(*state % f) as usize] as u32;
        Ok(refill)
    }
}

pub const ANS_FINAL_STATE: u32 = 0x130000;

/// U8 coding of Annex C (0, or 1 + u3 n + u(n)).
pub fn write_u8(b: &mut Bits, v: u32) {
    if v == 0 {
        b.bit(false);
    } else {
        let n = floor_log2(v as u64);
        b.bit(true);
        b.put(3, n as u64);
        b.put(n, (v - (1 << n)) as u64);
    }
}

fn write_logcount(b: &mut Bits, lc: u16) {
    let (v, tail): (u64, &[bool]) = match lc {
        10 => (0, &[]),
        7 => (2, &[]),
        6 => (4, &[]),
        8 => (5, &[]),
        9 => (6, &[]),
        1 => (3, &[true]),
        3 => (3, &[false]),
        2 => (7, &[true]),
        5 => (7, &[false]),
        4 => (1, &[true]),
        0 => (1, &[false, true]),
        11 => (1, &[false, false, true]),
        13 => (1, &[false, false, false, true]),
        12 => (1, &[false, false, false, false]),
        _ => unreachable!("logcount {lc}"),
    };
    b.put(3, v);
    for &t in tail {
        b.bit(t);
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HistMethod {
    Simple,
    Flat,
    General,
}

/// Serializes an ANS histogram. `method`/`shift` default to the fixed rule:
/// simple for one or two nonzero entries, otherwise general with shift 13.
pub fn write_ans_hist(
    b: &mut Bits,
    dist: &[u16],
    log_alpha: u32,
    method: Option<HistMethod>,
    shift: Option<u32>,
) -> Result<(), String> {
    let table_size = 1usize << log_alpha;
    let mut dist = dist.to_vec();
    while dist.len() > 1 && dist.last() == Some(&0) {
        dist.pop();
    }
    if dist.len() > table_size {
        return Err(format!("histogram has {} entries; log_alpha {log_alpha} allows {table_size}", dist.len()));
    }
    let nz: Vec<usize> = (0..dist.len()).filter(|&i| dist[i] != 0).collect();
    let method = method.unwrap_or(if nz.len() <= 2 { HistMethod::Simple } else { HistMethod::General });
    match method {
        HistMethod::Simple => {
            b.bit(true);
            match nz.len() {
                1 => {
                    b.bit(false);
                    write_u8(b, nz[0] as u32);
                }
                2 => {
                    b.bit(true);
                    write_u8(b, nz[0] as u32);
                    write_u8(b, nz[1] as u32);
                    b.put(12, dist[nz[0]] as u64);
                }
                _ => return Err("simple histograms have one or two nonzero entries".into()),
            }
        }
        HistMethod::Flat => {
            let n = dist.len();
            let ok = (0..n).all(|i| dist[i] as usize == 4096 / n + (i < 4096 % n) as usize);
            if !ok {
                return Err("histogram is not flat".into());
            }
            b.bit(false);
            b.bit(true);
            write_u8(b, n as u32 - 1);
        }
        HistMethod::General => {
            let shift = shift.unwrap_or(13);
            if shift > 13 {
                return Err("histogram shift must be at most 13".into());
            }
            b.bit(false);
            b.bit(false);
            let len = floor_log2(shift as u64 + 1).min(3);
            for _ in 0..len {
                b.bit(true);
            }
            if len < 3 {
                b.bit(false);
            }
            b.put(len, (shift + 1 - (1 << len)) as u64);
            let alphabet = dist.len().max(3);
            if alphabet > table_size {
                return Err("general histograms need at least 3 entries".into());
            }
            dist.resize(alphabet, 0);
            write_u8(b, alphabet as u32 - 3);
            let lc: Vec<u16> = dist.iter().map(|&f| if f == 0 { 0 } else { floor_log2(f as u64) as u16 + 1 }).collect();
            if lc.iter().all(|&x| x == 0) {
                return Err("empty histogram".into());
            }
            let max = *lc.iter().max().unwrap();
            let omit = lc.iter().position(|&x| x == max).unwrap();
            for &x in &lc {
                if x == 13 {
                    return Err("a frequency of 4096 needs a simple histogram".into());
                }
                write_logcount(b, x);
            }
            for (i, &f) in dist.iter().enumerate() {
                if i == omit || lc[i] <= 1 {
                    continue;
                }
                let zeros = lc[i] as i32 - 1;
                let bitcount = (shift as i32 - ((12 - zeros) >> 1)).clamp(0, zeros);
                let extra = (f as u32) - (1 << zeros);
                let drop = zeros - bitcount;
                if extra & ((1 << drop) - 1) != 0 {
                    return Err(format!("frequency {f} is not representable with shift {shift}"));
                }
                b.put(bitcount as u32, (extra >> drop) as u64);
            }
        }
    }
    Ok(())
}

// ---------------------------------------------------------------- prefix codes

/// Length-limited Huffman code lengths (the fixed rule; a single used
/// symbol gets length 1, which marks a zero-bit single-symbol code):
/// repeatedly merge the two lightest nodes, ties broken by creation order
/// (leaves first, in symbol order); if the longest code exceeds `limit`,
/// raise every nonzero weight to at least `t` (t = 2, 4, 8, ...) and retry.
pub fn huffman_lengths(counts: &[u64], limit: u32) -> Vec<u8> {
    let used: Vec<usize> = (0..counts.len()).filter(|&i| counts[i] != 0).collect();
    let mut lengths = vec![0u8; counts.len()];
    if used.len() <= 1 {
        // A lone symbol is marked with length 1: a single-symbol code.
        if let Some(&i) = used.first() {
            lengths[i] = 1;
        }
        return lengths;
    }
    let mut floor = 1u64;
    loop {
        // (weight, order, children)
        let mut nodes: Vec<(u64, Option<(usize, usize)>)> =
            used.iter().map(|&i| (counts[i].max(floor), None)).collect();
        let mut live: Vec<usize> = (0..nodes.len()).collect();
        while live.len() > 1 {
            live.sort_by_key(|&n| (nodes[n].0, n));
            let (a, b) = (live[0], live[1]);
            nodes.push((nodes[a].0 + nodes[b].0, Some((a, b))));
            live.drain(0..2);
            live.push(nodes.len() - 1);
        }
        let mut depth = vec![0u32; nodes.len()];
        for n in (0..nodes.len()).rev() {
            if let Some((a, b)) = nodes[n].1 {
                depth[a] = depth[n] + 1;
                depth[b] = depth[n] + 1;
            }
        }
        if depth[..used.len()].iter().all(|&d| d <= limit) {
            for (k, &i) in used.iter().enumerate() {
                lengths[i] = depth[k] as u8;
            }
            return lengths;
        }
        floor *= 2;
    }
}

/// Canonical codes (as the decoder assigns them) for the given lengths.
pub fn canonical_codes(lengths: &[u8]) -> Vec<u32> {
    let mut count = [0u32; 16];
    for &l in lengths {
        count[l as usize] += 1;
    }
    count[0] = 0;
    let mut next = [0u32; 16];
    let mut code = 0u32;
    for l in 1..16 {
        code = (code + count[l - 1]) << 1;
        if l == 1 {
            code = 0;
        }
        next[l] = code;
    }
    lengths
        .iter()
        .map(|&l| {
            if l == 0 {
                0
            } else {
                let c = next[l as usize];
                next[l as usize] += 1;
                c
            }
        })
        .collect()
}

pub fn kraft_complete(lengths: &[u8]) -> bool {
    let s: u64 = lengths.iter().filter(|&&l| l > 0).map(|&l| 1u64 << (15 - l as u32)).sum();
    s == 1 << 15
}

/// Serializes a prefix code for an alphabet larger than 1. `lengths` has
/// one nonzero entry for a single-symbol code, otherwise it is complete.
pub fn write_prefix_code(b: &mut Bits, lengths: &[u8], alphabet: usize) -> Result<(), String> {
    debug_assert!(alphabet > 1);
    if lengths.len() > alphabet {
        return Err("more code lengths than the alphabet size".into());
    }
    let used: Vec<usize> = (0..lengths.len()).filter(|&i| lengths[i] != 0).collect();
    if lengths.iter().any(|&l| l > 15) {
        return Err("code lengths must be at most 15".into());
    }
    let abits = alphabet.next_power_of_two().trailing_zeros();
    if used.is_empty() {
        return Err("empty prefix code".into());
    }
    if used.len() == 1 {
        b.put(2, 1);
        b.put(2, 0);
        b.put(abits, used[0] as u64);
        return Ok(());
    }
    if !kraft_complete(lengths) {
        return Err("prefix code lengths are not complete".into());
    }
    // Simple codes, when the shape matches.
    let mut by_len: Vec<usize> = used.clone();
    by_len.sort_by_key(|&i| (lengths[i], i));
    let shape: Vec<u8> = by_len.iter().map(|&i| lengths[i]).collect();
    let simple = match shape.as_slice() {
        [1, 1] | [1, 2, 2] => Some(None),
        [2, 2, 2, 2] => Some(Some(false)),
        [1, 2, 3, 3] => Some(Some(true)),
        _ => None,
    };
    if let Some(tree_select) = simple {
        b.put(2, 1);
        b.put(2, by_len.len() as u64 - 1);
        for &s in &by_len {
            b.put(abits, s as u64);
        }
        if let Some(t) = tree_select {
            b.bit(t);
        }
        return Ok(());
    }
    // Complex: literal code lengths, no repeat codes.
    let last = *used.last().unwrap();
    let seq = &lengths[..=last];
    let mut cl_counts = [0u64; 18];
    for &l in seq {
        cl_counts[l as usize] += 1;
    }
    let cl_used: Vec<usize> = (0..18).filter(|&i| cl_counts[i] != 0).collect();
    let mut cl_lens = huffman_lengths(&cl_counts, 5);
    if cl_used.len() == 1 {
        cl_lens[cl_used[0]] = 1;
    }
    const ORDER: [usize; 18] = [1, 2, 3, 4, 0, 5, 17, 6, 16, 7, 8, 9, 10, 11, 12, 13, 14, 15];
    b.put(2, 0); // hskip
    let mut acc = 0u32;
    for &idx in &ORDER {
        let l = cl_lens[idx];
        match l {
            0 => b.put(2, 0),
            4 => b.put(2, 1),
            3 => b.put(2, 2),
            2 => {
                b.put(2, 3);
                b.bit(false);
            }
            1 => {
                b.put(2, 3);
                b.bit(true);
                b.bit(false);
            }
            5 => {
                b.put(2, 3);
                b.bit(true);
                b.bit(true);
            }
            _ => unreachable!(),
        }
        if l != 0 && cl_used.len() > 1 {
            acc += 32 >> l;
            if acc == 32 {
                break;
            }
        }
    }
    let cl_codes = canonical_codes(&cl_lens);
    if cl_used.len() > 1 {
        for &l in seq {
            b.put_msb(cl_lens[l as usize] as u32, cl_codes[l as usize] as u64);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_rule() {
        assert_eq!(normalize(&[0, 0]), vec![4096]);
        assert_eq!(normalize(&[3, 0, 1]), vec![3072, 0, 1024]);
        assert_eq!(normalize(&[1, 1, 1]), vec![1366, 1365, 1365]);
        let n = normalize(&[1000000, 1, 1]);
        assert_eq!(n.iter().map(|&x| x as u32).sum::<u32>(), 4096);
        assert_eq!(n[1], 1);
    }

    #[test]
    fn hybrid_roundtrip() {
        let h = Hybrid { split_exponent: 4, msb: 2, lsb: 1 };
        for v in [0u64, 15, 16, 17, 100, 12345, u32::MAX as u64] {
            let (t, n, bits) = h.encode(v);
            // Decode as in Annex C.
            let split = 16;
            let dec = if t < split {
                t as u64
            } else {
                let ml = 3;
                let nb = 4 - ml + ((t - split) >> ml);
                assert_eq!(nb, n);
                let low = (t & 1) as u64;
                let tt = ((t >> 1) & 3) | 4;
                (((tt as u64) << nb | bits) << 1) | low
            };
            assert_eq!(dec, v);
        }
    }

    #[test]
    fn huffman_limit() {
        let counts: Vec<u64> = (0..20).map(|i| 1u64 << i).collect();
        let l = huffman_lengths(&counts, 8);
        assert!(l.iter().all(|&x| x <= 8 && x > 0));
        assert!(kraft_complete(&l));
    }
}
