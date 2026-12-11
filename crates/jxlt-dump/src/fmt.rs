//! `jxlt fmt`: normalizes a JXLT text without changing what it assembles to.
//!
//! - `Mode::Positions` (default) keeps the text as written and rewrites
//!   every position assertion to the actual position in canonical form
//!   (`@B` / `@B.b`; `@.N` is converted). Only assertions in the file itself
//!   are touched; an assertion reached at several different positions (a
//!   `%def` template used more than once) is left alone and reported.
//! - `Mode::Canonical` replaces the text with a fresh dump of its bytes,
//!   which uses the shortest exactly-reproducing form (the ladder in live.rs).
//! - `Mode::Expand` is the same, fully frozen.
//!
//! In every mode the result assembles to the same bytes as the input; this
//! is checked before returning.

use std::collections::BTreeMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Positions,
    Canonical,
    Expand,
}

pub struct Formatted {
    pub text: String,
    /// Warnings (e.g. ambiguous template positions).
    pub notes: Vec<String>,
}

fn word_end(line: &[u8], from: usize) -> usize {
    let mut e = from;
    while e < line.len() && (line[e].is_ascii_alphanumeric() || b"-+._".contains(&line[e])) {
        e += 1;
    }
    e
}

pub fn fmt(name: &str, src: &str, mode: Mode) -> Result<Formatted, String> {
    let no_check = jxlt_asm::Options { check_pos: false, ..Default::default() };
    let (bytes, report) = jxlt_asm::assemble_with_report(name, src, &no_check).map_err(|e| e.to_string())?;
    let mut notes = Vec::new();
    let text = match mode {
        Mode::Canonical | Mode::Expand => {
            let opts = crate::Options { frozen: mode == Mode::Expand, ..Default::default() };
            crate::dump(&bytes, &opts)
        }
        Mode::Positions => {
            // (line, col) -> actual positions seen.
            let mut at: BTreeMap<(u32, u32), Vec<u64>> = BTreeMap::new();
            for r in report.iter().filter(|r| &*r.loc.file == name) {
                let v = at.entry((r.loc.line, r.loc.col)).or_default();
                if !v.contains(&r.actual) {
                    v.push(r.actual);
                }
            }
            let mut out = String::with_capacity(src.len());
            for (i, line) in src.split_inclusive('\n').enumerate() {
                let ln = (i + 1) as u32;
                let b = line.as_bytes();
                let mut last = 0;
                for (&(_, col), actual) in at.range((ln, 0)..(ln + 1, 0)) {
                    let c = col as usize - 1;
                    if b.get(c) != Some(&b'@') || c < last {
                        notes.push(format!("{name}:{ln}:{col}: position assertion not found in the source"));
                        continue;
                    }
                    let mut w = c + 1;
                    while w < b.len() && (b[w] == b' ' || b[w] == b'\t') {
                        w += 1;
                    }
                    let e = word_end(b, w);
                    out.push_str(&line[last..c]);
                    if let [one] = actual[..] {
                        out.push_str(&jxlt_asm::fmt_pos(one));
                    } else {
                        let list: Vec<String> = actual.iter().map(|&a| jxlt_asm::fmt_pos(a)).collect();
                        notes.push(format!("{name}:{ln}:{col}: reached at several positions ({}); left as is", list.join(", ")));
                        out.push_str(&line[c..e]);
                    }
                    last = e;
                }
                out.push_str(&line[last..]);
            }
            out
        }
    };
    let again = jxlt_asm::assemble(name, &text, &Default::default()).map_err(|e| format!("internal error: formatted text does not assemble: {e}"))?;
    if again != bytes {
        return Err("internal error: formatted text assembles to different bytes".into());
    }
    Ok(Formatted { text, notes })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renumbers_positions() {
        let src = "%jxlt 1\n@7 u3 5 @.3 u8 1 @ 0.1\nu5 0 @99\n";
        let f = fmt("t", src, Mode::Positions).unwrap();
        assert_eq!(f.text, "%jxlt 1\n@0 u3 5 @0.3 u8 1 @1.3\nu5 0 @2\n");
        assert!(f.notes.is_empty());
    }
}
