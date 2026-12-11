//! L2: entropy coding module. `%code` and `%symbols` are lowered to plain
//! emitters before layout; nothing here depends on positions.

pub mod ast;
pub mod enc;

use std::collections::HashMap;

use crate::ast::{Emit, Ir, LabelId, Program};
use crate::error::{Error, Loc};
use ast::{CodeDecl, Key, KeyValue, SymElem, SymVal, SymbolsDecl};
use enc::{AnsTable, Bits, HistMethod, HistOpts, HistRule, Hybrid, PrefixMethod};

type R<T> = Result<T, Error>;

#[derive(Debug, Clone)]
struct Lz77 {
    min_symbol: u32,
    min_length: u32,
    len_cfg: Hybrid,
}

/// A fully specified `%code` (after applying defaults).
struct Code {
    lz77: Option<Lz77>,
    map: Vec<u32>,
    map_simple: bool,
    map_mtf: bool,
    map_keys: Vec<Key>,
    prefix: bool,
    log_alpha: u32,
    hybrid: Vec<Hybrid>,
    /// ANS distributions or prefix code lengths, per cluster.
    dists: Vec<Vec<u16>>,
    hist_opts: Vec<HistOpts>,
    lengths: Vec<Vec<u8>>,
    lengths_method: Vec<PrefixMethod>,
    alphabet: Vec<usize>,
    tables: Vec<AnsTable>,
    codes: Vec<Vec<u32>>,
}

/// One token to code: cluster, token, extra bits.
#[derive(Debug, Clone, Copy)]
struct Token {
    cluster: usize,
    token: u32,
    nbits: u32,
    bits: u64,
}

/// Parsed keys of a `%code`, before symbols are known.
#[derive(Default)]
struct Spec {
    ctxs: Option<u32>,
    lz77: Option<Lz77>,
    map: Option<Vec<u32>>,
    map_method: Option<bool>,
    map_mtf: bool,
    /// `map.<key>`: keys of the nested code of an entropy-coded map.
    map_keys: Vec<Key>,
    prefix: bool,
    log_alpha: Option<u32>,
    hybrid: Option<Hybrid>,
    hybrid_k: HashMap<u32, Hybrid>,
    hist: HashMap<u32, Vec<u16>>,
    hist_method: HashMap<u32, HistMethod>,
    hist_shift: HashMap<u32, u32>,
    hist_omit: HashMap<u32, usize>,
    /// `hist.rule` (all clusters) and `hist[k].rule`.
    hist_rule: Option<HistRule>,
    hist_rule_k: HashMap<u32, HistRule>,
    lengths: HashMap<u32, Vec<u8>>,
    /// `lengths.method` (all clusters) and `lengths[k].method`.
    lengths_method: Option<PrefixMethod>,
    lengths_method_k: HashMap<u32, PrefixMethod>,
    alphabet: HashMap<u32, usize>,
}

fn kerr(k: &Key, m: impl Into<String>) -> Error {
    Error::new(k.loc.clone(), m)
}

fn int(k: &Key, lo: i128, hi: i128) -> R<i128> {
    match &k.value {
        KeyValue::Int(v) if (lo..=hi).contains(v) => Ok(*v),
        KeyValue::Int(v) => Err(kerr(k, format!("`{}` = {v} is out of range {lo}..={hi}", k.name))),
        _ => Err(kerr(k, format!("`{}` takes an integer", k.name))),
    }
}

fn hybrid_of(k: &Key, v: &[i128]) -> R<Hybrid> {
    if v.len() != 3 || v.iter().any(|&x| !(0..=32).contains(&x)) {
        return Err(kerr(k, "hybrid configs are (split_exponent, msb_in_token, lsb_in_token)"));
    }
    Ok(Hybrid { split_exponent: v[0] as u32, msb: v[1] as u32, lsb: v[2] as u32 })
}

fn parse_spec(keys: &[Key]) -> R<Spec> {
    let mut s = Spec::default();
    for k in keys {
        let no_index = |k: &Key| -> R<()> {
            if k.index.is_some() {
                return Err(kerr(k, format!("`{}` takes no index", k.name)));
            }
            Ok(())
        };
        let idx = |k: &Key| -> R<u32> { k.index.ok_or_else(|| kerr(k, format!("`{}` needs an index", k.name))) };
        match k.name.as_str() {
            "ctxs" => {
                no_index(k)?;
                s.ctxs = Some(int(k, 1, 1 << 20)? as u32);
            }
            "prefix" | "ans" => {
                no_index(k)?;
                if k.value != KeyValue::Ident(String::new()) {
                    return Err(kerr(k, format!("`{}` is a flag", k.name)));
                }
                s.prefix = k.name == "prefix";
            }
            "log_alpha" => {
                no_index(k)?;
                s.log_alpha = Some(int(k, 5, 8)? as u32);
            }
            "lz77" => {
                no_index(k)?;
                s.lz77 = match &k.value {
                    KeyValue::Ident(i) if i == "off" => None,
                    KeyValue::Tuple(v) if v.len() == 5 => {
                        let len_cfg = hybrid_of(k, &v[2..])?;
                        len_cfg.check(8).map_err(|m| kerr(k, m))?;
                        if !(0..=u32::MAX as i128).contains(&v[0]) || !(0..=u32::MAX as i128).contains(&v[1]) {
                            return Err(kerr(k, "lz77 parameters out of range"));
                        }
                        Some(Lz77 { min_symbol: v[0] as u32, min_length: v[1] as u32, len_cfg })
                    }
                    _ => {
                        return Err(kerr(
                            k,
                            "lz77 is `off` or (min_symbol, min_length, split_exponent, msb_in_token, lsb_in_token)",
                        ));
                    }
                };
            }
            "hybrid" => {
                let KeyValue::Tuple(v) = &k.value else {
                    return Err(kerr(k, "hybrid configs are (split_exponent, msb_in_token, lsb_in_token)"));
                };
                let h = hybrid_of(k, v)?;
                match k.index {
                    Some(i) => {
                        s.hybrid_k.insert(i, h);
                    }
                    None => s.hybrid = Some(h),
                }
            }
            "map" => {
                no_index(k)?;
                let KeyValue::List(v) = &k.value else { return Err(kerr(k, "map is a list `[c0 c1 ...]`")) };
                if v.iter().any(|&x| !(0..=255).contains(&x)) {
                    return Err(kerr(k, "cluster indices are 0..=255"));
                }
                s.map = Some(v.iter().map(|&x| x as u32).collect());
            }
            "map.method" => {
                no_index(k)?;
                s.map_method = Some(match &k.value {
                    KeyValue::Ident(i) if i == "simple" => true,
                    KeyValue::Ident(i) if i == "entropy" => false,
                    _ => return Err(kerr(k, "map.method is `simple` or `entropy`")),
                });
            }
            "map.mtf" => {
                no_index(k)?;
                s.map_mtf = int(k, 0, 1)? == 1;
            }
            "hist" => {
                let i = idx(k)?;
                let KeyValue::List(v) = &k.value else { return Err(kerr(k, "hist is a list `[f0 f1 ...]`")) };
                if v.iter().any(|&x| !(0..=4096).contains(&x)) {
                    return Err(kerr(k, "frequencies are 0..=4096"));
                }
                s.hist.insert(i, v.iter().map(|&x| x as u16).collect());
            }
            "hist.method" => {
                let i = idx(k)?;
                let m = match &k.value {
                    KeyValue::Ident(x) if x == "simple" => HistMethod::Simple,
                    KeyValue::Ident(x) if x == "flat" => HistMethod::Flat,
                    KeyValue::Ident(x) if x == "general" => HistMethod::General,
                    _ => return Err(kerr(k, "hist.method is `simple`, `flat` or `general`")),
                };
                s.hist_method.insert(i, m);
            }
            "hist.shift" => {
                let i = idx(k)?;
                s.hist_shift.insert(i, int(k, 0, 13)? as u32);
            }
            "hist.omit" => {
                let i = idx(k)?;
                s.hist_omit.insert(i, int(k, 0, 255)? as usize);
            }
            "hist.rule" => {
                let r = match &k.value {
                    KeyValue::Ident(x) if x == "default" => HistRule::Default,
                    KeyValue::Ident(x) if x == "libjxl_0_7" => HistRule::Libjxl07,
                    KeyValue::Ident(x) if x == "libjxl_0_12" => HistRule::Libjxl012,
                    _ => return Err(kerr(k, "hist.rule is `default`, `libjxl_0_7` or `libjxl_0_12`")),
                };
                match k.index {
                    Some(i) => {
                        s.hist_rule_k.insert(i, r);
                    }
                    None => s.hist_rule = Some(r),
                }
            }
            "lengths" => {
                let i = idx(k)?;
                let KeyValue::List(v) = &k.value else { return Err(kerr(k, "lengths is a list `[l0 l1 ...]`")) };
                if v.iter().any(|&x| !(0..=15).contains(&x)) {
                    return Err(kerr(k, "code lengths are 0..=15"));
                }
                s.lengths.insert(i, v.iter().map(|&x| x as u8).collect());
            }
            "lengths.method" => {
                let m = match &k.value {
                    KeyValue::Ident(x) if x == "default" => PrefixMethod::Default,
                    KeyValue::Ident(x) if x == "brotli" => PrefixMethod::Brotli,
                    _ => return Err(kerr(k, "lengths.method is `default` or `brotli`")),
                };
                match k.index {
                    Some(i) => {
                        s.lengths_method_k.insert(i, m);
                    }
                    None => s.lengths_method = Some(m),
                }
            }
            "alphabet" => {
                let i = idx(k)?;
                s.alphabet.insert(i, int(k, 1, 1 << 15)? as usize);
            }
            n if n.starts_with("map.") => {
                let name = n["map.".len()..].to_string();
                if name == "ctxs" {
                    return Err(kerr(k, "the nested code of a context map has one context"));
                }
                s.map_keys.push(Key { name, ..k.clone() });
            }
            _ => return Err(kerr(k, format!("unknown %code key `{}`", k.name))),
        }
    }
    if !s.map_keys.is_empty() {
        // Checked here so that errors point at the key.
        parse_spec(&s.map_keys)?;
    }
    Ok(s)
}

impl Spec {
    /// Turns symbol values into tokens.
    fn tokenize(&self, map: &[u32], hybrid: &[Hybrid], ctxs: u32, sym: (u32, &SymVal), loc: &Loc) -> R<Vec<Token>> {
        let (ctx, val) = sym;
        if ctx >= ctxs {
            return Err(Error::new(loc.clone(), format!("context {ctx} out of range (ctxs={ctxs})")));
        }
        let cluster = map[ctx as usize] as usize;
        match val {
            SymVal::Int(v) => {
                if *v > u32::MAX as u64 {
                    return Err(Error::new(loc.clone(), "symbol values are 32-bit"));
                }
                let (token, nbits, bits) = hybrid[cluster].encode(*v);
                if let Some(lz) = &self.lz77
                    && token >= lz.min_symbol
                {
                    return Err(Error::new(
                        loc.clone(),
                        format!("value {v} gives token {token}, which LZ77 reserves (min_symbol={})", lz.min_symbol),
                    ));
                }
                Ok(vec![Token { cluster, token, nbits, bits }])
            }
            SymVal::Lz(len, dist) => {
                let Some(lz) = &self.lz77 else {
                    return Err(Error::new(loc.clone(), "lz() needs lz77 in the %code"));
                };
                let Some(l) = len.checked_sub(lz.min_length as u64) else {
                    return Err(Error::new(loc.clone(), format!("LZ77 length below min_length {}", lz.min_length)));
                };
                let (t, nbits, bits) = lz.len_cfg.encode(l);
                let Some(token) = lz.min_symbol.checked_add(t) else {
                    return Err(Error::new(loc.clone(), "LZ77 length token overflows"));
                };
                let dc = map[ctxs as usize] as usize;
                let (dt, dn, db) = hybrid[dc].encode(*dist);
                Ok(vec![Token { cluster, token, nbits, bits }, Token { cluster: dc, token: dt, nbits: dn, bits: db }])
            }
        }
    }
}

fn cluster_count(map: &[u32]) -> usize {
    map.iter().copied().max().unwrap_or(0) as usize + 1
}

/// Builds the complete code from its spec and the tokens of every block.
fn build(spec: &Spec, loc: &Loc, blocks: &[&SymbolsDecl], frozen: bool) -> R<(Code, Vec<Vec<Vec<Token>>>)> {
    let err = |m: String| Error::new(loc.clone(), m);
    let ctxs = spec.ctxs.ok_or_else(|| err("%code needs `ctxs=N`".into()))?;
    let num_dist = ctxs + spec.lz77.is_some() as u32;
    let map = spec.map.clone().unwrap_or_else(|| (0..num_dist).collect());
    if map.len() != num_dist as usize {
        return Err(err(format!("map has {} entries; the code has {num_dist} distributions", map.len())));
    }
    if num_dist == 1 && map[0] != 0 {
        return Err(err("a single distribution is always cluster 0".into()));
    }
    let nclusters = cluster_count(&map);
    for c in 0..nclusters as u32 {
        if !map.contains(&c) {
            return Err(err(format!("context map has no context for cluster {c}")));
        }
    }
    let mut hybrid = Vec::new();
    for k in 0..nclusters as u32 {
        let h = spec.hybrid_k.get(&k).copied().or(spec.hybrid).ok_or_else(|| {
            err(format!("%code needs `hybrid=(split_exponent, msb, lsb)` (or `hybrid[{k}]=...`)"))
        })?;
        hybrid.push(h);
    }
    // Tokens of every block, and counts per cluster.
    let mut all = Vec::new();
    let mut counts: Vec<Vec<u64>> = vec![Vec::new(); nclusters];
    for b in blocks {
        let mut toks = Vec::new();
        for e in &b.elems {
            if let SymElem::Sym { ctx, val, loc } = e {
                let t = spec.tokenize(&map, &hybrid, ctxs, (*ctx, val), loc)?;
                for x in &t {
                    let c = &mut counts[x.cluster];
                    if c.len() <= x.token as usize {
                        c.resize(x.token as usize + 1, 0);
                    }
                    c[x.token as usize] += 1;
                }
                toks.push(t);
            }
        }
        all.push(toks);
    }
    let max_token = counts.iter().map(|c| c.len()).max().unwrap_or(0);
    let mut code = Code {
        lz77: spec.lz77.clone(),
        map_simple: spec.map_method.unwrap_or(nclusters <= 8),
        map_mtf: spec.map_mtf,
        map_keys: spec.map_keys.clone(),
        map,
        prefix: spec.prefix,
        log_alpha: 15,
        hybrid,
        dists: Vec::new(),
        hist_opts: Vec::new(),
        lengths: Vec::new(),
        lengths_method: Vec::new(),
        alphabet: Vec::new(),
        tables: Vec::new(),
        codes: Vec::new(),
    };
    if code.map_simple && nclusters > 8 {
        return Err(err("map.method=simple allows at most 8 clusters".into()));
    }
    if !code.prefix {
        let need = (5..=8).find(|&l| max_token <= 1 << l);
        code.log_alpha = match (spec.log_alpha, need) {
            (Some(l), _) => l,
            (None, Some(l)) => l,
            (None, None) => return Err(err(format!("token {} needs log_alpha > 8; use `prefix`", max_token - 1))),
        };
        if max_token > 1 << code.log_alpha {
            return Err(err(format!("token {} does not fit log_alpha={}", max_token - 1, code.log_alpha)));
        }
    }
    for (k, h) in code.hybrid.iter().enumerate() {
        h.check(code.log_alpha).map_err(|m| err(format!("cluster {k}: {m}")))?;
    }
    for k in 0..nclusters {
        let ki = k as u32;
        if code.prefix {
            let pinned = spec.lengths.get(&ki).map_or(0, |l| l.len());
            let alphabet = spec.alphabet.get(&ki).copied().unwrap_or(counts[k].len().max(pinned).max(1));
            if counts[k].len() > alphabet {
                return Err(err(format!("cluster {k}: token {} exceeds alphabet {alphabet}", counts[k].len() - 1)));
            }
            let lengths = match spec.lengths.get(&ki) {
                Some(l) => l.clone(),
                None if frozen => return Err(err(format!("frozen %code needs lengths[{k}]"))),
                None => enc::huffman_lengths(&counts[k], 15),
            };
            let nz = lengths.iter().filter(|&&l| l != 0).count();
            if lengths.len() > alphabet {
                return Err(err(format!("cluster {k}: more code lengths than alphabet {alphabet}")));
            }
            if nz > 1 && !enc::kraft_complete(&lengths) {
                return Err(err(format!("cluster {k}: code lengths are not complete")));
            }
            for (t, &c) in counts[k].iter().enumerate() {
                let ok = if nz <= 1 { lengths.get(t).is_some_and(|&l| l != 0) || (nz == 0 && t == 0) } else {
                    lengths.get(t).is_some_and(|&l| l != 0)
                };
                if c != 0 && !ok {
                    return Err(err(format!("cluster {k}: token {t} has no code")));
                }
            }
            code.codes.push(enc::canonical_codes(&lengths));
            code.lengths.push(lengths);
            code.lengths_method.push(
                spec.lengths_method_k.get(&ki).copied().or(spec.lengths_method).unwrap_or_default(),
            );
            code.alphabet.push(alphabet);
        } else {
            let dist = match spec.hist.get(&ki) {
                Some(h) => {
                    let sum: u32 = h.iter().map(|&x| x as u32).sum();
                    if sum == 4096 {
                        h.clone()
                    } else if frozen {
                        return Err(err(format!("frozen %code: hist[{k}] sums to {sum}, not 4096")));
                    } else {
                        enc::normalize(&h.iter().map(|&x| x as u64).collect::<Vec<_>>())
                    }
                }
                None if frozen => return Err(err(format!("frozen %code needs hist[{k}]"))),
                None => enc::normalize(&counts[k]),
            };
            if dist.len() > 1 << code.log_alpha {
                return Err(err(format!("hist[{k}] is longer than 2^log_alpha")));
            }
            code.tables.push(AnsTable::new(dist.clone(), code.log_alpha));
            code.dists.push(dist);
            code.hist_opts.push(HistOpts {
                method: spec.hist_method.get(&ki).copied(),
                shift: spec.hist_shift.get(&ki).copied(),
                omit: spec.hist_omit.get(&ki).copied(),
                rule: spec.hist_rule_k.get(&ki).copied().or(spec.hist_rule).unwrap_or_default(),
            });
        }
    }
    Ok((code, all))
}

impl Code {
    fn write_header(&self, b: &mut Bits, loc: &Loc) -> R<()> {
        let err = |m: String| Error::new(loc.clone(), m);
        b.bit(self.lz77.is_some());
        if let Some(lz) = &self.lz77 {
            write_u32(b, lz.min_symbol, &[(0, 224), (0, 512), (0, 4096), (15, 8)]).map_err(&err)?;
            write_u32(b, lz.min_length, &[(0, 3), (0, 4), (2, 5), (8, 9)]).map_err(&err)?;
            lz.len_cfg.write(b, 8);
        }
        self.write_map(b, loc)?;
        b.bit(self.prefix);
        if !self.prefix {
            b.put(2, (self.log_alpha - 5) as u64);
        }
        for h in &self.hybrid {
            h.write(b, self.log_alpha);
        }
        if self.prefix {
            for &a in &self.alphabet {
                if a == 1 {
                    b.bit(false);
                } else {
                    let n = 63 - ((a - 1) as u64).leading_zeros();
                    b.bit(true);
                    b.put(4, n as u64);
                    b.put(n, (a - 1 - (1 << n)) as u64);
                }
            }
            for (k, l) in self.lengths.iter().enumerate() {
                if self.alphabet[k] > 1 {
                    enc::write_prefix_code(b, l, self.alphabet[k], self.lengths_method[k]).map_err(|m| err(format!("cluster {k}: {m}")))?;
                }
            }
        } else {
            for k in 0..self.dists.len() {
                enc::write_ans_hist(b, &self.dists[k], self.log_alpha, &self.hist_opts[k])
                    .map_err(|m| err(format!("hist[{k}]: {m}")))?;
            }
        }
        Ok(())
    }

    fn write_map(&self, b: &mut Bits, loc: &Loc) -> R<()> {
        if self.map.len() == 1 {
            return Ok(());
        }
        b.bit(self.map_simple);
        if self.map_simple && !self.map_keys.is_empty() {
            return Err(Error::new(loc.clone(), "map.<key> keys need map.method=entropy"));
        }
        if self.map_simple {
            let max = *self.map.iter().max().unwrap();
            let nbits = enc::add_log2_ceil(max);
            b.put(2, nbits as u64);
            for &c in &self.map {
                b.put(nbits, c as u64);
            }
            return Ok(());
        }
        b.bit(self.map_mtf);
        let mut vals = self.map.clone();
        if self.map_mtf {
            let mut mtf: Vec<u32> = (0..256).collect();
            for v in vals.iter_mut() {
                let i = mtf.iter().position(|&x| x == *v).unwrap();
                mtf.remove(i);
                mtf.insert(0, *v);
                *v = i as u32;
            }
        }
        // The nested code: one context; `map.<key>` keys, by default
        // hybrid (4, 0, 0) and the default rules.
        let mut keys = vec![Key { name: "ctxs".into(), index: None, value: KeyValue::Int(1), loc: loc.clone() }];
        if !self.map_keys.iter().any(|k| k.name == "hybrid") {
            keys.push(Key { name: "hybrid".into(), index: None, value: KeyValue::Tuple(vec![4, 0, 0]), loc: loc.clone() });
        }
        keys.extend(self.map_keys.iter().cloned());
        let spec = parse_spec(&keys)?;
        let elems = vals
            .iter()
            .map(|&v| SymElem::Sym { ctx: 0, val: SymVal::Int(v as u64), loc: loc.clone() })
            .collect();
        let block = SymbolsDecl { code: 0, loc: loc.clone(), elems };
        let (nested, toks) = build(&spec, loc, &[&block], false)?;
        nested.write_header(b, loc)?;
        let mut out = Vec::new();
        nested.encode(&block, &toks[0], b, &mut out)?;
        debug_assert!(out.is_empty());
        Ok(())
    }

    /// Encodes one symbol block. Bits accumulate in `b`; raw emitters flush
    /// `b` into `out` and are appended as they are.
    fn encode(&self, block: &SymbolsDecl, toks: &[Vec<Token>], b: &mut Bits, out: &mut Vec<Ir>) -> R<()> {
        let flat: Vec<(usize, Token)> =
            toks.iter().enumerate().flat_map(|(i, t)| t.iter().map(move |&x| (i, x))).collect();
        let sym_locs: Vec<&Loc> = block
            .elems
            .iter()
            .filter_map(|e| if let SymElem::Sym { loc, .. } = e { Some(loc) } else { None })
            .collect();
        let mut refills = vec![None; flat.len()];
        if !self.prefix {
            let mut state = enc::ANS_FINAL_STATE;
            for (j, &(i, t)) in flat.iter().enumerate().rev() {
                refills[j] = self.tables[t.cluster]
                    .push(&mut state, t.token as usize)
                    .map_err(|m| Error::new(sym_locs[i].clone(), m))?;
            }
            b.put(32, state as u64);
        }
        let mut j = 0;
        let mut si = 0;
        for e in &block.elems {
            match e {
                SymElem::Raw(em, loc) => {
                    flush(b, out, loc);
                    out.push(Ir::Emit(em.clone(), loc.clone()));
                }
                SymElem::Sym { .. } => {
                    while j < flat.len() && flat[j].0 == si {
                        let t = flat[j].1;
                        if self.prefix {
                            let ls = &self.lengths[t.cluster];
                            if ls.iter().filter(|&&l| l != 0).count() > 1 {
                                let l = ls[t.token as usize];
                                b.put_msb(l as u32, self.codes[t.cluster][t.token as usize] as u64);
                            }
                        } else if let Some(w) = refills[j] {
                            b.put(16, w as u64);
                        }
                        b.put(t.nbits, t.bits);
                        j += 1;
                    }
                    si += 1;
                }
            }
        }
        Ok(())
    }
}

fn write_u32(b: &mut Bits, v: u32, dists: &[(u32, u32); 4]) -> Result<(), String> {
    for (sel, &(bits, off)) in dists.iter().enumerate() {
        let max = off as u64 + ((1u64 << bits) - 1);
        if (v as u64) >= off as u64 && (v as u64) <= max {
            b.put(2, sel as u64);
            b.put(bits, (v - off) as u64);
            return Ok(());
        }
    }
    Err(format!("value {v} is not representable"))
}

fn flush(b: &mut Bits, out: &mut Vec<Ir>, loc: &Loc) {
    if !b.0.is_empty() {
        out.push(Ir::Emit(Emit::Bits(std::mem::take(&mut b.0)), loc.clone()));
    }
}

/// Replaces `%code` / `%symbols` with plain emitters.
pub fn lower(p: &mut Program) -> Result<(), Error> {
    for s in &mut p.streams {
        if !s.items.iter().any(|ir| matches!(ir, Ir::Code(_) | Ir::Symbols(_))) {
            continue;
        }
        let items = std::mem::take(&mut s.items);
        // Codes by label; symbol blocks by code.
        let mut decls: HashMap<LabelId, &CodeDecl> = HashMap::new();
        let mut users: HashMap<LabelId, Vec<&SymbolsDecl>> = HashMap::new();
        for ir in &items {
            match ir {
                Ir::Code(c) => {
                    if decls.insert(c.label, c).is_some() {
                        return Err(Error::new(c.loc.clone(), "label already names a %code"));
                    }
                }
                Ir::Symbols(sd) => users.entry(sd.code).or_default().push(sd),
                _ => {}
            }
        }
        let mut built: HashMap<LabelId, (Code, Vec<Vec<Vec<Token>>>)> = HashMap::new();
        for (&label, c) in &decls {
            let spec = parse_spec(&c.keys)?;
            let blocks = users.get(&label).cloned().unwrap_or_default();
            built.insert(label, build(&spec, &c.loc, &blocks, c.frozen.is_some())?);
        }
        let mut next_block: HashMap<LabelId, usize> = HashMap::new();
        let mut out = Vec::with_capacity(items.len());
        for ir in &items {
            match ir {
                Ir::Code(c) => {
                    out.push(Ir::Start(c.label));
                    match &c.frozen {
                        Some(f) => out.extend(f.iter().cloned()),
                        None => {
                            let mut b = Bits::default();
                            built[&c.label].0.write_header(&mut b, &c.loc)?;
                            flush(&mut b, &mut out, &c.loc);
                        }
                    }
                    out.push(Ir::End(c.label));
                }
                Ir::Symbols(sd) => {
                    let Some((code, toks)) = built.get(&sd.code) else {
                        let name = &s.labels[sd.code].name;
                        return Err(Error::new(sd.loc.clone(), format!("`${name}` is not a %code in this stream")));
                    };
                    let k = next_block.entry(sd.code).or_insert(0);
                    let mut b = Bits::default();
                    code.encode(sd, &toks[*k], &mut b, &mut out)?;
                    flush(&mut b, &mut out, &sd.loc);
                    *k += 1;
                }
                other => out.push(other.clone()),
            }
        }
        s.items = out;
    }
    Ok(())
}
