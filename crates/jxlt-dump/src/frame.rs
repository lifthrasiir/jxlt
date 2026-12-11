//! Frame header and TOC.

use crate::headers::{ImageInfo, extensions, name_string};
use crate::trace::{R, Reader, c, d};
use jxlt_asm::ast::Dist;

pub const TOC_DIST: [Dist; 4] = [d(10, 0), d(14, 1024), d(22, 17408), d(30, 4211712)];
const ORIGIN: [Dist; 4] = [d(8, 0), d(11, 256), d(14, 2304), d(30, 18688)];

pub const FLAG_NOISE: u64 = 1;
pub const FLAG_PATCHES: u64 = 2;
pub const FLAG_SPLINES: u64 = 16;
pub const FLAG_USE_DC_FRAME: u64 = 32;
pub const FLAG_SKIP_ADAPTIVE_LF_SMOOTHING: u64 = 128;

#[derive(Debug, Clone, Default)]
pub struct FrameInfo {
    pub frame_type: u32,
    pub modular: bool,
    pub flags: u64,
    pub do_ycbcr: bool,
    pub chroma_modes: [u32; 3],
    pub upsampling: u32,
    pub ec_upsampling: Vec<u32>,
    pub group_size_shift: u32,
    pub x_qm_scale: u32,
    pub b_qm_scale: u32,
    pub num_passes: u32,
    pub pass_shift: Vec<u32>,
    pub downsample: Vec<u32>,
    pub last_pass: Vec<u32>,
    pub xyb: bool,
    pub dc_level: u32,
    pub custom_size: bool,
    pub frame_xsize: u64,
    pub frame_ysize: u64,
    pub is_last: bool,
    pub save_before_ct: bool,
    /// `CanBeReferenced()`: the frame is saved in slot `save_as_reference`.
    pub can_be_referenced: bool,
    pub save_as_reference: u32,
    pub epf_iters: u32,
    pub gab: bool,
    /// Frame origin (custom_size_or_origin), in pixels of the image.
    pub x0: i64,
    pub y0: i64,
    /// `NeedsBlending()`: the frame is blended onto references.
    pub needs_blending: bool,
    /// Blending sources: the color channels', then each extra channel's.
    pub blend_sources: Vec<u32>,
    // Derived dimensions.
    pub xsize: u64,
    pub ysize: u64,
    pub group_dim: u64,
    pub xsize_groups: u64,
    pub ysize_groups: u64,
    pub num_groups: u64,
    pub xsize_blocks: u64,
    pub ysize_blocks: u64,
    /// Frame size rounded up to whole blocks (unpadded for modular frames).
    pub xsize_padded: u64,
    pub ysize_padded: u64,
    /// Frame size before dividing by `upsampling`.
    pub xsize_upsampled: u64,
    pub ysize_upsampled: u64,
    pub xsize_dc_groups: u64,
    pub ysize_dc_groups: u64,
    pub num_dc_groups: u64,
}

const FRAME_TYPES: [&str; 4] = ["Regular", "LF", "ReferenceOnly", "SkipProgressive"];

fn div_ceil(a: u64, b: u64) -> u64 {
    a.div_ceil(b)
}

/// Returns (mode, source).
fn blending_info(r: &mut Reader, num_ec: usize, partial: bool) -> R<(u32, u32)> {
    r.begin("BlendingInfo");
    let mode = r.u32([c(0), c(1), c(2), d(2, 3)], "mode")?;
    let name = ["Replace", "Add", "Blend", "AlphaWeightedAdd", "Mul"].get(mode as usize);
    match name {
        Some(n) => r.note(*n),
        None => return r.invalid(format!("invalid blend mode {mode}")),
    }
    let alpha_mode = num_ec > 0 && (mode == 2 || mode == 3);
    if alpha_mode {
        let a = r.u32([c(0), c(1), c(2), d(3, 3)], "alpha_channel")?;
        if a as usize >= num_ec {
            return r.invalid("invalid alpha channel for blending");
        }
    }
    if alpha_mode || mode == 4 {
        r.bool("clamp")?;
    }
    let mut source = 0;
    if mode != 0 || partial {
        source = r.u32([c(0), c(1), c(2), c(3)], "source")?;
    }
    r.end();
    Ok((mode, source))
}

pub fn frame_header(r: &mut Reader, img: &ImageInfo, is_preview: bool) -> R<FrameInfo> {
    let mut f = FrameInfo { upsampling: 1, group_size_shift: 1, x_qm_scale: 3, b_qm_scale: 2, num_passes: 1, ..Default::default() };
    f.is_last = true;
    f.epf_iters = 2;
    f.gab = true;
    let num_ec = img.extra.len();
    f.ec_upsampling = vec![1; num_ec];
    r.begin("FrameHeader");
    let all_default = r.bool("all_default")?;
    let mut duration = 0u32;
    let mut save_as_reference = 0;
    if !all_default {
        f.frame_type = r.u32([c(0), c(1), c(2), c(3)], "frame_type")?;
        r.note(FRAME_TYPES[f.frame_type as usize]);
        if is_preview && f.frame_type != 0 {
            return r.invalid("only a regular frame can be a preview");
        }
        f.modular = r.bool("is_modular")?;
        f.xyb = img.xyb_encoded;
        f.flags = r.u64("flags")?;
        if !img.xyb_encoded {
            f.do_ycbcr = r.bool("do_ycbcr")?;
        }
        if f.do_ycbcr && f.flags & FLAG_USE_DC_FRAME == 0 {
            r.begin("YCbCrChromaSubsampling");
            for i in 0..3 {
                f.chroma_modes[i] = r.bits(2, "channel_mode")? as u32;
            }
            r.end();
        }
        if f.flags & FLAG_USE_DC_FRAME == 0 {
            f.upsampling = r.u32([c(1), c(2), c(4), c(8)], "upsampling")?;
            for i in 0..num_ec {
                let u = r.u32([c(1), c(2), c(4), c(8)], "ec_upsampling")? << img.extra[i].dim_shift;
                if u < f.upsampling || u > 8 {
                    return r.invalid(format!("invalid extra channel upsampling {u}"));
                }
                f.ec_upsampling[i] = u;
            }
        }
        if f.modular {
            f.group_size_shift = r.bits(2, "group_size_shift")? as u32;
        }
        if !f.modular && img.xyb_encoded {
            f.x_qm_scale = r.bits(3, "x_qm_scale")? as u32;
            f.b_qm_scale = r.bits(3, "b_qm_scale")? as u32;
        }
        if f.frame_type != 2 {
            r.begin("Passes");
            f.num_passes = r.u32([c(1), c(2), c(3), d(3, 4)], "num_passes")?;
            if f.num_passes > 11 {
                return r.invalid("too many passes");
            }
            if f.num_passes != 1 {
                let nd = r.u32([c(0), c(1), c(2), d(1, 3)], "num_downsample")?;
                if nd > f.num_passes {
                    return r.invalid("num_downsample > num_passes");
                }
                for _ in 0..f.num_passes - 1 {
                    let s = r.bits(2, "shift")? as u32;
                    f.pass_shift.push(s);
                }
                for _ in 0..nd {
                    let ds = r.u32([c(1), c(2), c(4), c(8)], "downsample")?;
                    if f.downsample.last().is_some_and(|&p| ds >= p) {
                        return r.invalid("downsample sequence should be decreasing");
                    }
                    f.downsample.push(ds);
                }
                for _ in 0..nd {
                    let lp = r.u32([c(0), c(1), c(2), d(3, 0)], "last_pass")?;
                    if lp >= f.num_passes {
                        return r.invalid("last_pass >= num_passes");
                    }
                    if f.last_pass.last().is_some_and(|&p| lp <= p) {
                        return r.invalid("last_pass sequence should be increasing");
                    }
                    f.last_pass.push(lp);
                }
            }
            r.end();
        }
        if f.frame_type == 1 {
            f.dc_level = r.u32([c(1), c(2), c(3), c(4)], "dc_level")?;
        }
        let mut partial = false;
        let (mut x0, mut y0) = (0i64, 0i64);
        if f.frame_type != 1 {
            f.custom_size = r.bool("custom_size_or_origin")?;
            if f.custom_size {
                if f.frame_type == 0 || f.frame_type == 3 {
                    for (n, v) in [("x0", &mut x0), ("y0", &mut y0)] {
                        let u = r.u32(ORIGIN, n)? as i64;
                        *v = if u & 1 != 0 { -((u + 1) / 2) } else { u / 2 };
                        r.note(format!("signed={v}"));
                    }
                }
                f.frame_xsize = r.u32(ORIGIN, "xsize")? as u64;
                f.frame_ysize = r.u32(ORIGIN, "ysize")? as u64;
                if f.frame_xsize == 0 || f.frame_ysize == 0 {
                    return r.invalid("zero frame dimension");
                }
                let (iw, ih) = if is_preview { (img.preview_xsize, img.preview_ysize) } else { (img.xsize, img.ysize) };
                if f.frame_type == 0 || f.frame_type == 3 {
                    partial = x0 > 0 || y0 > 0 || (f.frame_xsize as i64 + x0) < iw as i64 || (f.frame_ysize as i64 + y0) < ih as i64;
                }
            }
        }
        let mut blend_mode = 0;
        if f.frame_type == 0 || f.frame_type == 3 {
            let source;
            (blend_mode, source) = blending_info(r, num_ec, partial)?;
            f.blend_sources.push(source);
            let mut replace_all = blend_mode == 0;
            for _ in 0..num_ec {
                let (mode, source) = blending_info(r, num_ec, partial)?;
                replace_all &= mode == 0;
                f.blend_sources.push(source);
            }
            f.needs_blending = !replace_all || f.custom_size;
            if is_preview && (!replace_all || f.custom_size) {
                return r.invalid("Preview is not compatible with blending (or a custom size)");
            }
            if img.have_animation {
                r.begin("AnimationFrame");
                duration = r.u32([c(0), c(1), d(8, 0), d(32, 0)], "duration")?;
                if img.have_timecodes {
                    r.bits(32, "timecode")?;
                }
                r.end();
            }
            f.is_last = r.bool("is_last")?;
        } else {
            f.is_last = false;
        }
        if f.frame_type != 1 && !f.is_last {
            save_as_reference = r.u32([c(0), c(1), c(2), c(3)], "save_as_reference")?;
        }
        f.save_as_reference = save_as_reference;
        f.can_be_referenced = f.frame_type != 1 && !f.is_last && (duration == 0 || save_as_reference != 0);
        if f.frame_type != 1 {
            let can_be_referenced = f.can_be_referenced;
            let regular = can_be_referenced && blend_mode == 0 && !partial && (f.frame_type == 0 || f.frame_type == 3);
            if regular || f.frame_type == 2 {
                f.save_before_ct = r.bool("save_before_color_transform")?;
            }
            if f.frame_type == 2 && !f.save_before_ct {
                let (w, h) = if f.custom_size { (f.frame_xsize, f.frame_ysize) } else { (img.xsize, img.ysize) };
                if w < img.xsize || h < img.ysize || x0 != 0 || y0 != 0 {
                    return r.invalid(format!(
                        "non-patch reference frame with invalid crop: {w}x{h}{x0:+}{y0:+}"
                    ));
                }
            }
        } else {
            f.save_before_ct = true;
        }
        (f.x0, f.y0) = (x0, y0);
        name_string(r)?;
        loop_filter(r, &mut f)?;
        extensions(r)?;
    }
    r.end();

    // Dimensions (FrameDimensions::Set).
    let (mut xs, mut ys) = if is_preview { (img.preview_xsize, img.preview_ysize) } else { (img.xsize, img.ysize) };
    if f.custom_size {
        xs = f.frame_xsize;
        ys = f.frame_ysize;
    }
    if f.dc_level != 0 {
        xs = div_ceil(xs, 1 << (3 * f.dc_level));
        ys = div_ceil(ys, 1 << (3 * f.dc_level));
    }
    let hshift = [0u64, 1, 1, 0];
    let vshift = [0u64, 1, 0, 1];
    let maxh = f.chroma_modes.iter().map(|&m| hshift[m as usize]).max().unwrap();
    let maxv = f.chroma_modes.iter().map(|&m| vshift[m as usize]).max().unwrap();
    f.group_dim = 128 << f.group_size_shift;
    (f.xsize_upsampled, f.ysize_upsampled) = (xs, ys);
    f.xsize = div_ceil(xs, f.upsampling as u64);
    f.ysize = div_ceil(ys, f.upsampling as u64);
    f.xsize_blocks = div_ceil(f.xsize, 8 << maxh) << maxh;
    f.ysize_blocks = div_ceil(f.ysize, 8 << maxv) << maxv;
    (f.xsize_padded, f.ysize_padded) =
        if f.modular { (f.xsize, f.ysize) } else { (f.xsize_blocks * 8, f.ysize_blocks * 8) };
    f.xsize_groups = div_ceil(f.xsize, f.group_dim);
    f.ysize_groups = div_ceil(f.ysize, f.group_dim);
    f.xsize_dc_groups = div_ceil(f.xsize_blocks, f.group_dim);
    f.ysize_dc_groups = div_ceil(f.ysize_blocks, f.group_dim);
    f.num_groups = f.xsize_groups * f.ysize_groups;
    f.num_dc_groups = f.xsize_dc_groups * f.ysize_dc_groups;
    Ok(f)
}

fn loop_filter(r: &mut Reader, f: &mut FrameInfo) -> R<()> {
    r.begin("LoopFilter");
    if !r.bool("all_default")? {
        f.gab = r.bool("gab")?;
        if f.gab && r.bool("gab_custom")? {
            for c in ["x", "y", "b"] {
                let w1 = r.f16(&format!("gab_{c}_weight1"))?;
                let w2 = r.f16(&format!("gab_{c}_weight2"))?;
                // The kernel is normalized by its sum.
                if (1.0 + (w1 + w2) * 4.0).abs() < 1e-8 {
                    return r.invalid(format!("Gaborish {c} kernel sums to 0"));
                }
            }
        }
        f.epf_iters = r.bits(2, "epf_iters")? as u32;
        if f.epf_iters > 0 {
            if !f.modular && r.bool("epf_sharp_custom")? {
                for _ in 0..8 {
                    r.f16("epf_sharp_lut")?;
                }
            }
            if r.bool("epf_weight_custom")? {
                for _ in 0..3 {
                    r.f16("epf_channel_scale")?;
                }
                r.f16("epf_pass1_zeroflush")?;
                r.f16("epf_pass2_zeroflush")?;
            }
            if r.bool("epf_sigma_custom")? {
                if !f.modular {
                    r.f16("epf_quant_mul")?;
                }
                r.f16("epf_pass0_sigma_scale")?;
                r.f16("epf_pass2_sigma_scale")?;
                r.f16("epf_border_sad_mul")?;
            }
            if f.modular && r.f16("epf_sigma_for_modular")? < 1e-8 {
                return r.invalid("EPF: sigma for modular is too small");
            }
        }
        extensions(r)?;
    }
    r.end();
    Ok(())
}

/// Logical role of a section.
pub fn section_kind(f: &FrameInfo, logical: u64) -> String {
    if f.num_groups == 1 && f.num_passes == 1 {
        return "All".into();
    }
    if logical == 0 {
        return "LfGlobal".into();
    }
    if logical < 1 + f.num_dc_groups {
        return format!("LfGroup <group={}>", logical - 1);
    }
    if logical == 1 + f.num_dc_groups {
        return "HfGlobal".into();
    }
    let k = logical - 2 - f.num_dc_groups;
    format!("PassGroup <pass={} group={}>", k / f.num_groups, k % f.num_groups)
}

pub fn num_toc_entries(f: &FrameInfo) -> u64 {
    if f.num_groups == 1 && f.num_passes == 1 {
        1
    } else {
        2 + f.num_dc_groups + f.num_groups * f.num_passes as u64
    }
}

impl FrameInfo {
    /// The range of channel shifts decoded in the given pass (libjxl's
    /// `GetDownsamplingBracket`).
    pub fn downsampling_bracket(&self, pass: u32) -> (i32, i32) {
        let (mut min_shift, mut max_shift) = (3, 2);
        let mut i = 0;
        loop {
            for (j, &lp) in self.last_pass.iter().enumerate() {
                if i == lp {
                    min_shift = match self.downsample[j] {
                        8 => 3,
                        4 => 2,
                        2 => 1,
                        _ => 0,
                    };
                }
            }
            if i == self.num_passes - 1 {
                min_shift = 0;
            }
            if i == pass {
                return (min_shift, max_shift);
            }
            max_shift = min_shift - 1;
            i += 1;
        }
    }

    /// Chroma shift of channel `c` (in Cb, Y, Cr order), as libjxl's
    /// `YCbCrChromaSubsampling::HShift`.
    pub fn hshift(&self, c: usize) -> u32 {
        const H: [u32; 4] = [0, 1, 1, 0];
        let max = self.chroma_modes.iter().map(|&m| H[m as usize]).max().unwrap();
        max - H[self.chroma_modes[c] as usize]
    }

    pub fn vshift(&self, c: usize) -> u32 {
        const V: [u32; 4] = [0, 1, 0, 1];
        let max = self.chroma_modes.iter().map(|&m| V[m as usize]).max().unwrap();
        max - V[self.chroma_modes[c] as usize]
    }
}
