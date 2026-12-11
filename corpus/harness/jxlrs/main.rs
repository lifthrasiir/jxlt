//! Decodes a JPEG XL file with jxl-rs in several ways and prints a verdict,
//! in the format of `jxl_decode.c` (the libjxl harness):
//!
//!   jxl_rs_decode FILE
//!
//! The verdict, the first line on stdout, comes from the main pass:
//!   ok WxH frames=N hash=XXXXXXXXXXXXXXXX
//!   error <stage>          (header, truncated, decode, panic)
//! The hash is FNV-1a over every visible frame (color as RGBA and each extra
//! channel, 16-bit samples quantized from f32); it is meant for comparing runs
//! of the same build only, and is unrelated to the other harnesses' hashes.
//! The main pass allows Level 10 limits when the file declares them with a
//! `jxll` box, as libjxl does.
//!
//! Further passes only exist to reach more decoder code; their outcomes are
//! printed on later lines as `# pass N: VERDICT`:
//!   1: byte-by-byte feeding, flushing partially decoded frames (output
//!      buffers from the start, so LF frames render too), 8-bit RGB, preview
//!      frame decoded
//!   2: feeding in chunks, flushing, several threads, cropped and 2x
//!      downsampled rendering, 16-bit BGRA, progressive status queries
//!   3: auxiliary boxes (all types requested, Brotli boxes decompressed)
//!   4: Level 5 limits, f16 output, premultiplied alpha, codestream
//!      orientation, desired intensity target, high precision, spot colours
//!      not rendered
//!   5: big-endian 12-bit samples, interleaved alpha, CMYK when there is a
//!      Black channel, unpremultiplied alpha, 8x downsampling
//!   6: a custom output format through a pixel transform, odd row strides
//!   7: scan frames only, then seek to each visible frame, last first
//! Passes 4 and up only change output options (and 7 the order of decoding).

use std::panic::{AssertUnwindSafe, catch_unwind};

use jxl::api::{
    AlphaMode, Endianness, Event, ExtraChannel, JxlAuxBoxType, JxlBytesNeeded, JxlColorType,
    JxlDataFormat, JxlDecoder, JxlDecoderOptions, JxlOutputBuffer, JxlParallelRunner,
    JxlParallelRunnerFun, JxlPixelFormat, JxlProgressiveStatus, ProfileLevel,
};
use jxl::image::Rect;

const MAX_PIXELS: u64 = 1 << 26;
const SAMPLE_LIMIT: usize = 1 << 30;

fn fnv(h: &mut u64, bytes: &[u8]) {
    for &b in bytes {
        *h = (*h ^ b as u64).wrapping_mul(0x100000001b3);
    }
}

struct ThreadRunner(usize);

impl JxlParallelRunner for ThreadRunner {
    fn run(&mut self, num: usize, fun: &JxlParallelRunnerFun<'_>) -> jxl::error::Result<()> {
        let next = std::sync::atomic::AtomicUsize::new(0);
        let error = std::sync::Mutex::new(None);
        std::thread::scope(|s| {
            for _ in 0..self.0.min(num) {
                s.spawn(|| {
                    loop {
                        if error.lock().unwrap().is_some() {
                            break;
                        }
                        let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                        if i >= num {
                            break;
                        }
                        if let Err(e) = fun(i) {
                            error.lock().unwrap().get_or_insert(e);
                            break;
                        }
                    }
                });
            }
        });
        match error.into_inner().unwrap() {
            Some(e) => Err(e),
            None => Ok(()),
        }
    }

    fn num_threads(&self) -> usize {
        self.0
    }
}

#[derive(Default, Clone, Copy)]
struct Mode {
    /// Feed this many bytes at a time (0: everything at once).
    chunk: usize,
    /// Flush partially decoded frames between feeds.
    flush: bool,
    /// Pass output buffers from BasicInfo on, not only from the first frame
    /// header (LF frames are rendered into them while they load).
    early_buffers: bool,
    threads: usize,
    crop: bool,
    downsample: u8,
    boxes: bool,
    preview: bool,
    level5: bool,
    /// 0: RGBA f32 + f32 extra channels; 1: RGB u8, no extra channels;
    /// 2: BGRA u16, u16 extra channels; 3: f16 (gray or RGB) + f16 extra
    /// channels; 4: big-endian 12-bit gray/gray-alpha or CMYK; 5: custom.
    format: u8,
    options: u8,
    seek: bool,
}

enum Verdict {
    Ok { w: usize, h: usize, frames: usize, hash: u64 },
    Error(&'static str),
}

impl std::fmt::Display for Verdict {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Verdict::Ok { w, h, frames, hash } => write!(f, "ok {w}x{h} frames={frames} hash={hash:016x}"),
            Verdict::Error(s) => write!(f, "error {s}"),
        }
    }
}

fn options(m: Mode) -> JxlDecoderOptions {
    let mut o = JxlDecoderOptions::default();
    o.sample_limit = Some(SAMPLE_LIMIT);
    o.max_profile_level = if m.level5 { ProfileLevel::Main5 } else { ProfileLevel::Main10 };
    o.skip_preview = !m.preview;
    if m.boxes {
        o.request_aux_boxes = vec![
            JxlAuxBoxType::EXIF,
            JxlAuxBoxType::XMP,
            JxlAuxBoxType::JUMBF,
            JxlAuxBoxType::JPEG_RECONSTRUCTION_DATA,
            JxlAuxBoxType::HDR_GAIN_MAP,
        ];
    }
    match m.options {
        1 => {
            o.alpha_mode = AlphaMode::Premultiplied;
            o.adjust_orientation = false;
            o.desired_intensity_target = Some(80.0);
            o.high_precision = true;
            o.render_spot_colors = false;
        }
        2 => o.alpha_mode = AlphaMode::Unpremultiplied,
        _ => {}
    }
    o
}

fn data_format(m: Mode, bits: u32) -> JxlDataFormat {
    match m.format {
        0 => JxlDataFormat::f32(),
        1 => JxlDataFormat::U8 { bit_depth: 8 },
        2 => JxlDataFormat::U16 { endianness: Endianness::native(), bit_depth: 16 },
        3 => JxlDataFormat::F16 { endianness: Endianness::native() },
        4 => JxlDataFormat::U16 { endianness: Endianness::BigEndian, bit_depth: 12 },
        _ => JxlDataFormat::Custom { bytes_per_pixel: if bits > 8 { 6 } else { 3 } },
    }
}

/// Chooses the output pixel format right after BasicInfo.
fn set_format(dec: &mut JxlDecoder, m: Mode) -> jxl::error::Result<()> {
    let info = dec.basic_info().unwrap().clone();
    let _ = (dec.embedded_color_profile(), dec.output_color_profile());
    if let Some(p) = dec.embedded_color_profile() {
        let _ = (p.channels(), p.is_cmyk(), p.can_output_to(), p.transfer_function());
        let _ = p.try_as_icc(info.tone_mapping.intensity_target);
    }
    let cur = dec.current_pixel_format().unwrap().clone();
    let gray = cur.color_type.is_grayscale();
    let alpha = info.extra_channels.iter().position(|e| e.ec_type == ExtraChannel::Alpha);
    let black = info.extra_channels.iter().any(|e| e.ec_type == ExtraChannel::Black);
    let bits = info.bit_depth.bits_per_sample();
    let fmt = data_format(m, bits);
    let color_type = match m.format {
        0 => {
            if gray {
                JxlColorType::GrayscaleAlpha
            } else {
                JxlColorType::Rgba
            }
        }
        1 => {
            if gray {
                JxlColorType::Grayscale
            } else {
                JxlColorType::Rgb
            }
        }
        2 => {
            if gray {
                JxlColorType::GrayscaleAlpha
            } else {
                JxlColorType::Bgra
            }
        }
        3 => cur.color_type,
        4 if black && !gray => JxlColorType::Cmyk,
        4 => match (gray, alpha.is_some()) {
            (true, true) => JxlColorType::GrayscaleAlpha,
            (true, false) => JxlColorType::Grayscale,
            (false, true) => JxlColorType::Rgba,
            (false, false) => JxlColorType::Rgb,
        },
        _ => {
            if gray {
                JxlColorType::Grayscale
            } else if alpha.is_some() {
                JxlColorType::Bgra
            } else {
                JxlColorType::Bgr
            }
        }
    };
    let ec = (0..info.extra_channels.len())
        .map(|i| match m.format {
            1 => None,
            4 if Some(i) == alpha && color_type.has_alpha() => None,
            _ => Some(data_format(m, bits)),
        })
        .collect();
    let pf = JxlPixelFormat { color_type, color_data_format: Some(fmt), extra_channel_format: ec };
    if dec.set_pixel_format(pf.clone()).is_err() {
        dec.set_pixel_format(JxlPixelFormat { color_type: cur.color_type, ..pf })?;
    }
    let _ = dec.output_color_profile().map(|p| p.try_as_icc(255.0));
    Ok(())
}

/// Output buffers for the current frame: colour first, then each extra
/// channel that has a format.
struct Outputs {
    bufs: Vec<(Vec<u8>, usize, usize)>,
}

const STRIDE_PAD: usize = 7;

impl Outputs {
    /// Buffers for the current frame.
    fn new(dec: &JxlDecoder, m: Mode) -> Outputs {
        let fh = dec.frame_header().unwrap();
        let _ = (&fh.name, fh.duration);
        Outputs::sized(dec, m, fh.size)
    }

    fn sized(dec: &JxlDecoder, m: Mode, (w, h): (usize, usize)) -> Outputs {
        let pf = dec.current_pixel_format().unwrap();
        let mut bufs = Vec::new();
        let pad = if m.format == 5 { STRIDE_PAD } else { 0 };
        if let Some(f) = pf.color_data_format {
            let row = w * f.bytes_per_pixel(pf.color_type);
            bufs.push((vec![0u8; (row + pad) * h.max(1)], row, h));
        }
        for f in pf.extra_channel_format.iter().flatten() {
            let row = w * f.bytes_per_sample();
            bufs.push((vec![0u8; (row + pad) * h.max(1)], row, h));
        }
        Outputs { bufs }
    }

    fn views<'a>(&'a mut self, m: Mode, transform: &'a jxl::api::JxlOutputTransform<'a>) -> Vec<JxlOutputBuffer<'a>> {
        let pad = if m.format == 5 { STRIDE_PAD } else { 0 };
        self.bufs
            .iter_mut()
            .filter(|(_, row, h)| *row > 0 && *h > 0)
            .map(|(b, row, h)| {
                let ob = JxlOutputBuffer::new_with_stride(b, *h, *row, *row + pad);
                if m.format == 5 { ob.with_transform(transform) } else { ob }
            })
            .collect()
    }

    fn hash(&self, h: &mut u64, m: Mode) {
        for (b, _, _) in &self.bufs {
            if m.format == 0 {
                for c in b.chunks_exact(4) {
                    let v = f32::from_ne_bytes(c.try_into().unwrap());
                    let s = (v.clamp(0.0, 1.0) * 65535.0 + 0.5) as u16;
                    fnv(h, &s.to_le_bytes());
                }
            } else {
                fnv(h, b);
            }
        }
    }
}

fn custom_transform(_x: usize, _y: usize, src: &[&[f32]], dst: &mut [u8]) {
    let n = src.first().map_or(0, |s| s.len());
    if n == 0 {
        return;
    }
    let bpp = dst.len() / n;
    for i in 0..n {
        for (c, s) in src.iter().enumerate() {
            let v = (s[i].clamp(0.0, 1.0) * 255.0) as u8;
            let k = i * bpp + c % bpp.max(1);
            if k < dst.len() {
                dst[k] = dst[k].wrapping_add(v);
            }
        }
    }
}

fn query_progress(dec: &JxlDecoder) {
    let _ = dec.frame_progressive_status();
    for s in [JxlProgressiveStatus::Pass8x, JxlProgressiveStatus::Pass2x, JxlProgressiveStatus::Pass1x] {
        match dec.bytes_needed_for_status(s) {
            JxlBytesNeeded::Exact(n) | JxlBytesNeeded::LowerBound(n) => {
                let _ = n;
            }
            JxlBytesNeeded::Unknown => {}
        }
    }
}

fn run(data: &[u8], m: Mode) -> Verdict {
    if m.seek {
        return run_seek(data, m);
    }
    let mut dec = JxlDecoder::new(options(m));
    let mut runner = ThreadRunner(m.threads.max(1));
    let transform: &jxl::api::JxlOutputTransform = &custom_transform;
    let chunk = if m.chunk == 0 { data.len().max(1) } else { m.chunk };
    // Flushes are spread over at most 32 points of the input.
    let flush_every = (data.len() / chunk / 32).max(1);
    let mut feeds = 0usize;

    let mut end = chunk.min(data.len());
    let mut pos = 0usize;
    let mut info: Option<(usize, usize)> = None;
    let mut out: Option<Outputs> = None;
    let mut frames = 0usize;
    let mut hash = 0xcbf29ce484222325u64;
    let mut closed = false;
    loop {
        let mut input = &data[pos..end];
        let avail = input.len();
        let mut views = out.as_mut().map(|o| o.views(m, transform));
        let r = dec.process(
            &mut input,
            views.as_deref_mut(),
            if m.threads > 1 { Some(&mut runner) } else { None },
        );
        let consumed = avail - input.len();
        pos += consumed;
        let ev = match r {
            Ok(ev) => ev,
            Err(e) => {
                eprintln!("process: {e}");
                return Verdict::Error(if info.is_some() { "decode" } else { "header" });
            }
        };
        match ev {
            Event::BasicInfo => {
                let bi = dec.basic_info().unwrap();
                let size = bi.size;
                if size.0 as u64 * size.1 as u64 > MAX_PIXELS {
                    return Verdict::Error("too-large-for-harness");
                }
                let _ = (&bi.animation, bi.preview_size, bi.orientation, bi.uses_original_profile);
                if m.downsample > 0 && dec.set_downsample_factor(m.downsample).is_err() {
                    return Verdict::Error("api-downsample");
                }
                if m.crop {
                    let (w, h) = size;
                    let a = (1usize << m.downsample) - 1;
                    let region = Rect {
                        origin: ((w / 4) & !a, (h / 4) & !a),
                        size: ((w / 2).max(1), (h / 2).max(1)),
                    };
                    if let Err(e) = dec.set_crop_region(Some(region)) {
                        eprintln!("crop: {e}");
                    }
                }
                if let Err(e) = set_format(&mut dec, m) {
                    eprintln!("set_pixel_format: {e}");
                    return Verdict::Error("api-format");
                }
                info = Some(size);
                if m.early_buffers {
                    out = Some(Outputs::sized(&dec, m, dec.basic_info().unwrap().size));
                }
            }
            Event::FrameHeader => {
                if m.chunk != 0 {
                    query_progress(&dec);
                }
                out = Some(Outputs::new(&dec, m));
            }
            Event::FrameComplete { .. } => {
                frames += 1;
                if let Some(o) = out.take() {
                    o.hash(&mut hash, m);
                }
            }
            Event::Complete => break,
            Event::NeedMoreInput { .. } => {
                if end >= data.len() && consumed == 0 {
                    if m.boxes && !closed {
                        // Boxes were requested: the decoder waits for the end
                        // of the file.
                        dec.close_input();
                        closed = true;
                        continue;
                    }
                    if m.flush
                        && let Some(o) = out.as_mut()
                    {
                        let mut v = o.views(m, transform);
                        let _ = dec.flush_pixels(&mut v, None);
                    }
                    eprintln!("truncated at {pos}/{}", data.len());
                    return Verdict::Error("truncated");
                }
                feeds += 1;
                if m.flush
                    && feeds % flush_every == 0
                    && let Some(o) = out.as_mut()
                {
                    let mut v = o.views(m, transform);
                    if let Err(e) = dec.flush_pixels(&mut v, if m.threads > 1 { Some(&mut runner) } else { None }) {
                        eprintln!("flush: {e}");
                        return Verdict::Error("decode");
                    }
                    query_progress(&dec);
                }
                end = (end.max(pos) + chunk).min(data.len());
            }
        }
    }
    let Some((w, h)) = info else {
        return Verdict::Error("header");
    };
    let _ = (dec.file_length(), dec.scanned_frames().len());
    if m.boxes {
        for t in [
            JxlAuxBoxType::EXIF,
            JxlAuxBoxType::XMP,
            JxlAuxBoxType::JUMBF,
            JxlAuxBoxType::JPEG_RECONSTRUCTION_DATA,
            JxlAuxBoxType::HDR_GAIN_MAP,
        ] {
            for b in dec.aux_boxes(t) {
                let _ = (b.box_type(), b.raw_data().len(), b.is_compressed());
                match b.data(&[]) {
                    Ok(d) => fnv(&mut hash, &d),
                    Err(e) => {
                        eprintln!("box {:?}: {e}", t.0);
                        return Verdict::Error("box");
                    }
                }
            }
        }
        if let Some(b) = dec.trailing_box() {
            let _ = b.data(&[]);
        }
    }
    Verdict::Ok { w, h, frames, hash }
}

/// Scans the frames, then seeks to each visible frame (last first) and
/// decodes it on its own.
fn run_seek(data: &[u8], m: Mode) -> Verdict {
    let mut o = options(m);
    o.scan_frames_only = true;
    let mut scan = JxlDecoder::new(o);
    let mut input = data;
    loop {
        match scan.process(&mut input, None, None) {
            Ok(Event::Complete) => break,
            Ok(Event::NeedMoreInput { .. }) => return Verdict::Error("truncated"),
            Ok(Event::BasicInfo) => {
                if scan.set_pixel_format(scan.current_pixel_format().unwrap().clone()).is_err() {
                    return Verdict::Error("api-format");
                }
            }
            Ok(_) => {}
            Err(e) => {
                eprintln!("scan: {e}");
                return Verdict::Error(if scan.basic_info().is_some() { "decode" } else { "header" });
            }
        }
    }
    let scanned = scan.scanned_frames().to_vec();
    let mut dec = JxlDecoder::new(options(m));
    let mut input = data;
    let (w, h) = loop {
        match dec.process(&mut input, None, None) {
            Ok(Event::BasicInfo) => break dec.basic_info().unwrap().size,
            Ok(Event::NeedMoreInput { .. }) => return Verdict::Error("truncated"),
            Ok(_) => {}
            Err(e) => {
                eprintln!("seek header: {e}");
                return Verdict::Error("header");
            }
        }
    };
    if w as u64 * h as u64 > MAX_PIXELS {
        return Verdict::Error("too-large-for-harness");
    }
    if dec.set_downsample_factor(3).is_err() {
        return Verdict::Error("api-downsample");
    }
    let mut hash = 0xcbf29ce484222325u64;
    let order: Vec<usize> = (0..scanned.len()).rev().chain(0..scanned.len().min(1)).collect();
    for &i in &order {
        let f = &scanned[i];
        let _ = (f.duration_ms, f.duration_ticks, f.is_last, f.is_keyframe, &f.name);
        let offset = match dec.start_new_frame(f.seek_target) {
            Ok(o) => o as usize,
            Err(e) => {
                eprintln!("seek: {e}");
                return Verdict::Error("seek");
            }
        };
        let mut input = &data[offset.min(data.len())..];
        let mut out: Option<Outputs> = None;
        loop {
            let mut views = out.as_mut().map(|o| o.views(m, &custom_transform));
            match dec.process(&mut input, views.as_deref_mut(), None) {
                Ok(Event::FrameHeader) => out = Some(Outputs::new(&dec, m)),
                Ok(Event::FrameComplete { .. }) => {
                    if let Some(o) = out.take() {
                        o.hash(&mut hash, m);
                    }
                    break;
                }
                Ok(Event::Complete) => break,
                Ok(Event::NeedMoreInput { .. }) => return Verdict::Error("truncated"),
                Ok(Event::BasicInfo) => {}
                Err(e) => {
                    eprintln!("seek decode: {e}");
                    return Verdict::Error("decode");
                }
            }
        }
    }
    Verdict::Ok { w, h, frames: scanned.len(), hash }
}

fn guarded(data: &[u8], m: Mode) -> Verdict {
    match catch_unwind(AssertUnwindSafe(|| run(data, m))) {
        Ok(v) => v,
        Err(_) => Verdict::Error("panic"),
    }
}

fn main() {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() != 2 {
        eprintln!("usage: jxl_rs_decode FILE");
        std::process::exit(2);
    }
    let data = std::fs::read(&args[1]).unwrap_or_else(|e| {
        eprintln!("{e}");
        std::process::exit(2);
    });
    println!("{}", guarded(&data, Mode::default()));
    let passes = [
        Mode { chunk: 1, flush: true, early_buffers: true, format: 1, preview: true, ..Mode::default() },
        Mode {
            chunk: (data.len() / 8).max(1),
            flush: true,
            threads: 4,
            crop: true,
            downsample: 1,
            format: 2,
            ..Mode::default()
        },
        Mode { boxes: true, ..Mode::default() },
        Mode { level5: true, format: 3, options: 1, ..Mode::default() },
        Mode { format: 4, options: 2, downsample: 3, ..Mode::default() },
        Mode { format: 5, threads: 3, ..Mode::default() },
        Mode { seek: true, format: 2, ..Mode::default() },
    ];
    for (i, m) in passes.into_iter().enumerate() {
        println!("# pass {}: {}", i + 1, guarded(&data, m));
    }
}
