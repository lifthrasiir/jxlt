//! Section contents: LfGlobal, LfGroup, HfGlobal and PassGroup.
//!
//! Sections are parsed in logical order (later sections depend on state
//! decoded from earlier ones) but printed in physical order.

use crate::features;
use crate::frame::{FLAG_NOISE, FLAG_PATCHES, FLAG_SPLINES, FLAG_USE_DC_FRAME, FrameInfo};
use crate::headers::ImageInfo;
use crate::modular;
use crate::trace::{R, Reader};
use crate::vardct;

/// State carried between the sections of one frame.
/// A frame saved for referencing (`reference_frames[i]`).
#[derive(Debug, Clone, Copy)]
pub struct RefFrame {
    pub xsize: u64,
    pub ysize: u64,
    /// Saved before the color transform (`ib_is_in_xyb`); only such frames
    /// can be used by patches.
    pub before_ct: bool,
    /// Origin in the image (nonzero only for frames saved with their crop).
    pub x0: i64,
    pub y0: i64,
}

pub struct FrameState<'a> {
    pub img: &'a ImageInfo,
    pub f: &'a FrameInfo,
    pub refs: [Option<RefFrame>; 4],
    /// Set when LfGlobal could not be parsed: nothing else can be.
    pub lf_global_failed: bool,
    /// Spline area inputs, checked at the end of LfGlobal.
    pub spline_area: Option<features::SplineArea>,
    /// LfChannelCorrelation's base_correlation_x/_b (the defaults if absent).
    pub cfl_base: (f32, f32),
    /// The color correlation map is what JPEG reconstruction needs.
    pub cfl_jpeg_ok: bool,
    /// Some Y coefficient is out of the range JPEG can hold.
    pub jpeg_coeff_overflow: bool,
    pub modular: modular::GlobalState,
    pub vardct: vardct::GlobalState,
}

impl<'a> FrameState<'a> {
    pub fn new(img: &'a ImageInfo, f: &'a FrameInfo, refs: [Option<RefFrame>; 4]) -> Self {
        FrameState {
            img,
            f,
            refs,
            lf_global_failed: false,
            spline_area: None,
            cfl_base: (0.0, 1.0),
            cfl_jpeg_ok: false,
            jpeg_coeff_overflow: false,
            modular: Default::default(),
            vardct: Default::default(),
        }
    }
}

/// Parses the section with the given logical index.
pub fn section(r: &mut Reader, st: &mut FrameState, logical: u64) -> R<()> {
    let f = st.f;
    if f.num_groups == 1 && f.num_passes == 1 {
        // A single section holds everything, back to back.
        r.begin("LfGlobal");
        lf_global(r, st)?;
        r.end();
        r.begin("LfGroup");
        r.note("group=0");
        lf_group(r, st, 0)?;
        r.end();
        r.begin("HfGlobal");
        hf_global(r, st)?;
        r.end();
        r.begin("PassGroup");
        r.note("pass=0 group=0");
        pass_group(r, st, 0, 0)?;
        r.end();
        return Ok(());
    }
    if logical != 0 && st.lf_global_failed {
        return Err(crate::trace::Error::Unsupported { at: r.pos(), msg: "depends on LfGlobal, which failed".into() });
    }
    let ndc = f.num_dc_groups;
    if logical == 0 {
        lf_global(r, st)
    } else if logical <= ndc {
        lf_group(r, st, logical - 1)
    } else if logical == ndc + 1 {
        hf_global(r, st)
    } else {
        let k = logical - ndc - 2;
        pass_group(r, st, (k / f.num_groups) as u32, k % f.num_groups)
    }
}

fn lf_channel_dequantization(r: &mut Reader) -> R<()> {
    r.begin("LfChannelDequantization");
    if !r.bool("all_default")? {
        for _ in 0..3 {
            // libjxl rejects non-finite values and (after scaling by
            // 1/128) values that are nearly zero or negative.
            if vardct::f16(r, "m_lf_unscaled")? / 128.0 < 1e-8 {
                return r.invalid("Invalid dc_quant: coefficient is too small.");
            }
        }
    }
    r.end();
    Ok(())
}

fn lf_global(r: &mut Reader, st: &mut FrameState) -> R<()> {
    let flags = st.f.flags;
    if flags & FLAG_PATCHES != 0 {
        features::patches(r, st)?;
    }
    if flags & FLAG_SPLINES != 0 {
        features::splines(r, st)?;
    }
    if flags & FLAG_NOISE != 0 {
        features::noise(r, st)?;
    }
    lf_channel_dequantization(r)?;
    if !st.f.modular {
        vardct::lf_global(r, st)?;
    }
    // The spline area estimate uses the color correlation.
    if let Some(a) = st.spline_area.take()
        && let Err(e) = a.check(st.cfl_base.0, st.cfl_base.1)
    {
        return r.invalid(e);
    }
    modular::global(r, st)
}

fn lf_group(r: &mut Reader, st: &mut FrameState, group: u64) -> R<()> {
    let vardct = !st.f.modular;
    if vardct && st.f.flags & FLAG_USE_DC_FRAME == 0 {
        vardct::lf_coefficients(r, st, group)?;
    }
    modular::lf_group(r, st, group)?;
    if vardct {
        vardct::hf_metadata(r, st, group)?;
    }
    Ok(())
}

fn hf_global(r: &mut Reader, st: &mut FrameState) -> R<()> {
    if !st.f.modular {
        vardct::hf_global(r, st)?;
    }
    Ok(())
}

fn pass_group(r: &mut Reader, st: &mut FrameState, pass: u32, group: u64) -> R<()> {
    if !st.f.modular {
        vardct::pass_group(r, st, pass, group)?;
    }
    modular::pass_group(r, st, pass, group)
}
