//! LfGlobal image features: patches, splines and noise.

use crate::entropy::{Code, Stream};
use crate::sections::FrameState;
use crate::trace::{R, Reader};

fn unpack_signed(v: u32) -> i64 {
    (v >> 1) as i64 ^ -((v & 1) as i64)
}

// Patch dictionary contexts.
const NUM_REF_PATCH: u32 = 0;
const REFERENCE_FRAME: u32 = 1;
const PATCH_SIZE: u32 = 2;
const PATCH_REF_POSITION: u32 = 3;
const PATCH_POSITION: u32 = 4;
const PATCH_BLEND_MODE: u32 = 5;
const PATCH_OFFSET: u32 = 6;
const PATCH_COUNT: u32 = 7;
const PATCH_ALPHA_CHANNEL: u32 = 8;
const PATCH_CLAMP: u32 = 9;
const NUM_PATCH_CONTEXTS: u32 = 10;

const BLEND_MODES: [&str; 8] =
    ["None", "Replace", "Add", "Mul", "BlendAbove", "BlendBelow", "AlphaWeightedAddAbove", "AlphaWeightedAddBelow"];

pub fn patches(r: &mut Reader, st: &mut FrameState) -> R<()> {
    r.begin("Patches");
    let num_ec = st.img.extra.len() as u64;
    let (xsize, ysize) = (st.f.xsize_padded, st.f.ysize_padded);
    let code = Code::parse(r, NUM_PATCH_CONTEXTS)?;
    let mut s = Stream::begin(&code, r)?;
    let num_ref = s.read(r, NUM_REF_PATCH)? as u64;
    r.note_sym("num_ref_patch");
    let max_ref_patches = 1024 + xsize * ysize / 4;
    let max_patches = max_ref_patches * 4;
    let max_blending_infos = max_patches * 4;
    if num_ref > max_ref_patches {
        return r.invalid("too many patches in dictionary");
    }
    let stride = num_ec + 1;
    let mut total = 0u64;
    let mut next_size = 1u64;
    for id in 0..num_ref {
        let rf = s.read(r, REFERENCE_FRAME)?;
        r.note_sym(&format!("ref{id}.ref"));
        let Some(rfr) = st.refs.get(rf as usize).copied().flatten() else {
            return r.invalid("invalid reference frame ID");
        };
        if !rfr.before_ct {
            return r.invalid("patches cannot use frames saved post color transforms");
        }
        let x0 = s.read(r, PATCH_REF_POSITION)? as u64;
        r.note_sym(&format!("ref{id}.x0"));
        let y0 = s.read(r, PATCH_REF_POSITION)? as u64;
        r.note_sym(&format!("ref{id}.y0"));
        let pw = s.read(r, PATCH_SIZE)? as u64 + 1;
        r.note_sym(&format!("ref{id}.xsize-1"));
        let ph = s.read(r, PATCH_SIZE)? as u64 + 1;
        r.note_sym(&format!("ref{id}.ysize-1"));
        if pw > rfr.xsize || ph > rfr.ysize || x0 > rfr.xsize - pw || y0 > rfr.ysize - ph {
            return r.invalid("invalid position specified in reference frame");
        }
        let count = s.read(r, PATCH_COUNT)? as u64;
        r.note_sym(&format!("ref{id}.count-1"));
        if count > max_patches {
            return r.invalid("too many patches in dictionary");
        }
        let count = count + 1;
        total += count;
        if total > max_patches {
            return r.invalid("too many patches in dictionary");
        }
        if next_size < total {
            next_size = (next_size * 2).min(max_patches);
        }
        if next_size * stride > max_blending_infos {
            return r.invalid("too many patches in dictionary");
        }
        let choose_alpha = num_ec > 1;
        let (mut px, mut py) = (0i64, 0i64);
        for i in 0..count {
            if i == 0 {
                px = s.read(r, PATCH_POSITION)? as i64;
                r.note_sym(&format!("ref{id}.x"));
                py = s.read(r, PATCH_POSITION)? as i64;
                r.note_sym(&format!("ref{id}.y"));
            } else {
                let dx = unpack_signed(s.read(r, PATCH_OFFSET)?);
                r.note_sym(&format!("dx={dx}"));
                if px + dx < 0 {
                    return r.invalid("invalid patch: negative x coordinate");
                }
                px += dx;
                let dy = unpack_signed(s.read(r, PATCH_OFFSET)?);
                r.note_sym(&format!("dy={dy}"));
                if py + dy < 0 {
                    return r.invalid("invalid patch: negative y coordinate");
                }
                py += dy;
            }
            if pw > xsize || ph > ysize || px as u64 > xsize - pw || py as u64 > ysize - ph {
                return r.invalid("invalid patch position");
            }
            for j in 0..stride {
                let mode = s.read(r, PATCH_BLEND_MODE)?;
                let Some(name) = BLEND_MODES.get(mode as usize) else {
                    return r.invalid(format!("invalid patch blend mode {mode}"));
                };
                r.note_sym(&format!("ch{j}:{name}"));
                let uses_alpha = mode >= 4;
                if uses_alpha && choose_alpha {
                    let a = s.read(r, PATCH_ALPHA_CHANNEL)?;
                    r.note_sym("alpha_channel");
                    if a as u64 >= num_ec {
                        return r.invalid(format!("invalid alpha channel for blending: {a} out of {num_ec}"));
                    }
                }
                if uses_alpha || mode == 3 {
                    s.read(r, PATCH_CLAMP)?;
                    r.note_sym("clamp");
                }
            }
        }
        r.note(format!("patch ref {id}: {pw}x{ph} at ({x0},{y0}), {count} positions"));
    }
    s.finish(r)?;
    r.end();
    Ok(())
}

// Spline contexts.
const QUANTIZATION_ADJUSTMENT: u32 = 0;
const STARTING_POSITION: u32 = 1;
const NUM_SPLINES: u32 = 2;
const NUM_CONTROL_POINTS: u32 = 3;
const CONTROL_POINTS: u32 = 4;
const DCT: u32 = 5;
const NUM_SPLINE_CONTEXTS: u32 = 6;

const MAX_NUM_CONTROL_POINTS: u64 = 1 << 20;

pub fn splines(r: &mut Reader, st: &mut FrameState) -> R<()> {
    r.begin("Splines");
    let code = Code::parse(r, NUM_SPLINE_CONTEXTS)?;
    let mut s = Stream::begin(&code, r)?;
    let num_splines = s.read(r, NUM_SPLINES)? as u64;
    r.note_sym("num_splines-1");
    let max_control_points = MAX_NUM_CONTROL_POINTS.min(st.f.xsize * st.f.ysize / 2);
    if num_splines + 1 > max_control_points {
        return r.invalid(format!("too many splines: {num_splines}"));
    }
    let num_splines = num_splines + 1;
    let (mut lx, mut ly) = (0i64, 0i64);
    for i in 0..num_splines {
        let dx = s.read(r, STARTING_POSITION)?;
        r.note_sym(&format!("spline{i}.dx"));
        let dy = s.read(r, STARTING_POSITION)?;
        r.note_sym(&format!("spline{i}.dy"));
        let (x, y) = if i == 0 { (dx as i64, dy as i64) } else { (unpack_signed(dx) + lx, unpack_signed(dy) + ly) };
        const LIMIT: i64 = 1 << 23;
        if x >= LIMIT || x <= -LIMIT || y >= LIMIT || y <= -LIMIT {
            return r.invalid("spline coordinates out of bounds");
        }
        r.note_sym(&format!("point=({x},{y})"));
        lx = x;
        ly = y;
    }
    let adj = unpack_signed(s.read(r, QUANTIZATION_ADJUSTMENT)?);
    r.note_sym(&format!("quantization_adjustment={adj}"));
    let mut total_cp = num_splines;
    for i in 0..num_splines {
        let n = s.read(r, NUM_CONTROL_POINTS)? as u64;
        r.note_sym(&format!("spline{i}.num_control_points"));
        if n > max_control_points {
            return r.invalid(format!("too many control points: {n}"));
        }
        total_cp += n;
        if total_cp > max_control_points {
            return r.invalid(format!("too many control points: {total_cp}"));
        }
        const DELTA_LIMIT: i64 = 1 << 30;
        for _ in 0..n {
            for _ in 0..2 {
                let v = unpack_signed(s.read(r, CONTROL_POINTS)?);
                r.note_sym(&format!("delta={v}"));
                if v >= DELTA_LIMIT || v <= -DELTA_LIMIT {
                    return r.invalid("spline delta-delta is out of bounds");
                }
            }
        }
        // Three color DCTs followed by the sigma DCT.
        for _ in 0..4 * 32 {
            let v = unpack_signed(s.read(r, DCT)?);
            r.note_sym(&format!("dct={v}"));
            if v == i32::MIN as i64 {
                return r.invalid("the weird number in spline DCT");
            }
        }
    }
    s.finish(r)?;
    r.end();
    Ok(())
}

pub fn noise(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.begin("Noise");
    for _ in 0..8 {
        let v = r.bits_dec(10, "lut")?;
        r.note(format!("{}", v as f64 / 1024.0));
    }
    r.end();
    Ok(())
}
