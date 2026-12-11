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
/// Serialization rule of general ANS histograms (see `write_ans_hist`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum HistRule {
    /// No RLE; the omitted position carries its own logcount.
    #[default]
    Default,
    /// libjxl 0.7–0.11 (`EncodeCounts`): RLE runs of 5+, the omitted
    /// position gets the smallest logcount that keeps it the first maximum.
    Libjxl07,
    /// libjxl 0.12+ (`ANSEncodingHistogram::Encode`): RLE runs of 5+ with
    /// different run boundaries, the omitted logcount at least 10.
    Libjxl012,
}

/// Pinned serialization choices of one ANS histogram.
#[derive(Debug, Clone, Copy, Default)]
pub struct HistOpts {
    pub method: Option<HistMethod>,
    pub shift: Option<u32>,
    pub omit: Option<usize>,
    pub rule: HistRule,
}

pub fn write_ans_hist(b: &mut Bits, dist: &[u16], log_alpha: u32, opts: &HistOpts) -> Result<(), String> {
    let HistOpts { method, shift, omit, rule } = *opts;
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
            if lc.contains(&13) {
                return Err("a frequency of 4096 needs a simple histogram".into());
            }
            let max = *lc.iter().max().unwrap();
            let first_max = lc.iter().position(|&x| x == max).unwrap();
            let omit = omit.unwrap_or(first_max);
            if omit >= alphabet || dist[omit] == 0 {
                return Err(format!("omitted position {omit} has no frequency"));
            }
            // Written logcounts, and the run length starting at each position.
            let mut written = lc.clone();
            let mut same = vec![1usize; alphabet];
            match rule {
                HistRule::Default => {
                    if omit != first_max {
                        return Err(format!(
                            "omitted position must be the first maximal logcount ({first_max}) under the default rule"
                        ));
                    }
                }
                HistRule::Libjxl07 | HistRule::Libjxl012 => {
                    let floor = if rule == HistRule::Libjxl012 { 10 } else { 0 };
                    let w = (0..alphabet)
                        .filter(|&i| i != omit && dist[i] != 0)
                        .map(|i| lc[i] + (i < omit) as u16)
                        .fold(floor, u16::max);
                    if w > 12 {
                        return Err(format!("omitted position {omit} cannot have the largest logcount"));
                    }
                    written[omit] = w;
                    // Runs of equal counts, never across the omitted position.
                    same.fill(0);
                    let mut last = 0;
                    if rule == HistRule::Libjxl012 {
                        for i in 1..=alphabet {
                            if i == alphabet || i == omit || i == omit + 1 || dist[i] != dist[last] {
                                same[last] = i - last;
                                last = i;
                            }
                        }
                    } else {
                        // The breaking position starts no run, and the last
                        // position is never inside one.
                        for i in 1..alphabet {
                            if dist[i] != dist[last] || i + 1 == alphabet || i - last >= 255 || i == omit || i == omit + 1 {
                                same[last] = i - last;
                                last = i + 1;
                            }
                        }
                    }
                }
            }
            const MIN_REPS: usize = 5;
            let run = |i: usize| if same[i] >= MIN_REPS { same[i] } else { 1 };
            let mut i = 0;
            while i < alphabet {
                write_logcount(b, written[i]);
                if run(i) >= MIN_REPS {
                    write_logcount(b, 13);
                    write_u8(b, (run(i) - MIN_REPS) as u32);
                }
                i += run(i);
            }
            let mut next = 0;
            for (i, &f) in dist.iter().enumerate() {
                // Inside a run only its first position carries bits.
                if i < next {
                    continue;
                }
                next = i + run(i);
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
/// How a prefix code's lengths are serialized (see `write_prefix_code`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PrefixMethod {
    /// The default rule: no repeat codes, hskip 0.
    #[default]
    Default,
    /// The brotli encoder's rule (`BrotliWriteHuffmanTree`), as libjxl uses it.
    Brotli,
}

/// Static code for the lengths of the code-length code: (bits, value).
const CL_LEN_CODE: [(u32, u64); 6] = [(2, 0), (4, 7), (3, 3), (2, 2), (2, 1), (4, 15)];
const CL_ORDER: [usize; 18] = [1, 2, 3, 4, 0, 5, 17, 6, 16, 7, 8, 9, 10, 11, 12, 13, 14, 15];

/// The brotli encoder's length-limited Huffman construction
/// (`CreateHuffmanTree`): leaves sorted by (count, descending index), merged
/// from two queues with ties going to the leaf queue; if a depth exceeds
/// `limit`, counts are raised to at least `2^k - 1` and the tree is rebuilt.
fn brotli_huffman(counts: &[u32], limit: u8) -> Vec<u8> {
    let mut depth = vec![0u8; counts.len()];
    let mut count_limit: u32 = 1;
    loop {
        // (count, left child, right child or symbol)
        let mut tree: Vec<(u32, i32, i32)> = (0..counts.len())
            .rev()
            .filter(|&i| counts[i] != 0)
            .map(|i| (counts[i].max(count_limit - 1), -1, i as i32))
            .collect();
        let n = tree.len();
        if n == 1 {
            depth[tree[0].2 as usize] = 1;
            return depth;
        }
        tree.sort_by(|a, b| a.0.cmp(&b.0).then(b.2.cmp(&a.2)));
        let sentinel = (u32::MAX, -1, -1);
        tree.push(sentinel);
        tree.push(sentinel);
        let (mut i, mut j) = (0, n + 1);
        for _ in 1..n {
            let mut pick = || {
                if tree[i].0 <= tree[j].0 {
                    i += 1;
                    i - 1
                } else {
                    j += 1;
                    j - 1
                }
            };
            let left = pick();
            let right = pick();
            let end = tree.len() - 1;
            tree[end] = (tree[left].0 + tree[right].0, left as i32, right as i32);
            tree.push(sentinel);
        }
        let mut stack = vec![(2 * n - 1, 0u8)];
        while let Some((k, d)) = stack.pop() {
            let (_, l, r) = tree[k];
            if l >= 0 {
                stack.push((l as usize, d + 1));
                stack.push((r as usize, d + 1));
            } else {
                depth[r as usize] = d;
            }
        }
        if depth.iter().all(|&d| d <= limit) {
            return depth;
        }
        count_limit *= 2;
    }
}

/// The brotli encoder's code-length sequence (`WriteHuffmanTree`): symbols
/// 0..=17 with their extra bits. `depth` covers the whole alphabet.
fn brotli_cl_sequence(depth: &[u8]) -> Vec<(u8, u8)> {
    let len = depth.iter().rposition(|&d| d != 0).map_or(0, |p| p + 1);
    let runs = |i: usize| 1 + depth[i + 1..len].iter().take_while(|&&d| d == depth[i]).count();
    // Repeat codes only for alphabets over 50, and only where runs pay off.
    let (mut rle_nz, mut rle_z) = (false, false);
    if depth.len() > 50 {
        let (mut tz, mut tnz, mut cz, mut cnz) = (0, 0, 1, 1);
        let mut i = 0;
        while i < len {
            let r = runs(i);
            if r >= 3 && depth[i] == 0 {
                tz += r;
                cz += 1;
            }
            if r >= 4 && depth[i] != 0 {
                tnz += r;
                cnz += 1;
            }
            i += r;
        }
        rle_nz = tnz > cnz * 2;
        rle_z = tz > cz * 2;
    }
    // A run of `reps` written with `code` (16: 2 extra bits, 17: 3), after
    // `reps -= 3`: most significant digit first.
    fn repeats(out: &mut Vec<(u8, u8)>, code: u8, mut reps: usize) {
        let (shift, mask) = if code == 16 { (2, 3) } else { (3, 7) };
        reps -= 3;
        let start = out.len();
        loop {
            out.push((code, (reps & mask) as u8));
            reps >>= shift;
            if reps == 0 {
                break;
            }
            reps -= 1;
        }
        out[start..].reverse();
    }
    let mut out = Vec::new();
    let mut prev = 8u8;
    let mut i = 0;
    while i < len {
        let v = depth[i];
        let mut reps = if (v != 0 && rle_nz) || (v == 0 && rle_z) { runs(i) } else { 1 };
        i += reps;
        if v == 0 {
            if reps == 11 {
                out.push((0, 0));
                reps -= 1;
            }
            if reps < 3 {
                out.extend(std::iter::repeat_n((0, 0), reps));
            } else {
                repeats(&mut out, 17, reps);
            }
        } else {
            if prev != v {
                out.push((v, 0));
                reps -= 1;
            }
            if reps == 7 {
                out.push((v, 0));
                reps -= 1;
            }
            if reps < 3 {
                out.extend(std::iter::repeat_n((v, 0), reps));
            } else {
                repeats(&mut out, 16, reps);
            }
            prev = v;
        }
    }
    out
}

/// The complex form under the brotli rule (`StoreHuffmanTree`).
fn write_brotli_complex(b: &mut Bits, depth: &[u8]) {
    let seq = brotli_cl_sequence(depth);
    let mut hist = [0u32; 18];
    for &(c, _) in &seq {
        hist[c as usize] += 1;
    }
    let used = hist.iter().filter(|&&h| h != 0).count();
    let mut cl = brotli_huffman(&hist, 5);
    let mut stored = 18;
    if used > 1 {
        while stored > 0 && cl[CL_ORDER[stored - 1]] == 0 {
            stored -= 1;
        }
    }
    let mut skip = 0;
    if cl[CL_ORDER[0]] == 0 && cl[CL_ORDER[1]] == 0 {
        skip = if cl[CL_ORDER[2]] == 0 { 3 } else { 2 };
    }
    b.put(2, skip as u64);
    for &idx in &CL_ORDER[skip..stored] {
        let (n, v) = CL_LEN_CODE[cl[idx] as usize];
        b.put(n, v);
    }
    if used == 1 {
        // A lone code-length symbol takes no bits.
        cl = [0; 18].to_vec();
    }
    let codes = canonical_codes(&cl);
    for &(c, extra) in &seq {
        if cl[c as usize] != 0 {
            b.put_msb(cl[c as usize] as u32, codes[c as usize] as u64);
        }
        match c {
            16 => b.put(2, extra as u64),
            17 => b.put(3, extra as u64),
            _ => {}
        }
    }
}

pub fn write_prefix_code(b: &mut Bits, lengths: &[u8], alphabet: usize, method: PrefixMethod) -> Result<(), String> {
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
    if method == PrefixMethod::Brotli && simple.is_some() {
        // Symbols in index order, then exchange-sorted by length.
        let mut s4 = used.clone();
        for i in 0..s4.len() {
            for j in i + 1..s4.len() {
                if lengths[s4[j]] < lengths[s4[i]] {
                    s4.swap(i, j);
                }
            }
        }
        by_len = s4;
    }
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
    if method == PrefixMethod::Brotli {
        let mut depth = lengths.to_vec();
        depth.resize(alphabet, 0);
        write_brotli_complex(b, &depth);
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
