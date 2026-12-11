//! Image-level header bundles (ported from libjxl's VisitFields).

use crate::trace::{Disp, ENUM, R, Reader, c, d};
use jxlt_asm::ast::Dist;

pub const DIM: [Dist; 4] = [d(9, 1), d(13, 1), d(18, 1), d(30, 1)];
pub const NAME_LEN: [Dist; 4] = [c(0), d(4, 0), d(5, 16), d(10, 48)];
const XY: [Dist; 4] = [d(19, 0), d(19, 524288), d(20, 1048576), d(21, 2097152)];

#[derive(Debug, Clone, Default)]
pub struct ExtraChannel {
    pub ty: u32,
    pub bits_per_sample: u32,
    pub float: bool,
    pub dim_shift: u32,
}

#[derive(Debug, Clone, Default)]
pub struct ImageInfo {
    pub xsize: u64,
    pub ysize: u64,
    pub have_preview: bool,
    pub preview_xsize: u64,
    pub preview_ysize: u64,
    pub have_animation: bool,
    pub have_timecodes: bool,
    pub bits_per_sample: u32,
    pub float_sample: bool,
    pub modular_16bit: bool,
    pub xyb_encoded: bool,
    pub extra: Vec<ExtraChannel>,
    pub want_icc: bool,
    pub grayscale: bool,
}

fn ratio_width(ratio: u64, ysize: u64) -> u64 {
    match ratio {
        1 => ysize,
        2 => ysize * 12 / 10,
        3 => ysize * 4 / 3,
        4 => ysize * 3 / 2,
        5 => ysize * 16 / 9,
        6 => ysize * 5 / 4,
        7 => ysize * 2,
        _ => 0,
    }
}

const RATIO_NAMES: [&str; 8] = ["", "1:1", "12:10", "4:3", "3:2", "16:9", "5:4", "2:1"];

pub fn size_header(r: &mut Reader) -> R<(u64, u64)> {
    r.begin("SizeHeader");
    let small = r.bool("small")?;
    let ysize = if small {
        (r.bits(5, "ysize_div8_minus_1")? + 1) * 8
    } else {
        r.u32(DIM, "ysize")? as u64
    };
    let ratio = r.bits(3, "ratio")?;
    let xsize = if ratio != 0 {
        let w = ratio_width(ratio, ysize);
        r.note(format!("{} xsize={w}", RATIO_NAMES[ratio as usize]));
        w
    } else if small {
        (r.bits(5, "xsize_div8_minus_1")? + 1) * 8
    } else {
        r.u32(DIM, "xsize")? as u64
    };
    r.end();
    Ok((xsize, ysize))
}

fn preview_header(r: &mut Reader) -> R<(u64, u64)> {
    const DIV8: [Dist; 4] = [c(16), c(32), d(5, 1), d(9, 33)];
    const PDIM: [Dist; 4] = [d(6, 1), d(8, 65), d(10, 321), d(12, 1345)];
    r.begin("PreviewHeader");
    let div8 = r.bool("div8")?;
    let ysize = if div8 { 8 * r.u32(DIV8, "ysize_div8")? as u64 } else { r.u32(PDIM, "ysize")? as u64 };
    let ratio = r.bits(3, "ratio")?;
    let xsize = if ratio != 0 {
        let w = ratio_width(ratio, ysize);
        r.note(format!("{} xsize={w}", RATIO_NAMES[ratio as usize]));
        w
    } else if div8 {
        8 * r.u32(DIV8, "xsize_div8")? as u64
    } else {
        r.u32(PDIM, "xsize")? as u64
    };
    r.end();
    Ok((xsize, ysize))
}

fn animation_header(r: &mut Reader) -> R<bool> {
    r.begin("AnimationHeader");
    r.u32([c(100), c(1000), d(10, 1), d(30, 1)], "tps_numerator")?;
    r.u32([c(1), c(1001), d(8, 1), d(10, 1)], "tps_denominator")?;
    r.u32([c(0), d(3, 0), d(16, 0), d(32, 0)], "num_loops")?;
    let tc = r.bool("have_timecodes")?;
    r.end();
    Ok(tc)
}

pub fn bit_depth(r: &mut Reader) -> R<(u32, bool)> {
    r.begin("BitDepth");
    let float = r.bool("floating_point_sample")?;
    let bps = if !float {
        let b = r.u32([c(8), c(10), c(12), d(6, 1)], "bits_per_sample_int")?;
        if b > 31 {
            return r.invalid(format!("invalid bits_per_sample {b}"));
        }
        b
    } else {
        let b = r.u32([c(32), c(16), c(24), d(6, 1)], "bits_per_sample_float")?;
        let e = r.bits(4, "exponent_bits_per_sample_minus_1")? as i64 + 1;
        let mantissa = b as i64 - e - 1;
        if !(2..=8).contains(&e) || !(2..=23).contains(&mantissa) {
            return r.invalid("invalid floating point bit depth");
        }
        b
    };
    r.end();
    Ok((bps, float))
}

const EC_TYPES: [&str; 17] = [
    "Alpha", "Depth", "SpotColor", "SelectionMask", "Black", "CFA", "Thermal", "Reserved0", "Reserved1",
    "Reserved2", "Reserved3", "Reserved4", "Reserved5", "Reserved6", "Reserved7", "Unknown", "Optional",
];

pub fn name_string(r: &mut Reader) -> R<()> {
    let n = r.u32(NAME_LEN, "name_length")?;
    if n > 0 {
        r.bytes(n as usize, "name")?;
    }
    Ok(())
}

fn extra_channel_info(r: &mut Reader) -> R<ExtraChannel> {
    r.begin("ExtraChannelInfo");
    let mut ec = ExtraChannel { ty: 0, bits_per_sample: 8, float: false, dim_shift: 0 };
    if r.bool("all_default")? {
        r.end();
        return Ok(ec);
    }
    ec.ty = r.enum_("type")?;
    if let Some(n) = EC_TYPES.get(ec.ty as usize) {
        r.note(*n);
    }
    let (bps, float) = bit_depth(r)?;
    ec.bits_per_sample = bps;
    ec.float = float;
    ec.dim_shift = r.u32([c(0), c(3), c(4), d(3, 1)], "dim_shift")?;
    if ec.dim_shift > 3 {
        return r.invalid(format!("dim_shift {} too large", ec.dim_shift));
    }
    name_string(r)?;
    match ec.ty {
        0 => {
            r.bool("alpha_associated")?;
        }
        2 => {
            for _ in 0..4 {
                r.f16("spot_color")?;
            }
        }
        5 => {
            r.u32([c(1), d(2, 0), d(4, 3), d(8, 19)], "cfa_channel")?;
        }
        _ => {}
    }
    if ec.ty == 15 || (7..=14).contains(&ec.ty) || ec.ty > 16 {
        return r.invalid(format!("unknown extra channel type {}", ec.ty));
    }
    r.end();
    Ok(ec)
}

/// Returns the coordinates (the signed values / 10^6).
fn customxy(r: &mut Reader, which: &str) -> R<(f64, f64)> {
    r.begin("Customxy");
    r.note(which);
    let mut xy = [0.0; 2];
    for (n, out) in ["x", "y"].into_iter().zip(&mut xy) {
        let u = r.u32(XY, n)?;
        let s = if u & 1 != 0 { -((u as i64 + 1) / 2) } else { u as i64 / 2 };
        r.note(format!("signed={s}"));
        *out = s as f64 / 1e6;
    }
    r.end();
    Ok((xy[0], xy[1]))
}

const D65: (f64, f64) = (0.3127, 0.3290);
const SRGB_PRIMARIES: [(f64, f64); 3] =
    [(0.639998686, 0.330010138), (0.300003784, 0.600003357), (0.150002046, 0.059997204)];

const COLOR_SPACES: [&str; 4] = ["RGB", "Gray", "XYB", "Unknown"];

/// Returns (want_icc, grayscale).
fn color_encoding(r: &mut Reader) -> R<(bool, bool)> {
    r.begin("ColorEncoding");
    if r.bool("all_default")? {
        r.end();
        return Ok((false, false));
    }
    let want_icc = r.bool("want_icc")?;
    let cs = r.enum_("color_space")?;
    if let Some(n) = COLOR_SPACES.get(cs as usize) {
        r.note(*n);
    } else {
        return r.invalid(format!("invalid color space {cs}"));
    }
    if !want_icc {
        let mut white = D65;
        let mut primaries = SRGB_PRIMARIES;
        if cs != 2 {
            let wp = r.enum_("white_point")?;
            match wp {
                1 => r.note("D65"),
                2 => {
                    r.note("Custom");
                    white = customxy(r, "white")?;
                }
                10 => {
                    r.note("E");
                    white = (1.0 / 3.0, 1.0 / 3.0);
                }
                11 => {
                    r.note("DCI");
                    white = (0.314, 0.351);
                }
                _ => return r.invalid(format!("invalid white point {wp}")),
            }
        }
        if cs != 1 && cs != 2 {
            let pr = r.enum_("primaries")?;
            match pr {
                1 => r.note("sRGB"),
                2 => {
                    r.note("Custom");
                    primaries = [customxy(r, "red")?, customxy(r, "green")?, customxy(r, "blue")?];
                }
                9 => {
                    r.note("2100");
                    primaries = [(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)];
                }
                11 => {
                    r.note("P3");
                    primaries = [(0.680, 0.320), (0.265, 0.690), (0.150, 0.060)];
                }
                _ => return r.invalid(format!("invalid primaries {pr}")),
            }
        }
        r.begin("CustomTransferFunction");
        if cs != 2 {
            if r.bool("have_gamma")? {
                let g = r.bits(24, "gamma")?;
                r.set_disp(Disp::Dec);
                // (0, 1] in units of 1e-7, and at least 1/8192 (kMaxGamma).
                if g > 10_000_000 || g * 8192 < 10_000_000 {
                    return r.invalid(format!("invalid gamma {g}"));
                }
            } else {
                let tf = r.enum_("transfer_function")?;
                let n = match tf {
                    1 => "709",
                    2 => "Unknown",
                    8 => "Linear",
                    13 => "sRGB",
                    16 => "PQ",
                    17 => "DCI",
                    18 => "HLG",
                    _ => return r.invalid(format!("invalid transfer function {tf}")),
                };
                r.note(n);
                if tf == 2 {
                    return r.invalid("unknown transfer function without ICC");
                }
            }
        }
        r.end();
        let ri = r.enum_("rendering_intent")?;
        match ri {
            0 => r.note("Perceptual"),
            1 => r.note("Relative"),
            2 => r.note("Saturation"),
            3 => r.note("Absolute"),
            _ => return r.invalid(format!("invalid rendering intent {ri}")),
        }
        if cs == 3 {
            return r.invalid("unknown color space without ICC");
        }
        if let Err(e) = crate::cms::check(cs, white, primaries, ri) {
            return r.invalid(format!("no ICC profile can be made: {e}"));
        }
    }
    r.end();
    Ok((want_icc, cs == 1))
}

fn tone_mapping(r: &mut Reader) -> R<()> {
    r.begin("ToneMapping");
    if !r.bool("all_default")? {
        let target = r.f16("intensity_target")?;
        if target <= 0.0 {
            return r.invalid("invalid intensity target");
        }
        let min = r.f16("min_nits")?;
        if min < 0.0 || min > target {
            return r.invalid(format!("invalid min_nits {min} (intensity target {target})"));
        }
        let relative = r.bool("relative_to_max_display")?;
        let below = r.f16("linear_below")?;
        if below < 0.0 || (relative && below > 1.0) {
            return r.invalid(format!("invalid linear_below {below}"));
        }
    }
    r.end();
    Ok(())
}

/// Reads the extension bit mask, per-extension sizes and payloads.
pub fn extensions(r: &mut Reader) -> R<()> {
    let ext = r.u64("extensions")?;
    if ext == 0 {
        return Ok(());
    }
    let mut total: u64 = 0;
    for i in 0..64 {
        if ext >> i & 1 != 0 {
            let n = r.u64("extension_bits")?;
            r.note(format!("extension={i}"));
            total = total.checked_add(n).ok_or_else(|| crate::trace::Error::Invalid {
                at: r.pos(),
                msg: "extension size overflow".into(),
            })?;
        }
    }
    if r.pos().checked_add(total).is_none() {
        return r.invalid("Invalid extension size, caused overflow");
    }
    r.annot(format!("extension payload: {total} bits"));
    r.raw(total)
}

pub fn image_metadata(r: &mut Reader, info: &mut ImageInfo) -> R<()> {
    r.begin("ImageMetadata");
    info.bits_per_sample = 8;
    info.modular_16bit = true;
    info.xyb_encoded = true;
    if r.bool("all_default")? {
        r.end();
        return Ok(());
    }
    let extra_fields = r.bool("extra_fields")?;
    if extra_fields {
        let o = r.bits(3, "orientation_minus_1")?;
        r.note(format!("orientation={}", o + 1));
        if r.bool("have_intrinsic_size")? {
            size_header(r)?;
            r.note("intrinsic");
        }
        info.have_preview = r.bool("have_preview")?;
        if info.have_preview {
            (info.preview_xsize, info.preview_ysize) = preview_header(r)?;
        }
        info.have_animation = r.bool("have_animation")?;
        if info.have_animation {
            info.have_timecodes = animation_header(r)?;
        }
    }
    (info.bits_per_sample, info.float_sample) = bit_depth(r)?;
    info.modular_16bit = r.bool("modular_16_bit_buffer_sufficient")?;
    let n = r.u32([c(0), c(1), d(4, 2), d(12, 1)], "num_extra_channels")?;
    if n > 256 {
        return r.invalid(format!("too many extra channels ({n})"));
    }
    for _ in 0..n {
        info.extra.push(extra_channel_info(r)?);
    }
    info.xyb_encoded = r.bool("xyb_encoded")?;
    (info.want_icc, info.grayscale) = color_encoding(r)?;
    if extra_fields {
        tone_mapping(r)?;
    }
    extensions(r)?;
    r.end();
    Ok(())
}

pub fn custom_transform_data(r: &mut Reader, xyb: bool) -> R<()> {
    r.begin("CustomTransformData");
    if !r.bool("all_default")? {
        if xyb {
            r.begin("OpsinInverseMatrix");
            if !r.bool("all_default")? {
                for _ in 0..9 {
                    r.f16("inverse_matrix")?;
                }
                for _ in 0..3 {
                    r.f16("opsin_biases")?;
                }
                for _ in 0..4 {
                    r.f16("quant_biases")?;
                }
            }
            r.end();
        }
        let mask = r.bits(3, "custom_weights_mask")?;
        for (bit, n, name) in [(1, 15, "upsampling2_weights"), (2, 55, "upsampling4_weights"), (4, 210, "upsampling8_weights")]
        {
            if mask & bit != 0 {
                for _ in 0..n {
                    r.f16(name)?;
                }
            }
        }
    }
    r.end();
    Ok(())
}

pub const ENUM_DIST: [Dist; 4] = ENUM;
