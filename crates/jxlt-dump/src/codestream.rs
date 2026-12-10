//! Codestream-level structure: headers, frames, TOC and sections.

use crate::frame::{FrameInfo, TOC_DIST, frame_header, num_toc_entries, section_kind};
use crate::headers::{ImageInfo, custom_transform_data, image_metadata, size_header};
use crate::print::quote;
use crate::trace::{Error, R, Reader, Tok, Val};

pub struct Options {}

fn error_annot(e: &Error) -> String {
    format!("!error {}", quote(e.describe().as_bytes()))
}

/// Runs `f`; on failure rolls back and dumps everything up to the limit raw.
fn attempt<T>(r: &mut Reader, f: impl FnOnce(&mut Reader) -> R<T>) -> Option<T> {
    let cp = r.checkpoint();
    match f(r) {
        Ok(v) => Some(v),
        Err(e) => {
            r.rollback(cp);
            r.annot(error_annot(&e));
            r.raw_to_limit();
            None
        }
    }
}

pub fn dump_codestream(r: &mut Reader, _opts: &Options) {
    let d = r.data();
    if d.len() < 2 || d[0] != 0xff || d[1] != 0x0a {
        r.annot("!error \"missing codestream signature\"");
        r.raw_to_limit();
        return;
    }
    r.bytes(2, "signature").unwrap();
    let mut info = ImageInfo::default();
    let Some(size) = attempt(r, size_header) else { return };
    (info.xsize, info.ysize) = size;
    if attempt(r, |r| image_metadata(r, &mut info)).is_none() {
        return;
    }
    let xyb = info.xyb_encoded;
    if attempt(r, |r| custom_transform_data(r, xyb)).is_none() {
        return;
    }
    if info.want_icc {
        r.annot("!unparsed \"ICC profile decoding is not implemented yet\"");
        r.raw_to_limit();
        return;
    }
    if attempt(r, |r| r.align()).is_none() {
        return;
    }
    let mut index = 0;
    let mut preview_pending = info.have_preview;
    loop {
        if r.remaining() == 0 {
            r.annot("!truncated \"no last frame\"");
            return;
        }
        let is_preview = std::mem::take(&mut preview_pending);
        let cp = r.checkpoint();
        match frame(r, &info, is_preview, index) {
            Ok(FrameEnd::Last) if !is_preview => break,
            Ok(FrameEnd::Last | FrameEnd::More) => {}
            Ok(FrameEnd::Truncated) => return,
            Err(e) => {
                r.rollback(cp);
                r.annot(error_annot(&e));
                r.raw_to_limit();
                return;
            }
        }
        index += 1;
    }
    if r.remaining() > 0 {
        r.annot("!trailing-data");
        r.raw_to_limit();
    }
}

enum FrameEnd {
    Last,
    More,
    Truncated,
}

fn frame(r: &mut Reader, info: &ImageInfo, is_preview: bool, index: usize) -> R<FrameEnd> {
    r.begin("Frame");
    if is_preview {
        r.note("preview");
    }
    let f = frame_header(r, info, is_preview)?;
    let n = num_toc_entries(&f);
    if n > 65536 {
        return r.invalid(format!("too many TOC entries ({n})"));
    }
    r.begin("TOC");
    if r.bool("permuted")? {
        return r.invalid("TOC permutation is not implemented yet");
    }
    r.align()?;
    let mut entries = Vec::with_capacity(n as usize);
    for _ in 0..n {
        let s = r.u32(TOC_DIST, "entry")?;
        entries.push((r.last_index(), s as u64));
    }
    r.align()?;
    r.end();
    let mut end = FrameEnd::More;
    for (i, &(tok, size)) in entries.iter().enumerate() {
        let label = format!("f{index}s{i}");
        let kind = section_kind(&f, i as u64);
        let (name, annots) = match kind.split_once(' ') {
            Some((n, a)) => (n.to_string(), vec![a.trim_start_matches('<').trim_end_matches('>').to_string()]),
            None => (kind.clone(), vec![]),
        };
        let avail = r.remaining();
        r.begin_labeled(&name, label.clone(), annots);
        if 8 * size > avail {
            r.annot(format!("!truncated expected={size} got={}", avail / 8));
            r.raw(avail)?;
            r.end();
            end = FrameEnd::Truncated;
            break;
        }
        section(r, &f, i as u64, size)?;
        r.end();
        if let Tok::Field { val, .. } = &mut r.toks[tok] {
            *val = Val::Expr(format!("bytes(${label})"), size);
        }
    }
    r.end();
    if matches!(end, FrameEnd::Truncated) {
        return Ok(end);
    }
    Ok(if f.is_last { FrameEnd::Last } else { FrameEnd::More })
}

fn section(r: &mut Reader, _f: &FrameInfo, _logical: u64, size: u64) -> R<()> {
    r.raw(8 * size)
}
