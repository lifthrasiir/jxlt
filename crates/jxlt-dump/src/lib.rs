//! JXLT dumper: a tolerant, tracing JPEG XL parser that prints every bit.

pub mod cms;
pub mod codestream;
pub mod container;
pub mod frame;
pub mod entropy;
pub mod features;
pub mod headers;
pub mod icc;
pub mod jbrd;
pub mod fmt;
pub mod lint;
pub mod live;
pub mod modular;
pub mod print;
pub mod quant;
pub mod sections;
pub mod trace;
pub mod vardct;

use print::{PosMode, Printer};
use trace::Reader;

pub const PRELUDE: &str = "jxl-2024";

#[derive(Debug, Clone, Default)]
pub struct Options {
    pub pos: PosMode,
    pub no_prelude: bool,
    /// Keep entropy-coded data in the frozen (bit-level) form.
    pub frozen: bool,
    /// See `codestream::Options::collapse`.
    pub collapse: Vec<String>,
}

pub fn dump(data: &[u8], opts: &Options) -> String {
    let tables = if opts.no_prelude { None } else { Some(jxlt_asm::prelude_tables(PRELUDE).expect("bad prelude")) };
    let mut p = Printer::new(tables.as_ref(), opts.pos);
    p.line("%jxlt 1");
    if !opts.no_prelude {
        p.line(&format!("%prelude \"{PRELUDE}\""));
    }
    let cs_opts = codestream::Options { collapse: opts.collapse.clone() };
    if data.starts_with(&container::SIGNATURE) {
        let mut r = Reader::new(data);
        let (cs, segs) = container::dump_container(&mut r);
        let mut cs_toks = None;
        if !cs.is_empty() || r.toks.iter().any(|t| matches!(t, trace::Tok::Splice { .. })) {
            let mut cr = Reader::new(&cs);
            codestream::dump_codestream(&mut cr, &cs_opts);
            if let Some(j) = r.jbrd.take() {
                jbrd::finish(&mut r.toks, &j, cr.jpeg_frame.as_ref(), &cr.toks);
            }
            annotate_file_pos(&mut cr.toks, &segs);
            cs_toks = Some(finish_toks(&cs, cr, opts));
        } else if let Some(j) = r.jbrd.take() {
            jbrd::finish(&mut r.toks, &j, None, &[]);
        }
        p.line("%output file");
        p.open("%stream file");
        p.tokens(data, &r.toks);
        p.close();
        if let Some(toks) = cs_toks {
            p.open("%stream cs");
            p.tokens(&cs, &toks);
            p.close();
        }
    } else if data.starts_with(&[0xff, 0x0a]) {
        let mut r = Reader::new(data);
        codestream::dump_codestream(&mut r, &cs_opts);
        let toks = finish_toks(data, r, opts);
        p.open("%stream cs");
        p.tokens(data, &toks);
        p.close();
    } else {
        let mut r = Reader::new(data);
        r.annot("!error \"not a JPEG XL file\"");
        r.raw_to_limit();
        p.open("%stream file");
        p.tokens(data, &r.toks);
        p.close();
    }
    p.finish()
}

/// Adds `<file=@B>` to the outer blocks of a codestream that lives in a
/// container: top-level bundles, frames and their sections.
fn annotate_file_pos(toks: &mut [trace::Tok], segs: &[container::Segment]) {
    let mut depth = 0;
    for t in toks.iter_mut() {
        match t {
            trace::Tok::Begin { annots, pos, .. } => {
                if depth <= 1 {
                    let byte = *pos / 8;
                    if let Some(s) = segs.iter().find(|s| s.cs <= byte && byte < s.cs + s.len) {
                        let file = (s.file + byte - s.cs) * 8 + *pos % 8;
                        annots.push(format!("file={}", jxlt_asm::fmt_pos(file)));
                    }
                }
                depth += 1;
            }
            trace::Tok::End => depth -= 1,
            _ => {}
        }
    }
}

fn finish_toks(data: &[u8], r: Reader, opts: &Options) -> Vec<trace::Tok> {
    if opts.frozen { r.toks } else { live::liven(data, r.toks, &r.codes) }
}
