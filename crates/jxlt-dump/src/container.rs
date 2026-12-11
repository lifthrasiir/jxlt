//! ISOBMFF container boxes.

use crate::trace::{R, Reader, Tok, Val};

pub const SIGNATURE: [u8; 12] = [0, 0, 0, 0x0c, b'J', b'X', b'L', b' ', 0x0d, 0x0a, 0x87, 0x0a];

/// A piece of the codestream: `len` bytes at `cs` in the codestream come
/// from byte `file` of the container.
#[derive(Debug, Clone, Copy)]
pub struct Segment {
    pub cs: u64,
    pub file: u64,
    pub len: u64,
}

/// Dumps the boxes of `r`; returns the concatenated codestream and where
/// its pieces come from.
pub fn dump_container(r: &mut Reader) -> (Vec<u8>, Vec<Segment>) {
    let data = r.data();
    let mut cs = Vec::new();
    let mut segs = Vec::new();
    let mut last_splice = None;
    let mut index = 0;
    while r.remaining() > 0 {
        let start = (r.pos() / 8) as usize;
        let cp = r.checkpoint();
        match one_box(r, data, start, index, &mut cs, &mut segs) {
            Ok(Some(t)) => last_splice = Some(t),
            Ok(None) => {}
            Err(e) => {
                r.rollback(cp);
                r.annot(format!("!error {}", crate::print::quote(e.describe().as_bytes())));
                r.raw_to_limit();
                break;
            }
        }
        index += 1;
    }
    if let Some(t) = last_splice
        && let Tok::Splice { to, .. } = &mut r.toks[t] {
            *to = None;
        }
    (cs, segs)
}

/// Returns the index of the splice token if the box carries codestream.
fn one_box(
    r: &mut Reader,
    data: &[u8],
    start: usize,
    index: usize,
    cs: &mut Vec<u8>,
    segs: &mut Vec<Segment>,
) -> R<Option<usize>> {
    let remain = data.len() - start;
    if remain < 8 {
        r.annot("!truncated \"box header\"");
        r.raw_to_limit();
        return Ok(None);
    }
    let size32 = u32::from_be_bytes(data[start..start + 4].try_into().unwrap()) as u64;
    let ty: [u8; 4] = data[start + 4..start + 8].try_into().unwrap();
    let (header, size) = match size32 {
        0 => (8, remain as u64),
        1 => {
            if remain < 16 {
                return r.invalid("truncated large box header");
            }
            (16, u64::from_be_bytes(data[start + 8..start + 16].try_into().unwrap()))
        }
        s => (8, s),
    };
    if size < header {
        return r.invalid(format!("box size {size} is smaller than its header"));
    }
    let label = format!("box{index}");
    r.begin_labeled("Box", label.clone(), vec![format!("type={}", crate::print::quote(&ty))]);
    let truncated = size > remain as u64;
    let expr = |size: u64| if truncated { Val::Lit(size) } else { Val::Expr(format!("bytes(${label})"), size) };
    r.be(4, "size")?;
    if size32 > 1 {
        set_val(r, expr(size32));
    }
    r.bytes(4, "type")?;
    if size32 == 1 {
        r.be(8, "largesize")?;
        set_val(r, expr(size));
    }
    let payload = if truncated { remain as u64 - header } else { size - header };
    if truncated {
        r.annot(format!("!truncated expected={size} got={remain}"));
    }
    let mut splice = None;
    let mut p = payload;
    match &ty {
        b"jxlp" if p >= 4 => {
            let idx = r.be(4, "index")?;
            r.set_disp(crate::trace::Disp::Hex);
            if idx & 0x8000_0000 != 0 {
                r.note("last");
            }
            p -= 4;
            splice = Some(p);
        }
        b"jxlc" => splice = Some(p),
        _ => {}
    }
    if let Some(n) = splice {
        let off = (r.pos() / 8) as usize;
        let from = cs.len() as u64;
        cs.extend_from_slice(&data[off..off + n as usize]);
        segs.push(Segment { cs: from, file: off as u64, len: n });
        r.push(Tok::Splice { stream: "cs".into(), from, to: Some(cs.len() as u64) });
        let t = r.last_index();
        r.seek(r.pos() + 8 * n);
        r.end();
        return Ok(Some(t));
    }
    if &ty == b"brob" && p >= 4 && !truncated {
        r.bytes(4, "inner_type")?;
        p -= 4;
        let off = (r.pos() / 8) as usize;
        let comp = &data[off..off + p as usize];
        r.raw(8 * p)?;
        match brotli_view(comp) {
            Ok(v) => {
                r.annot(format!("brotli decompressed={}", v.len()));
                r.push(Tok::View { name: "brotli".into(), bytes: v });
            }
            Err(e) => r.annot(format!("!brotli-error {}", crate::print::quote(e.as_bytes()))),
        }
        r.end();
        return Ok(None);
    }
    r.raw(8 * p)?;
    r.end();
    Ok(None)
}

/// Upper bound on a decompressed `brob` payload shown as a view.
const BROTLI_VIEW_LIMIT: u64 = 64 << 20;

fn brotli_view(comp: &[u8]) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let mut out = Vec::new();
    let mut d = brotli_decompressor::Decompressor::new(comp, 4096).take(BROTLI_VIEW_LIMIT + 1);
    d.read_to_end(&mut out).map_err(|e| e.to_string())?;
    if out.len() as u64 > BROTLI_VIEW_LIMIT {
        return Err(format!("more than {BROTLI_VIEW_LIMIT} bytes"));
    }
    Ok(out)
}

fn set_val(r: &mut Reader, v: Val) {
    if let Some(Tok::Field { val, .. }) = r.toks.last_mut() {
        *val = v;
    }
}
