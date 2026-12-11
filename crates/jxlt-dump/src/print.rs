//! Renders tokens as JXLT text.

use std::fmt::Write;

use jxlt_asm::PreludeTables;
use jxlt_asm::ast::{Dist, Tmpl};

use crate::trace::{Disp, Enc, Part, Tok, Val, fmt_pos};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PosMode {
    None,
    #[default]
    Blocks,
    All,
}

pub struct Printer<'p> {
    prelude: Option<&'p PreludeTables>,
    pos_mode: PosMode,
    out: String,
    indent: usize,
    blocks: Vec<String>,
}

pub fn quote(s: &[u8]) -> String {
    let mut o = String::from("\"");
    for &b in s {
        match b {
            b'"' => o.push_str("\\\""),
            b'\\' => o.push_str("\\\\"),
            b'\n' => o.push_str("\\n"),
            b'\r' => o.push_str("\\r"),
            b'\t' => o.push_str("\\t"),
            0x20..=0x7e => o.push(b as char),
            _ => write!(o, "\\x{b:02x}").unwrap(),
        }
    }
    o.push('"');
    o
}

/// Mostly printable ASCII or UTF-8 text with line breaks.
fn is_text(s: &[u8]) -> bool {
    !s.is_empty()
        && std::str::from_utf8(s).is_ok()
        && s.iter().all(|&b| b >= 0x20 || b == b'\n' || b == b'\r' || b == b'\t')
}

fn printable(s: &[u8]) -> bool {
    !s.is_empty() && s.iter().all(|&b| (0x20..0x7f).contains(&b))
}

pub fn hex(s: &[u8]) -> String {
    let mut o = String::from("x\"");
    for (i, b) in s.iter().enumerate() {
        if i > 0 && i % 4 == 0 {
            o.push(' ');
        }
        write!(o, "{b:02x}").unwrap();
    }
    o.push('"');
    o
}

fn dist_text(d: &Dist) -> String {
    match (d.bits, d.offset) {
        (0, c) => format!("{c}"),
        (b, 0) => format!("u{b}"),
        (b, o) => format!("u{b}+{o}"),
    }
}

pub fn u32_table(dists: &[Dist; 4]) -> String {
    let parts: Vec<String> = dists.iter().map(dist_text).collect();
    format!("U32[{}]", parts.join(" | "))
}

fn first_fit(dists: &[Dist; 4], v: u64) -> Option<u8> {
    dists.iter().position(|d| d.fits(v as i128)).map(|p| p as u8)
}

fn u64_min_chunks(v: u64) -> u8 {
    let mut rem = v >> 12;
    let mut k = 0;
    while rem != 0 {
        rem >>= if k == 6 { 4 } else { 8 };
        k += 1;
    }
    k
}

fn u64_canonical(v: u64) -> (u8, u8) {
    match v {
        0 => (0, 0),
        1..=16 => (1, 0),
        17..=272 => (2, 0),
        _ => (3, u64_min_chunks(v)),
    }
}

impl<'p> Printer<'p> {
    pub fn new(prelude: Option<&'p PreludeTables>, pos_mode: PosMode) -> Self {
        Printer { prelude, pos_mode, out: String::new(), indent: 0, blocks: Vec::new() }
    }

    pub fn finish(self) -> String {
        self.out
    }

    pub fn line(&mut self, s: &str) {
        for _ in 0..self.indent {
            self.out.push_str("  ");
        }
        self.out.push_str(s);
        self.out.push('\n');
    }

    pub fn open(&mut self, header: &str) {
        self.line(&format!("{header} {{"));
        self.indent += 1;
    }

    pub fn close(&mut self) {
        self.indent -= 1;
        self.line("}");
    }

    fn pos_prefix(&self, pos: u64, is_block: bool) -> String {
        match self.pos_mode {
            PosMode::All => format!("{} ", fmt_pos(pos)),
            PosMode::Blocks if is_block => format!("{} ", fmt_pos(pos)),
            _ => String::new(),
        }
    }

    /// The template a field's encoding needs, and whether the selector
    /// (or chunk count) is the canonical choice.
    fn enc_text(&self, name: &str, enc: &Enc, v: u64) -> Option<String> {
        let block = self.blocks.last().map(String::as_str).unwrap_or("");
        let pre = self.prelude.and_then(|p| p.fields.get(&format!("{block}.{name}")));
        let def_for = |dists: &[Dist; 4]| -> Option<String> {
            let p = self.prelude?;
            let mut names: Vec<&String> = p
                .defs
                .iter()
                .filter(|(_, t)| matches!(t, Tmpl::U32 { dists: d, sel: None } if d == dists))
                .map(|(n, _)| n)
                .collect();
            names.sort();
            names.first().map(|s| s.to_string())
        };
        Some(match enc {
            Enc::U(n) => {
                if pre == Some(&Tmpl::U(*n)) {
                    return None;
                }
                format!("u{n}")
            }
            Enc::Be(n) => {
                if pre == Some(&Tmpl::Be(*n)) {
                    return None;
                }
                format!("be{}", 8 * n)
            }
            Enc::F16 => {
                if pre == Some(&Tmpl::F16) {
                    return None;
                }
                "F16".into()
            }
            Enc::U32 { dists, sel } => {
                let canonical = first_fit(dists, v) == Some(*sel);
                if let Some(Tmpl::U32 { dists: pd, sel: psel }) = pre
                    && pd == dists && (psel.map_or(canonical, |s| s == *sel)) {
                        return None;
                    }
                let base = def_for(dists).unwrap_or_else(|| u32_table(dists));
                if canonical { base } else { format!("{base}.{sel}") }
            }
            Enc::U64 { sel, extra } => {
                let (cs, ck) = u64_canonical(v);
                let canonical = (*sel, *extra) == (cs, ck);
                if canonical {
                    if matches!(pre, Some(Tmpl::U64 { sel: None, extra: None })) {
                        return None;
                    }
                    "U64".into()
                } else if *sel == 3 && *extra == u64_min_chunks(v) {
                    "U64.3".into()
                } else if *sel == 3 {
                    format!("U64.3+{extra}")
                } else {
                    format!("U64.{sel}")
                }
            }
            Enc::Bytes(_) | Enc::Code { .. } => return None,
        })
    }

    fn bits_text(data: &[u8], pos: u64, nbits: u64) -> String {
        let s: String = (pos..pos + nbits).map(|q| if data[(q / 8) as usize] >> (q % 8) & 1 != 0 { '1' } else { '0' }).collect();
        format!("b\"{s}\"")
    }

    fn val_text(data: &[u8], enc: &Enc, val: &Val, disp: Disp) -> String {
        match (enc, val) {
            (Enc::Code { pos, nbits }, v) => format!("{} <{}>", Self::bits_text(data, *pos, *nbits), v.get()),
            (Enc::Bytes(b), _) => {
                if printable(b) {
                    quote(b)
                } else {
                    hex(b)
                }
            }
            (_, Val::Expr(e, _)) => format!("={e}"),
            (Enc::F16, Val::Lit(v)) => jxlt_asm::f16::format(*v as u16),
            (_, Val::Lit(v)) => match disp {
                Disp::Dec => v.to_string(),
                Disp::Hex => format!("0x{v:x}"),
                Disp::Bool => (if *v != 0 { "true" } else { "false" }).into(),
            },
        }
    }

    fn annots_text(annots: &[String]) -> String {
        annots.iter().map(|a| format!(" <{a}>")).collect()
    }

    fn raw(&mut self, data: &[u8], pos: u64, nbits: u64, prefix: &str) {
        let end = pos + nbits;
        let mut p = pos;
        let bit = |p: u64| data[(p / 8) as usize] >> (p % 8) & 1 != 0;
        let mut first = true;
        let pre = |first: &mut bool| -> String {
            if std::mem::take(first) { prefix.to_string() } else { String::new() }
        };
        if nbits < 32 {
            let s: String = (p..end).map(|q| if bit(q) { '1' } else { '0' }).collect();
            let pf = pre(&mut first);
            self.line(&format!("{pf}b\"{s}\""));
            return;
        }
        if !p.is_multiple_of(8) {
            let lead_end = end.min((p / 8 + 1) * 8);
            let s: String = (p..lead_end).map(|q| if bit(q) { '1' } else { '0' }).collect();
            let pf = pre(&mut first);
            self.line(&format!("{pf}b\"{s}\""));
            p = lead_end;
        }
        while end - p >= 8 {
            let nbytes = ((end - p) / 8).min(32);
            let start = (p / 8) as usize;
            let pf = pre(&mut first);
            self.line(&format!("{pf}{}", hex(&data[start..start + nbytes as usize])));
            p += 8 * nbytes;
        }
        if p < end {
            let s: String = (p..end).map(|q| if bit(q) { '1' } else { '0' }).collect();
            let pf = pre(&mut first);
            self.line(&format!("{pf}b\"{s}\""));
        }
    }

    pub fn tokens(&mut self, data: &[u8], toks: &[Tok]) {
        for t in toks {
            match t {
                Tok::Begin { name, label, annots, pos } => {
                    let mut h = self.pos_prefix(*pos, true);
                    if let Some(l) = label {
                        write!(h, "${l} ").unwrap();
                    }
                    h.push_str(name);
                    h.push_str(&Self::annots_text(annots));
                    self.open(&h);
                    self.blocks.push(name.clone());
                }
                Tok::End => {
                    self.blocks.pop();
                    self.close();
                }
                Tok::Field { name, enc, val, disp, annots, pos } => {
                    let mut l = self.pos_prefix(*pos, false);
                    write!(l, "{name}: ").unwrap();
                    if let Some(e) = self.enc_text(name, enc, val.get()) {
                        write!(l, "{e} ").unwrap();
                    }
                    l.push_str(&Self::val_text(data, enc, val, *disp));
                    l.push_str(&Self::annots_text(annots));
                    self.line(&l);
                }
                Tok::Raw { pos, nbits } => {
                    let pf = self.pos_prefix(*pos, false);
                    self.raw(data, *pos, *nbits, &pf);
                }
                Tok::Align { pos } => {
                    let pf = self.pos_prefix(*pos, false);
                    self.line(&format!("{pf}align"));
                }
                Tok::Annot(a) => self.line(&format!("<{a}>")),
                Tok::Point(l) => self.line(&format!("${l};")),
                Tok::Sym { annot, parts, .. } => {
                    let mut l = format!("<{annot}>");
                    for p in parts {
                        match p {
                            Part::Bits { pos, nbits } => {
                                write!(l, " {}", Self::bits_text(data, *pos, *nbits)).unwrap();
                            }
                            Part::U { n, v } => {
                                if *n == 16 || *n == 32 {
                                    write!(l, " u{n} 0x{v:x}").unwrap();
                                } else {
                                    write!(l, " u{n} {v}").unwrap();
                                }
                            }
                        }
                    }
                    self.line(&l);
                }
                Tok::Mark(_) => {}
                Tok::LiveCode { label, keys, frozen } => match frozen {
                    None => self.line(&format!("${label} %code {{ {keys} }}")),
                    Some(inner) => {
                        self.line(&format!("${label} %code frozen {{ {keys} }} {{"));
                        self.indent += 1;
                        self.tokens(data, inner);
                        self.indent -= 1;
                        self.line("}");
                    }
                },
                Tok::LiveSymbols { label, ctx, lines } => {
                    let head = match ctx {
                        Some(c) => format!("%symbols ${label} ctx={c}"),
                        None => format!("%symbols ${label}"),
                    };
                    self.open(&head);
                    for l in lines {
                        self.line(l);
                    }
                    self.close();
                }
                Tok::View { name, bytes } => {
                    self.open(&format!("%view {name}"));
                    if is_text(bytes) {
                        // Text (XMP, …): one string per line, up to ~100 columns.
                        for l in bytes.split_inclusive(|&b| b == b'\n') {
                            for chunk in l.chunks(96) {
                                self.line(&quote(chunk));
                            }
                        }
                    } else {
                        for chunk in bytes.chunks(32) {
                            self.line(&hex(chunk));
                        }
                    }
                    self.close();
                }
                Tok::Splice { stream, from, to } => {
                    let to = match to {
                        Some(t) => t.to_string(),
                        None => "end".into(),
                    };
                    self.line(&format!("%splice {stream}[{from}, {to}]"));
                }
            }
        }
    }
}
