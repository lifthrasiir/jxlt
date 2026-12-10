//! JXLT dumper: a tolerant, tracing JPEG XL parser that prints every bit.

pub mod codestream;
pub mod container;
pub mod frame;
pub mod entropy;
pub mod features;
pub mod headers;
pub mod modular;
pub mod print;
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
}

pub fn dump(data: &[u8], opts: &Options) -> String {
    let tables = if opts.no_prelude { None } else { Some(jxlt_asm::prelude_tables(PRELUDE).expect("bad prelude")) };
    let mut p = Printer::new(tables.as_ref(), opts.pos);
    p.line("%jxlt 1");
    if !opts.no_prelude {
        p.line(&format!("%prelude \"{PRELUDE}\""));
    }
    let cs_opts = codestream::Options {};
    if data.starts_with(&container::SIGNATURE) {
        let mut r = Reader::new(data);
        let cs = container::dump_container(&mut r);
        p.line("%output file");
        p.open("%stream file");
        p.tokens(data, &r.toks);
        p.close();
        if !cs.is_empty() || r.toks.iter().any(|t| matches!(t, trace::Tok::Splice { .. })) {
            let mut cr = Reader::new(&cs);
            codestream::dump_codestream(&mut cr, &cs_opts);
            p.open("%stream cs");
            p.tokens(&cs, &cr.toks);
            p.close();
        }
    } else if data.starts_with(&[0xff, 0x0a]) {
        let mut r = Reader::new(data);
        codestream::dump_codestream(&mut r, &cs_opts);
        p.open("%stream cs");
        p.tokens(data, &r.toks);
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
