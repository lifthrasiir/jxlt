//! The live form of entropy-coded data: `%code` + `%symbols` instead of
//! symbol-by-symbol bits. Every candidate is checked by assembling it and
//! comparing with the original bits; the ladder of forms is
//!
//! 1. `%code` with the minimal keys (distributions derived from counts);
//! 2. the same with `log_alpha` pinned;
//! 3. distributions / code lengths pinned, default serialization; then
//!    libjxl's serialization (`lengths.method=brotli`, or `hist.rule=libjxl`
//!    with the shift and omitted position as read);
//! 4. frozen header (verbatim bits) with live symbols, per stream;
//! 5. everything frozen (the tokens as traced).

use std::collections::HashMap;
use std::fmt::Write;

use crate::entropy::{Code, HistForm, Hists, MapForm};
use crate::trace::{Enc, LiveSym, Mark, Tok};

/// One element of a `%symbols` body.
enum El {
    Sym { ctx: u32, val: LiveSym, label: String },
    Bits { name: String, bits: String },
    Annot(String),
}

struct StreamInfo {
    begin: usize,
    end: usize,
    /// Bit range of the stream in the input.
    pos: (u64, u64),
    els: Option<Vec<El>>,
}

struct CodeInfo {
    id: usize,
    begin: usize,
    end: usize,
    pos: (u64, u64),
    streams: Vec<StreamInfo>,
}

fn bits_string(data: &[u8], pos: u64, n: u64) -> String {
    (pos..pos + n).map(|p| if (data[(p / 8) as usize] >> (p % 8)) & 1 == 1 { '1' } else { '0' }).collect()
}

fn field_bits(enc: &Enc) -> Option<u64> {
    match enc {
        Enc::U(n) => Some(*n as u64),
        Enc::Code { nbits, .. } => Some(*nbits),
        Enc::Be(n) => Some(8 * *n as u64),
        Enc::F16 => Some(16),
        _ => None,
    }
}

/// Elements of a stream, or `None` if its tokens cannot be expressed in a
/// `%symbols` block.
fn elements(data: &[u8], toks: &[Tok], ans: bool) -> Option<Vec<El>> {
    let mut els = Vec::new();
    let mut skip_state = ans;
    for t in toks {
        match t {
            Tok::Field { name, enc, pos, .. } if skip_state && name == "ans_state" => {
                let _ = (enc, pos);
                skip_state = false;
            }
            Tok::Sym { ctx, live: Some(v), label, .. } => {
                els.push(El::Sym { ctx: *ctx, val: *v, label: label.clone() })
            }
            Tok::Sym { live: None, .. } => {}
            Tok::Field { name, enc, pos, .. } => {
                let n = field_bits(enc)?;
                els.push(El::Bits { name: name.clone(), bits: bits_string(data, *pos, n) });
            }
            Tok::Raw { pos, nbits } => els.push(El::Bits { name: String::new(), bits: bits_string(data, *pos, *nbits) }),
            Tok::Begin { name, annots, .. } => {
                let mut a = name.clone();
                for x in annots {
                    a.push(' ');
                    a.push_str(x);
                }
                els.push(El::Annot(a));
            }
            Tok::End => {}
            Tok::Annot(a) => els.push(El::Annot(a.clone())),
            other => {
                if std::env::var_os("JXLT_LIVE_DEBUG").is_some() {
                    eprintln!("live: stream rejected at {other:?}");
                }
                return None;
            }
        }
    }
    if skip_state {
        return None;
    }
    Some(els)
}

fn clean_annot(s: &str) -> String {
    // Annotations nest `<>`; keep them balanced and free of braces.
    s.replace(['<', '>'], "").replace(['{', '}'], "")
}

/// Shortest run of identical symbols written with `*N`.
const MIN_RUN: usize = 4;

/// Renders a `%symbols` body; returns (default context, lines).
fn render(els: &[El]) -> (Option<u32>, Vec<String>) {
    let mut ctxs = els.iter().filter_map(|e| if let El::Sym { ctx, .. } = e { Some(*ctx) } else { None });
    let first = ctxs.next();
    let common = first.filter(|&c| ctxs.all(|x| x == c));
    let mut lines = Vec::new();
    let mut cur = String::new();
    let push = |cur: &mut String, lines: &mut Vec<String>, s: &str| {
        if !cur.is_empty() && cur.len() + 1 + s.len() > 100 {
            lines.push(std::mem::take(cur));
        }
        if !cur.is_empty() {
            cur.push(' ');
        }
        cur.push_str(s);
    };
    let mut i = 0;
    while i < els.len() {
        let e = &els[i];
        i += 1;
        match e {
            El::Annot(a) => {
                if !cur.is_empty() {
                    lines.push(std::mem::take(&mut cur));
                }
                lines.push(format!("<{}>", clean_annot(a)));
            }
            El::Bits { name, bits } => {
                let s = if name.is_empty() { format!("b\"{bits}\"") } else { format!("<{name}> b\"{bits}\"") };
                push(&mut cur, &mut lines, &s);
            }
            El::Sym { ctx, val, label } => {
                let mut s = String::new();
                if !label.is_empty() {
                    write!(s, "<{}> ", clean_annot(label)).unwrap();
                }
                if common.is_none() {
                    write!(s, "{ctx}:").unwrap();
                }
                match val {
                    LiveSym::Val(v) => write!(s, "{v}").unwrap(),
                    LiveSym::Lz(l, d) => write!(s, "lz({l}, {d})").unwrap(),
                }
                // A run of identical unlabeled symbols is written `value*N`.
                if label.is_empty() {
                    let same = |e: &El| matches!(e, El::Sym { ctx: c, val: v, label: l } if c == ctx && v == val && l.is_empty());
                    let n = 1 + els[i..].iter().take_while(|e| same(e)).count();
                    if n >= MIN_RUN {
                        write!(s, "*{n}").unwrap();
                        i += n - 1;
                    }
                }
                push(&mut cur, &mut lines, &s);
            }
        }
    }
    if !cur.is_empty() {
        lines.push(cur);
    }
    (common, lines)
}

fn symbols_text(label: &str, ctx: Option<u32>, lines: &[String]) -> String {
    let mut t = match ctx {
        Some(c) => format!("%symbols ${label} ctx={c} {{\n"),
        None => format!("%symbols ${label} {{\n"),
    };
    for l in lines {
        t.push_str(l);
        t.push('\n');
    }
    t.push_str("}\n");
    t
}

/// Key sets for ladder steps 1–3 and the frozen keys.
pub(crate) fn keys(code: &Code, step: u32) -> String {
    format!("ctxs={}{}", code.num_ctx, keys_p(code, step, ""))
}

/// The keys after `ctxs`, each name prefixed with `p` (`map.` for the
/// nested code of a context map).
fn keys_p(code: &Code, step: u32, p: &str) -> String {
    let mut k = String::new();
    let hy: Vec<String> =
        code.configs.iter().map(|h| format!("({},{},{})", h.split_exponent, h.msb_in_token, h.lsb_in_token)).collect();
    if hy.iter().all(|h| *h == hy[0]) {
        write!(k, " {p}hybrid={}", hy[0]).unwrap();
    } else {
        for (i, h) in hy.iter().enumerate() {
            write!(k, " {p}hybrid[{i}]={h}").unwrap();
        }
    }
    if let Some(lz) = &code.lz77 {
        let c = &lz.len_cfg;
        write!(k, " {p}lz77=({},{},{},{},{})", lz.min_symbol, lz.min_length, c.split_exponent, c.msb_in_token, c.lsb_in_token)
            .unwrap();
    }
    if code.clusters.iter().enumerate().any(|(i, &c)| c as usize != i) {
        write!(k, " {p}map={}", crate::trace::compact_list(&code.clusters)).unwrap();
    }
    match &code.hists {
        Hists::Prefix(h) => {
            write!(k, " {p}prefix").unwrap();
            if step >= 3 {
                for (i, ph) in h.iter().enumerate() {
                    let mut l = ph.lengths.clone();
                    if let Some(s) = ph.single_symbol() {
                        l = vec![0; ph.lengths.len().max(s as usize + 1)];
                        l[s as usize] = 1;
                    }
                    let alphabet = l.len();
                    while l.len() > 1 && l.last() == Some(&0) {
                        l.pop();
                    }
                    write!(k, " {p}alphabet[{i}]={alphabet} {p}lengths[{i}]={}", crate::trace::compact_list(&l)).unwrap();
                }
            }
        }
        Hists::Ans { log_alpha, hists } => {
            if step >= 2 {
                write!(k, " {p}log_alpha={log_alpha}").unwrap();
            }
            if step >= 3 {
                for (i, h) in hists.iter().enumerate() {
                    let mut d = h.dist.clone();
                    while d.len() > 1 && d.last() == Some(&0) {
                        d.pop();
                    }
                    write!(k, " {p}hist[{i}]={}", crate::trace::compact_list(&d)).unwrap();
                }
            }
        }
    }
    k
}


/// Keys (after step 3's) that reproduce libjxl's serialization: its rules
/// (`rule` for ANS histograms) plus the choices it makes from data the
/// stream does not keep, as read: histogram shift and omitted position,
/// context map method and the nested code.
fn libjxl_keys(code: &Code, rule: &str, p: &str) -> String {
    let mut k = String::new();
    match &code.hists {
        Hists::Prefix(_) => write!(k, " {p}lengths.method=brotli").unwrap(),
        Hists::Ans { hists, .. } => {
            write!(k, " {p}hist.rule={rule}").unwrap();
            for (i, h) in hists.iter().enumerate() {
                match h.form {
                    HistForm::Simple => {}
                    HistForm::Flat => write!(k, " {p}hist[{i}].method=flat").unwrap(),
                    HistForm::General { shift, omit, alphabet: _ } => {
                        write!(k, " {p}hist[{i}].method=general {p}hist[{i}].shift={shift} {p}hist[{i}].omit={omit}").unwrap()
                    }
                }
            }
        }
    }
    match &code.map_form {
        MapForm::None => {}
        MapForm::Simple => write!(k, " {p}map.method=simple").unwrap(),
        MapForm::Entropy { mtf, code: nested } => {
            write!(k, " {p}map.method=entropy {p}map.mtf={}", *mtf as u8).unwrap();
            let np = format!("{p}map.");
            k.push_str(&keys_p(nested, 3, &np));
            k.push_str(&libjxl_keys(nested, rule, &np));
        }
    }
    k
}

/// LSB-first bits of the given ranges, padded to whole bytes.
fn expected(data: &[u8], ranges: &[(u64, u64)]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut n = 0u64;
    for &(a, b) in ranges {
        for p in a..b {
            if n.is_multiple_of(8) {
                out.push(0);
            }
            if (data[(p / 8) as usize] >> (p % 8)) & 1 == 1 {
                *out.last_mut().unwrap() |= 1 << (n % 8);
            }
            n += 1;
        }
    }
    out
}

fn assembles_to(text: &str, want: &[u8]) -> bool {
    matches!(jxlt_asm::assemble("live", text, &Default::default()), Ok(b) if b == want)
}

/// Rewrites a token list into the live form where it reproduces the bits.
pub fn liven(data: &[u8], toks: Vec<Tok>, codes: &[Option<Code>]) -> Vec<Tok> {
    // Find top-level code headers and the streams that use them.
    let mut infos: Vec<CodeInfo> = Vec::new();
    let mut by_id: HashMap<usize, usize> = HashMap::new();
    let mut depth = 0;
    let mut open_code: Option<(usize, usize, u64)> = None;
    let mut open_stream: Option<(usize, usize, u64)> = None;
    let mut orphan_streams: Vec<(usize, StreamInfo)> = Vec::new();
    for (i, t) in toks.iter().enumerate() {
        let Tok::Mark(m) = t else { continue };
        match *m {
            Mark::CodeBegin { id, pos } => {
                if depth == 0 {
                    open_code = Some((id, i, pos));
                }
                depth += 1;
            }
            Mark::CodeEnd { pos } => {
                depth -= 1;
                if depth == 0
                    && let Some((id, b, p0)) = open_code.take()
                {
                    by_id.insert(id, infos.len());
                    infos.push(CodeInfo { id, begin: b, end: i, pos: (p0, pos), streams: Vec::new() });
                }
            }
            Mark::StreamBegin { code, pos } if depth == 0 => {
                open_stream = Some((code, i, pos));
            }
            Mark::StreamEnd { pos } if depth == 0 => {
                if let Some((code, b, p0)) = open_stream.take() {
                    let ans = matches!(codes.get(code).and_then(|c| c.as_ref()).map(|c| &c.hists), Some(Hists::Ans { .. }));
                    let els = elements(data, &toks[b + 1..i], ans);
                    orphan_streams.push((code, StreamInfo { begin: b, end: i, pos: (p0, pos), els }));
                }
            }
            _ => {}
        }
    }
    for (code, s) in orphan_streams {
        if let Some(&k) = by_id.get(&code) {
            infos[k].streams.push(s);
        }
    }

    // Decide the form of each code and its streams.
    let mut replace: HashMap<usize, (usize, Tok)> = HashMap::new(); // begin -> (end, token)
    for ci in &infos {
        let Some(Some(code)) = codes.get(ci.id) else { continue };
        let label = format!("e{}", ci.id);
        let rendered: Vec<Option<(Option<u32>, Vec<String>)>> =
            ci.streams.iter().map(|s| s.els.as_ref().map(|e| render(e))).collect();
        let mut ranges = vec![ci.pos];
        ranges.extend(ci.streams.iter().map(|s| s.pos));
        let want_all = expected(data, &ranges);
        let mut chosen = None;
        if rendered.iter().all(|r| r.is_some()) {
            for step in 1..=5 {
                // Step 3 again with libjxl's (brotli's) length serialization.
                let k = match step {
                    4 => keys(code, 3) + &libjxl_keys(code, "libjxl_0_7", ""),
                    // Only differs if an ANS histogram is involved.
                    5 if !libjxl_keys(code, "", "").contains("hist.rule") => break,
                    5 => keys(code, 3) + &libjxl_keys(code, "libjxl_0_12", ""),
                    _ => keys(code, step),
                };
                let mut text = format!("%jxlt 1\n${label} %code {{ {k} }}\n");
                for (c, l) in rendered.iter().flatten() {
                    text.push_str(&symbols_text(&label, *c, l));
                }
                text.push_str("align\n");
                if assembles_to(&text, &want_all) {
                    chosen = Some(k);
                    break;
                }
            }
        }
        let frozen_keys = keys(code, 3);
        let header_bits = bits_string(data, ci.pos.0, ci.pos.1 - ci.pos.0);
        let live_streams: Vec<bool> = match &chosen {
            Some(_) => vec![true; ci.streams.len()],
            None => ci
                .streams
                .iter()
                .zip(&rendered)
                .map(|(s, r)| {
                    let Some((c, l)) = r else { return false };
                    let mut text = format!("%jxlt 1\n${label} %code frozen {{ {frozen_keys} }} {{ b\"{header_bits}\" }}\n");
                    text.push_str(&symbols_text(&label, *c, l));
                    text.push_str("align\n");
                    let ok = assembles_to(&text, &expected(data, &[ci.pos, s.pos]));
                    if !ok && std::env::var_os("JXLT_LIVE_DEBUG").is_some() {
                        let r = jxlt_asm::assemble("live", &text, &Default::default());
                        eprintln!("live: frozen stream mismatch for e{}: {:?}", ci.id, r.as_ref().map(|b| b.len()).map_err(|e| e.to_string()));
                    }
                    ok
                })
                .collect(),
        };
        if chosen.is_none() && !live_streams.iter().any(|&x| x) {
            continue; // Nothing gains from the live form.
        }
        let code_tok = match chosen {
            Some(k) => Tok::LiveCode { label: label.clone(), keys: k, frozen: None },
            None => Tok::LiveCode {
                label: label.clone(),
                keys: frozen_keys.clone(),
                frozen: Some(toks[ci.begin + 1..ci.end].to_vec()),
            },
        };
        replace.insert(ci.begin, (ci.end, code_tok));
        for ((s, r), live) in ci.streams.iter().zip(rendered).zip(live_streams) {
            if let (true, Some((c, lines))) = (live, r) {
                replace.insert(s.begin, (s.end, Tok::LiveSymbols { label: label.clone(), ctx: c, lines }));
            }
        }
    }

    let mut out = Vec::with_capacity(toks.len());
    let mut it = toks.into_iter().enumerate();
    while let Some((i, t)) = it.next() {
        if let Some((end, tok)) = replace.remove(&i) {
            out.push(tok);
            for _ in i..end {
                it.next();
            }
            continue;
        }
        out.push(t);
    }
    out
}
