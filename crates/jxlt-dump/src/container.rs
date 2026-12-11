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

/// A box payload that carries codestream bytes.
struct Piece {
    file: u64,
    len: u64,
    /// The `Tok::Splice` of the box.
    tok: usize,
}

/// Codestream assembly state, following libjxl's decode.cc: jxlp parts are
/// used in index order; with ftyp minor version 1 a part that arrives early
/// is buffered until its turn, with version 0 it is an error.
#[derive(Default)]
struct Parts {
    pieces: Vec<Piece>,
    /// Indices into `pieces`, in codestream order.
    order: Vec<usize>,
    /// Early jxlp parts by index (version 1), with their `last` flags.
    waiting: std::collections::BTreeMap<u32, (usize, bool)>,
    next: u32,
    last_seen: bool,
    version: Option<u32>,
    jbrd_seen: bool,
    /// Content size of the first Exif / xml box (for JPEG reconstruction).
    exif: Option<u64>,
    xml: Option<u64>,
}

impl Parts {
    fn take_waiting(&mut self) {
        while let Some((p, last)) = self.waiting.remove(&self.next) {
            self.order.push(p);
            self.next += 1;
            self.last_seen |= last;
        }
    }

    /// Adds a jxlp part; returns a complaint for an annotation.
    fn jxlp(&mut self, piece: usize, index: u32) -> Option<String> {
        let counter = index & 0x7fff_ffff;
        let mut err = None;
        if self.last_seen {
            err = Some("jxlp box after the last jxlp box".to_string());
        } else if counter < self.next || self.waiting.contains_key(&counter) {
            err = Some(format!("jxlp index {counter} is a duplicate"));
        } else if counter > self.next && self.version.unwrap_or(0) < 1 {
            err = Some(format!(
                "jxlp index {counter} is out of order (expected {}); needs ftyp minor version 1",
                self.next
            ));
        }
        if err.is_some() {
            // Keep the bytes in file order so the dump goes on.
            self.order.push(piece);
            return err;
        }
        let last = index & 0x8000_0000 != 0;
        if counter == self.next {
            self.order.push(piece);
            self.next += 1;
            self.last_seen = last;
            self.take_waiting();
        } else {
            self.waiting.insert(counter, (piece, last));
        }
        None
    }
}

/// Dumps the boxes of `r`; returns the concatenated codestream and where
/// its pieces come from.
pub fn dump_container(r: &mut Reader) -> (Vec<u8>, Vec<Segment>) {
    let data = r.data();
    let mut parts = Parts::default();
    let mut index = 0;
    while r.remaining() > 0 {
        let start = (r.pos() / 8) as usize;
        let cp = r.checkpoint();
        if let Err(e) = one_box(r, data, start, index, &mut parts) {
            r.rollback(cp);
            r.annot(format!("!error {}", crate::print::quote(e.describe().as_bytes())));
            r.raw_to_limit();
            break;
        }
        index += 1;
    }
    if parts.pieces.is_empty() {
        r.annot("!error \"no jxlc or jxlp box: the file has no codestream\"");
    }
    if let Some(j) = &mut r.jbrd {
        (j.exif, j.xml) = (parts.exif, parts.xml);
    }
    // Parts still waiting were never reached: a decoder stops at the gap.
    // They go last, so the codestream dump shows them as extra data.
    let stuck: Vec<usize> = parts.waiting.values().map(|&(p, _)| p).collect();
    parts.order.extend(stuck);
    let mut cs = Vec::new();
    let mut segs = Vec::new();
    let n = parts.order.len();
    for (k, &i) in parts.order.iter().enumerate() {
        let p = &parts.pieces[i];
        let from = cs.len() as u64;
        cs.extend_from_slice(&data[p.file as usize..(p.file + p.len) as usize]);
        segs.push(Segment { cs: from, file: p.file, len: p.len });
        if let Tok::Splice { from: f, to, .. } = &mut r.toks[p.tok] {
            *f = from;
            *to = if k + 1 == n { None } else { Some(cs.len() as u64) };
        }
    }
    // Mark the stuck parts (inserted last: it shifts token indices).
    let mut stuck_toks: Vec<(usize, u32)> =
        parts.waiting.iter().map(|(&c, &(i, _))| (parts.pieces[i].tok, c)).collect();
    stuck_toks.sort_unstable_by(|a, b| b.cmp(a));
    for (tok, c) in stuck_toks {
        let m = format!("jxlp index {c} is never reached (index {} is missing)", parts.next);
        r.toks.insert(tok + 1, Tok::Annot(format!("!error {}", crate::print::quote(m.as_bytes()))));
    }
    (cs, segs)
}

/// Returns the index of the splice token if the box carries codestream.
fn one_box(
    r: &mut Reader,
    data: &[u8],
    start: usize,
    index: usize,
    parts: &mut Parts,
) -> R<()> {
    let remain = data.len() - start;
    if remain < 8 {
        if parts.last_seen && parts.waiting.is_empty() {
            r.annot("trailing bytes after the codestream (decoders stop before them)");
        } else {
            r.annot("!truncated \"box header\"");
        }
        r.raw_to_limit();
        return Ok(());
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
    // Box order and content rules of libjxl's decode.cc.
    let complain = |r: &mut Reader, m: &str| r.annot(format!("!error {}", crate::print::quote(m.as_bytes())));
    if index == 1 && &ty != b"ftyp" {
        complain(r, "the second box must be the ftyp box");
    }
    if index != 1 && &ty == b"ftyp" {
        complain(r, "the ftyp box must come second");
    }
    let mut jxlp_index = None;
    let mut splice = None;
    let mut p = payload;
    match &ty {
        b"ftyp" => {
            let body = &data[start + header as usize..start + header as usize + p as usize];
            if p < 12 {
                complain(r, "file type box too small");
            } else if &body[..4] != b"jxl " {
                complain(r, "file type box major brand must be \"jxl \"");
            } else if index == 1 {
                let v = u32::from_be_bytes(body[4..8].try_into().unwrap());
                parts.version = Some(v);
                if v > 1 {
                    complain(r, &format!("unknown file format version {v} (ftyp minor version; known: 0, 1)"));
                }
            }
        }
        b"JXL " if parts.last_seen && parts.waiting.is_empty() => {
            // A decoder stops here: the next file starts.
            r.annot("next stream (decoders stop at its signature)");
            r.raw(8 * p)?;
            r.end();
            r.raw_to_limit();
            return Ok(());
        }
        b"jbrd" => {
            if parts.jbrd_seen {
                complain(r, "multiple JPEG reconstruction boxes not supported");
            } else if !truncated {
                parts.jbrd_seen = true;
                r.jbrd = Some(crate::jbrd::dump(r, p, label.clone(), parts.pieces.iter().map(|q| q.len).sum()));
                r.end();
                return Ok(());
            }
            parts.jbrd_seen = true;
        }
        b"Exif" if !truncated => {
            parts.exif.get_or_insert(p);
        }
        b"xml " if !truncated => {
            parts.xml.get_or_insert(p);
        }
        b"jxlc" => {
            if parts.last_seen {
                complain(r, "there can only be one jxlc box, after no last jxlp box");
            }
            parts.last_seen = true;
            splice = Some(p);
        }
        b"jxlp" if p < 4 => {
            if parts.last_seen {
                complain(r, "jxlp box after the last jxlp box");
            } else {
                complain(r, "jxlp box too small to contain index");
            }
        }
        b"jxlp" => {
            let idx = r.be(4, "index")? as u32;
            r.set_disp(crate::trace::Disp::Hex);
            if idx & 0x8000_0000 != 0 {
                r.note("last");
            }
            jxlp_index = Some(idx);
            p -= 4;
            splice = Some(p);
        }
        _ => {}
    }
    if let Some(n) = splice {
        let off = r.pos() / 8;
        // The range is filled in once the codestream order is known.
        r.push(Tok::Splice { stream: "cs".into(), from: 0, to: None });
        let piece = parts.pieces.len();
        parts.pieces.push(Piece { file: off, len: n, tok: r.last_index() });
        match jxlp_index {
            Some(idx) => {
                if let Some(e) = parts.jxlp(piece, idx) {
                    r.annot(format!("!error {}", crate::print::quote(e.as_bytes())));
                }
            }
            None => parts.order.push(piece),
        }
        r.seek(r.pos() + 8 * n);
        r.end();
        return Ok(());
    }
    if &ty == b"brob" && p < 4 && !truncated {
        // box_content_decoder.cc reads the inner type as part of the header.
        r.annot("!brob-error \"box shorter than its inner type\"".to_string());
    }
    if &ty == b"brob" && p >= 4 && !truncated {
        let inner = r.bytes(4, "inner_type")?;
        p -= 4;
        let off = (r.pos() / 8) as usize;
        let comp = &data[off..off + p as usize];
        r.raw(8 * p)?;
        match brotli_view(comp) {
            Ok(v) => {
                match inner.as_slice() {
                    b"Exif" => _ = parts.exif.get_or_insert(v.len() as u64),
                    b"xml " => _ = parts.xml.get_or_insert(v.len() as u64),
                    _ => {}
                }
                r.annot(format!("brotli decompressed={}", v.len()));
                r.push(Tok::View { name: "brotli".into(), bytes: v });
            }
            Err(e) => r.annot(format!("!brotli-error {}", crate::print::quote(e.as_bytes()))),
        }
        r.end();
        return Ok(());
    }
    r.raw(8 * p)?;
    r.end();
    Ok(())
}

/// Upper bound on a decompressed `brob` payload shown as a view.
const BROTLI_VIEW_LIMIT: u64 = 64 << 20;

fn brotli_view(comp: &[u8]) -> Result<Vec<u8>, String> {
    use std::io::{Read, Write};
    let mut out = Vec::new();
    let mut d = brotli_decompressor::Decompressor::new(comp, 4096).take(BROTLI_VIEW_LIMIT + 1);
    d.read_to_end(&mut out).map_err(|e| e.to_string())?;
    if out.len() as u64 > BROTLI_VIEW_LIMIT {
        return Err(format!("more than {BROTLI_VIEW_LIMIT} bytes"));
    }
    // The reader stops at the end of the brotli stream; libjxl
    // (box_content_decoder.cc) also rejects box bytes left after it, which
    // the writer reports as a short write.
    let mut w = brotli_decompressor::DecompressorWriter::new(std::io::sink(), 4096);
    if w.write_all(comp).is_err() {
        return Err("data after the end of the brotli stream".into());
    }
    Ok(out)
}

fn set_val(r: &mut Reader, v: Val) {
    if let Some(Tok::Field { val, .. }) = r.toks.last_mut() {
        *val = v;
    }
}
