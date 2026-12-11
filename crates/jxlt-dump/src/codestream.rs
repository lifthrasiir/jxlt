//! Codestream-level structure: headers, frames, TOC and sections.

use crate::sections::{FrameState, section};
use crate::frame::{TOC_DIST, frame_header, num_toc_entries, section_kind};
use crate::headers::{ImageInfo, custom_transform_data, image_metadata, size_header};
use crate::entropy::{Code, Stream, permutation};
use crate::print::quote;
use crate::trace::{Error, R, Reader, Tok, Val};

pub struct Options {
    /// Sections to print as raw bytes only: kind names (`PassGroup`, …),
    /// labels (`f0s3`) or `all`.
    pub collapse: Vec<String>,
}

impl Options {
    fn collapses(&self, name: &str, label: &str) -> bool {
        self.collapse.iter().any(|c| c == "all" || c == name || c == label)
    }
}

fn error_annot(e: &Error) -> String {
    match e {
        Error::Unsupported { .. } => format!("unsupported {}", quote(e.describe().as_bytes())),
        _ => format!("!error {}", quote(e.describe().as_bytes())),
    }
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

pub fn dump_codestream(r: &mut Reader, opts: &Options) {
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
    if info.want_icc && attempt(r, icc).is_none() {
        return;
    }
    if attempt(r, |r| r.align()).is_none() {
        return;
    }
    let mut index = 0;
    let mut preview_pending = info.have_preview;
    let mut refs = [None; 4];
    // Sizes of the LF frames decoded, by dc_level - 1 (libjxl's `dc_frames`).
    let mut dc_frames: [Option<(u64, u64)>; 4] = [None; 4];
    loop {
        if r.remaining() == 0 {
            r.annot("!truncated \"no last frame\"");
            return;
        }
        let is_preview = std::mem::take(&mut preview_pending);
        let cp = r.checkpoint();
        match frame(r, &info, is_preview, index, opts, &mut refs, &mut dc_frames) {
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

fn frame(
    r: &mut Reader,
    info: &ImageInfo,
    is_preview: bool,
    index: usize,
    opts: &Options,
    refs: &mut [Option<crate::sections::RefFrame>; 4],
    dc_frames: &mut [Option<(u64, u64)>; 4],
) -> R<FrameEnd> {
    r.begin("Frame");
    if is_preview {
        r.note("preview");
    }
    let f = frame_header(r, info, is_preview)?;
    for e in frame_state_errors(info, &f, refs, dc_frames) {
        r.annot(format!("!error {}", crate::print::quote(e.as_bytes())));
    }
    let n = num_toc_entries(&f);
    if n > 65536 {
        return r.invalid(format!("too many TOC entries ({n})"));
    }
    r.begin("TOC");
    let mut logical_of: Vec<u64> = (0..n).collect();
    if r.bool("permuted")? {
        let code = Code::parse(r, 8)?;
        let mut s = Stream::begin(&code, r)?;
        let perm = permutation(r, &mut s, n as u32, 0)?;
        s.finish(r)?;
        for (logical, &physical) in perm.iter().enumerate() {
            logical_of[physical as usize] = logical as u64;
        }
    }
    r.align()?;
    let mut entries = Vec::with_capacity(n as usize);
    for _ in 0..n {
        let s = r.u32(TOC_DIST, "entry")?;
        entries.push((r.last_index(), s as u64));
    }
    r.align()?;
    r.end();
    // Physical layout of the sections.
    let start = r.pos();
    let limit = r.limit();
    let mut offsets = Vec::with_capacity(n as usize);
    let mut p = start;
    for &(_, size) in &entries {
        offsets.push(p);
        p = p.saturating_add(8 * size);
    }
    let frame_end = p.min(limit);
    let truncated = p > limit;
    let mut phys_of = vec![0usize; n as usize];
    for (phys, &l) in logical_of.iter().enumerate() {
        phys_of[l as usize] = phys;
    }
    // Parse in logical order, collecting each section's tokens.
    let mut st = FrameState::new(info, &f, *refs);
    let mut parsed: Vec<Option<Vec<Tok>>> = vec![None; n as usize];
    for (l, &phys) in phys_of.iter().enumerate() {
        let (s, size) = (offsets[phys], entries[phys].1);
        if s > limit || (s == limit && size > 0) {
            continue;
        }
        let e = s.saturating_add(8 * size);
        r.seek(s);
        let old = r.set_limit(e.min(limit));
        let cp = r.checkpoint();
        if e > limit {
            r.annot(format!("!truncated expected={size} got={}", (limit - s) / 8));
            r.raw_to_limit();
            if l == 0 {
                st.lf_global_failed = true;
            }
        } else {
            match section(r, &mut st, l as u64) {
                Ok(()) => section_tail(r),
                Err(e) => {
                    r.rollback(cp);
                    r.annot(error_annot(&e));
                    r.raw_to_limit();
                    if l == 0 {
                        st.lf_global_failed = true;
                    }
                }
            }
        }
        parsed[phys] = Some(r.take_since(cp));
        r.set_limit(old);
    }
    if !is_preview && r.jpeg_frame.is_none() {
        r.jpeg_frame = Some(crate::jbrd::frame_facts(info, &f, &st));
    }
    // Print in physical order.
    for (i, &(tok, size)) in entries.iter().enumerate() {
        let label = format!("f{index}s{i}");
        let logical = logical_of[i];
        let kind = section_kind(&f, logical);
        let (name, mut annots) = match kind.split_once(' ') {
            Some((n, a)) => (n.to_string(), vec![a.trim_start_matches('<').trim_end_matches('>').to_string()]),
            None => (kind.clone(), vec![]),
        };
        if logical != i as u64 {
            annots.push(format!("logical={logical}"));
        }
        r.seek(offsets[i].min(limit));
        let collapse = opts.collapses(&name, &label) && offsets[i] + 8 * size <= limit;
        r.begin_labeled(&name, label.clone(), annots);
        match parsed[i].take() {
            Some(_) if collapse => {
                r.annot("collapsed");
                r.push(Tok::Raw { pos: offsets[i], nbits: 8 * size });
            }
            Some(t) => r.toks.extend(t),
            None => r.annot("!missing"),
        }
        r.end();
        if offsets[i] + 8 * size <= limit
            && let Tok::Field { val, .. } = &mut r.toks[tok] {
                *val = Val::Expr(format!("bytes(${label})"), size);
            }
    }
    r.end();
    r.seek(frame_end);
    // The preview is decoded on its own and saves nothing.
    if f.can_be_referenced && !is_preview {
        // A frame saved before the color transform keeps its own size;
        // otherwise it is saved after blending, at the image size.
        let (xsize, ysize) =
            if f.save_before_ct { (f.xsize_upsampled, f.ysize_upsampled) } else { (info.xsize, info.ysize) };
        let (x0, y0) = if f.save_before_ct { (f.x0, f.y0) } else { (0, 0) };
        refs[f.save_as_reference as usize] =
            Some(crate::sections::RefFrame { xsize, ysize, before_ct: f.save_before_ct, x0, y0 });
    }
    if f.frame_type == 1 && !is_preview {
        dc_frames[f.dc_level as usize - 1] = Some((f.xsize_upsampled, f.ysize_upsampled));
    }
    if truncated {
        return Ok(FrameEnd::Truncated);
    }
    Ok(if f.is_last { FrameEnd::Last } else { FrameEnd::More })
}

/// Checks that need earlier frames (libjxl: passes_state.cc for DC frames,
/// stage_blending.cc for backgrounds; the latter only when coalescing,
/// which is the decoder's default).
fn frame_state_errors(
    info: &ImageInfo,
    f: &crate::frame::FrameInfo,
    refs: &[Option<crate::sections::RefFrame>; 4],
    dc_frames: &[Option<(u64, u64)>; 4],
) -> Vec<String> {
    let mut errs = Vec::new();
    if f.flags & crate::frame::FLAG_USE_DC_FRAME != 0 {
        if f.dc_level >= 4 {
            errs.push(format!("invalid DC level for kUseDcFrame: {}", f.dc_level));
        } else if let Some((w, h)) = dc_frames[f.dc_level as usize] {
            // dec_group.cc: every channel's block grid must lie inside the
            // stored LF image (all planes at its full size).
            const HS: [u32; 4] = [0, 1, 1, 0];
            const VS: [u32; 4] = [0, 1, 0, 1];
            let (xb, yb) = (f.xsize_blocks, f.ysize_blocks);
            let fits = f.chroma_modes.iter().all(|&m| xb >> HS[m as usize] <= w && yb >> VS[m as usize] <= h);
            if !f.modular && !fits {
                errs.push(format!(
                    "Frame dimensions are too big for the image: {xb}x{yb} blocks, LF frame {w}x{h}"
                ));
            }
        } else {
            errs.push(format!(
                "kUseDcFrame specified for dc_level {}, but no frame was decoded with level {}",
                f.dc_level,
                f.dc_level + 1
            ));
        }
    }
    if f.needs_blending && (f.frame_type == 0 || f.frame_type == 3) {
        let bg = |s: u32| refs[s as usize].filter(|r| r.xsize > 0 && r.ysize > 0);
        if let Some(b) = bg(f.blend_sources[0])
            && b.before_ct
        {
            errs.push(format!(
                "trying to blend onto reference {} saved before the color transform (when coalescing)",
                f.blend_sources[0]
            ));
        } else {
            for &s in &f.blend_sources {
                if let Some(b) = bg(s)
                    && (b.xsize < info.xsize || b.ysize < info.ysize || b.x0 != 0 || b.y0 != 0)
                {
                    errs.push(format!(
                        "trying to use a {}x{} crop (reference {s}) as a background (when coalescing)",
                        b.xsize, b.ysize
                    ));
                    break;
                }
            }
        }
    }
    errs
}

/// Accounts for bits left in a section after a successful parse.
fn section_tail(r: &mut Reader) {
    let rem = r.remaining();
    if rem == 0 {
        return;
    }
    let pos = r.pos();
    let zero = (pos..pos + rem).all(|q| !r.peek_bit(q));
    if rem < 8 && zero && (pos + rem).is_multiple_of(8) {
        r.align().unwrap();
    } else {
        // Decoders ignore what follows a section's content; libjxl's encoder
        // pads some sections with zero bytes. Only nonzero leftovers are
        // anomalies.
        if zero {
            r.annot(format!("padding bits={rem}"));
        } else {
            r.annot(format!("!section-tail bits={rem}"));
        }
        r.raw_to_limit();
    }
}

fn icc_byte_kind1(b: u8) -> u32 {
    match b {
        b'a'..=b'z' | b'A'..=b'Z' => 0,
        b'0'..=b'9' | b'.' | b',' => 1,
        0 => 2,
        1 => 3,
        2..=15 => 4,
        255 => 6,
        241..=254 => 5,
        _ => 7,
    }
}

fn icc_byte_kind2(b: u8) -> u32 {
    match b {
        b'a'..=b'z' | b'A'..=b'Z' => 0,
        b'0'..=b'9' | b'.' | b',' => 1,
        0..=15 => 2,
        241..=255 => 3,
        _ => 4,
    }
}

fn icc(r: &mut Reader) -> R<()> {
    let begin = r.toks.len();
    r.begin("ICC");
    // libjxl counts the bits from enc_size on for its decode-rate check.
    let base = r.pos();
    let enc_size = r.u64("enc_size")?;
    if enc_size > 1 << 28 {
        return r.invalid("encoded ICC profile too large");
    }
    let code = Code::parse(r, 41)?;
    let mut s = Stream::begin(&code, r)?;
    let mut bytes: Vec<u8> = Vec::with_capacity(enc_size as usize);
    // Problems libjxl finds after the entropy decoding are flagged without
    // stopping the dump.
    let mut problem: Option<String> = None;
    for i in 0..enc_size as usize {
        if i == 20 && crate::icc::needs_preamble_check(enc_size) && problem.is_none() {
            problem = crate::icc::check_preamble(&bytes, enc_size).err();
        }
        if i > 0 && i & 0xffff == 0 && problem.is_none() {
            let used_bytes = (r.pos() - base) as f32 / 8.0;
            if i as f32 > used_bytes * 256.0 {
                problem = Some(format!("Corrupted stream ({i} bytes from {used_bytes} encoded bytes)"));
            }
        }
        let ctx = if i <= 128 {
            0
        } else {
            1 + icc_byte_kind1(bytes[i - 1]) + 8 * icc_byte_kind2(bytes[i - 2])
        };
        let v = s.read(r, ctx)?;
        bytes.push(v as u8);
    }
    s.finish(r)?;
    if problem.is_none() {
        match crate::icc::unpredict(&bytes) {
            Ok(p) if p.is_empty() => problem = Some("Empty ICC".into()),
            Ok(p) => {
                if let Some(Tok::Begin { annots, .. }) = r.toks.get_mut(begin) {
                    annots.push(format!("profile={} bytes", p.len()));
                }
            }
            Err(e) => problem = Some(e),
        }
    }
    r.push(Tok::View { name: "icc_stream".into(), bytes });
    if let Some(e) = problem {
        r.annot(format!("!error {}", crate::print::quote(format!("ICC: {e}").as_bytes())));
    }
    r.end();
    Ok(())
}
