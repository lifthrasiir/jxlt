//! Decodes a JPEG XL file with jxl-oxide in several ways and prints a verdict,
//! in the format of `jxl_decode.c` (the libjxl harness):
//!
//!   jxl_oxide_decode FILE
//!
//! The verdict, the first line on stdout, comes from the main pass:
//!   ok WxH frames=N hash=XXXXXXXXXXXXXXXX
//!   error <stage>          (header, truncated, decode, panic)
//! The hash is FNV-1a over every rendered keyframe (all channels, as 16-bit
//! samples); it is meant for comparing runs of the same build only, and is
//! unrelated to the libjxl harness hash.
//!
//! Further passes only exist to reach more decoder code; their outcomes are
//! printed on later lines as `# pass N: VERDICT`, numbered like libjxl's:
//!   1: byte-by-byte feeding, rendering partially loaded frames
//!   2: progressive feeding in chunks, single-threaded, cropped rendering
//!   3: auxiliary boxes and JPEG reconstruction
//!   4: linear sRGB float output through the CMS, wide buffers
//!   5: Rec.2100 PQ 8-bit output, spot colours not rendered, planar output
//!   6: `JxlImage::read`, allocation tracking, Rec.2100 HLG float output
//!   7: output to an ICC profile (Display P3, or gray gamma 2.2) via the CMS
//! Passes 4 and up only change output options.

use std::panic::{AssertUnwindSafe, catch_unwind};

use jxl_oxide::{
    AllocTracker, CropInfo, EnumColourEncoding, InitializeResult, JpegReconstructionStatus, JxlImage,
    JxlThreadPool, Moxcms, RenderingIntent,
};

const MAX_PIXELS: u64 = 1 << 26;

fn fnv(h: &mut u64, bytes: &[u8]) {
    for &b in bytes {
        *h = (*h ^ b as u64).wrapping_mul(0x100000001b3);
    }
}

#[derive(Default, Clone, Copy)]
struct Mode {
    /// Feed this many bytes at a time (0: everything at once).
    chunk: usize,
    /// Render partially loaded frames between feeds.
    partial: bool,
    single_thread: bool,
    crop: bool,
    jpeg: bool,
    /// 0: default; 1: linear sRGB float; 2: Rec.2100 PQ 8-bit, no spot
    /// colours; 3: Rec.2100 HLG float; 4: an ICC profile.
    output: u8,
    /// Use `JxlImage::read` (stops at the end of the codestream) with an
    /// allocation tracker.
    read: bool,
}

enum Verdict {
    Ok { w: u32, h: u32, frames: usize, hash: u64 },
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

fn run(data: &[u8], m: Mode) -> Verdict {
    let mut builder = JxlImage::builder();
    if m.single_thread {
        builder = builder.pool(JxlThreadPool::none());
    }
    if m.output == 1 {
        builder = builder.force_wide_buffers(true);
    }
    if m.read {
        builder = builder.alloc_tracker(AllocTracker::with_limit(1 << 32));
        return match builder.read(std::io::Cursor::new(data)) {
            Ok(image) => render(image, m),
            Err(e) => {
                eprintln!("read: {e}");
                Verdict::Error("read")
            }
        };
    }
    let chunk = if m.chunk == 0 { data.len().max(1) } else { m.chunk };

    // Unconsumed bytes are fed again along with the next chunk.
    let mut pos = 0usize;
    let mut pending: Vec<u8> = Vec::new();
    let mut uninit = builder.build_uninit();
    let mut image = loop {
        let end = (pos + chunk).min(data.len());
        pending.extend_from_slice(&data[pos..end]);
        pos = end;
        let n = match uninit.feed_bytes(&pending) {
            Ok(n) => n,
            Err(e) => {
                eprintln!("header: {e}");
                return Verdict::Error("header");
            }
        };
        pending.drain(..n);
        match uninit.try_init() {
            Ok(InitializeResult::NeedMoreData(u)) => uninit = u,
            Ok(InitializeResult::Initialized(i)) => break i,
            Err(e) => {
                eprintln!("header: {e}");
                return Verdict::Error("header");
            }
        }
        if pos >= data.len() && n == 0 {
            return Verdict::Error("truncated");
        }
    };

    let (w, h) = (image.width(), image.height());
    if w as u64 * h as u64 > MAX_PIXELS {
        return Verdict::Error("too-large-for-harness");
    }
    set_output(&mut image, m);
    if m.crop {
        let region = CropInfo {
            left: w / 4,
            top: h / 4,
            width: (w / 2).max(1),
            height: (h / 2).max(1),
        };
        image.set_image_region(region);
        let _ = image.current_image_region();
    }

    // Feed the rest, all of it: boxes after the last frame matter too.
    // Partial renders are spread over at most 32 points of the input.
    let render_every = (data.len() / chunk / 32).max(1);
    let mut feeds = 0usize;
    while pos < data.len() || !pending.is_empty() {
        let end = (pos + chunk).min(data.len());
        pending.extend_from_slice(&data[pos..end]);
        pos = end;
        let n = match image.feed_bytes(&pending) {
            Ok(n) => n,
            Err(e) => {
                eprintln!("decode (feed): {e}");
                return Verdict::Error("decode");
            }
        };
        pending.drain(..n);
        feeds += 1;
        if m.partial && feeds % render_every == 0 && !image.is_loading_done() && image.num_loaded_frames() > 0 {
            let _ = image.render_loading_frame();
        }
        if pos >= data.len() && n == 0 {
            break;
        }
    }
    if let Err(e) = image.finalize() {
        eprintln!("decode (finalize): {e}");
        return Verdict::Error("decode");
    }
    if !image.is_loading_done() {
        eprintln!(
            "truncated: {} frames loaded, {} bytes unconsumed",
            image.num_loaded_frames(),
            pending.len()
        );
        if m.partial && image.num_loaded_frames() > 0 {
            let _ = image.render_loading_frame();
        }
        return Verdict::Error("truncated");
    }
    render(image, m)
}

fn set_output(image: &mut JxlImage, m: Mode) {
    // Metadata accessors, for coverage.
    let _ = (image.original_icc(), image.rendered_icc(), image.rendered_cicp());
    let _ = (image.pixel_format(), image.hdr_type(), image.render_spot_color());
    let _ = (image.image_header(), image.reader().kind(), image.pool().as_rayon_pool().is_some());
    let gray = image.pixel_format().is_grayscale();
    if m.output != 0 {
        image.set_cms(Moxcms);
    }
    match m.output {
        1 => image.request_color_encoding(if gray {
            EnumColourEncoding::gray_srgb(RenderingIntent::Relative)
        } else {
            EnumColourEncoding::srgb_linear(RenderingIntent::Relative)
        }),
        2 => {
            image.set_render_spot_color(false);
            image.request_color_encoding(EnumColourEncoding::bt2100_pq(RenderingIntent::Perceptual));
        }
        3 => image.request_color_encoding(EnumColourEncoding::bt2100_hlg(RenderingIntent::Perceptual)),
        4 => {
            image.request_color_encoding(if gray {
                EnumColourEncoding::gray_gamma22(RenderingIntent::Saturation)
            } else {
                EnumColourEncoding::display_p3(RenderingIntent::Absolute)
            });
            let icc = image.rendered_icc();
            if let Err(e) = image.request_icc(&icc) {
                eprintln!("request_icc: {e}");
            }
        }
        _ => {}
    }
    let _ = (image.rendered_icc(), image.rendered_cicp(), image.pixel_format());
}

fn render(image: JxlImage, m: Mode) -> Verdict {
    let (w, h) = (image.width(), image.height());
    let mut image = image;
    if m.read {
        if w as u64 * h as u64 > MAX_PIXELS {
            return Verdict::Error("too-large-for-harness");
        }
        set_output(&mut image, m);
    }
    if !image.is_loading_done() {
        return Verdict::Error("truncated");
    }
    let mut hash = 0xcbf29ce484222325u64;
    let frames = image.num_loaded_keyframes();
    for i in 0..image.num_loaded_frames() {
        let _ = (image.frame(i).map(|f| f.header()), image.frame_offset(i));
    }
    for k in 0..frames {
        let _ = (image.frame_header(k), image.frame_by_keyframe(k));
        let render = match image.render_frame(k) {
            Ok(r) => r,
            Err(e) => {
                eprintln!("decode (render {k}): {e}");
                return Verdict::Error("decode");
            }
        };
        let _ = (render.name(), render.duration(), render.orientation(), render.keyframe_index());
        let (ecs, _) = render.extra_channels();
        for ec in ecs {
            let _ = (ec.ty(), ec.name(), ec.is_alpha(), ec.is_black(), ec.is_spot_colour());
        }
        match m.output {
            0 => {
                let fb = render.image_all_channels();
                for &v in fb.buf() {
                    let s = (v.clamp(0.0, 1.0) * 65535.0 + 0.5) as u16;
                    fnv(&mut hash, &s.to_le_bytes());
                }
                let mut stream = render.stream();
                let mut buf = vec![0u16; (stream.width() * stream.height() * stream.channels()) as usize];
                stream.write_to_buffer(&mut buf);
            }
            1 | 3 | 4 => {
                let mut stream = render.stream();
                let mut buf = vec![0f32; (stream.width() * stream.height() * stream.channels()) as usize];
                stream.write_to_buffer(&mut buf);
                for v in &buf {
                    fnv(&mut hash, &v.to_le_bytes());
                }
            }
            _ => {
                let mut stream = render.stream_no_alpha();
                let mut buf = vec![0u8; (stream.width() * stream.height() * stream.channels()) as usize];
                stream.write_to_buffer(&mut buf);
                fnv(&mut hash, &buf);
                for fb in render.image_planar() {
                    let _ = (fb.width(), fb.height(), fb.channels());
                }
                let _ = render.color_channels();
            }
        }
    }

    if m.jpeg {
        let aux = image.aux_boxes();
        match aux.first_exif() {
            Ok(e) => {
                if let jxl_oxide::AuxBoxData::Data(e) = e {
                    let _ = (e.tiff_header_offset(), e.payload());
                }
            }
            Err(e) => {
                eprintln!("exif: {e}");
                return Verdict::Error("box");
            }
        }
        let _ = aux.first_xml();
        match image.jpeg_reconstruction_status() {
            JpegReconstructionStatus::Available => {
                let mut out = Vec::new();
                if let Err(e) = image.reconstruct_jpeg(&mut out) {
                    eprintln!("jpeg: {e}");
                    return Verdict::Error("jpeg");
                }
                fnv(&mut hash, &out);
            }
            JpegReconstructionStatus::Invalid => return Verdict::Error("jpeg-invalid"),
            JpegReconstructionStatus::NeedMoreData => return Verdict::Error("jpeg-truncated"),
            _ => {}
        }
    }
    Verdict::Ok { w, h, frames, hash }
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
        eprintln!("usage: jxl_oxide_decode FILE");
        std::process::exit(2);
    }
    let data = std::fs::read(&args[1]).unwrap_or_else(|e| {
        eprintln!("{e}");
        std::process::exit(2);
    });
    println!("{}", guarded(&data, Mode::default()));
    let passes = [
        Mode { chunk: 1, partial: true, ..Mode::default() },
        Mode { chunk: (data.len() / 8).max(1), partial: true, single_thread: true, crop: true, ..Mode::default() },
        Mode { jpeg: true, ..Mode::default() },
        Mode { output: 1, ..Mode::default() },
        Mode { output: 2, single_thread: true, ..Mode::default() },
        Mode { output: 3, read: true, ..Mode::default() },
        Mode { output: 4, ..Mode::default() },
    ];
    for (i, m) in passes.into_iter().enumerate() {
        println!("# pass {}: {}", i + 1, guarded(&data, m));
    }
}
