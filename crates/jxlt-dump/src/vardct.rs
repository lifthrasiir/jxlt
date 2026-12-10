//! VarDCT-specific section contents.

use crate::sections::FrameState;
use crate::trace::{R, Reader};

/// VarDCT state shared across the sections of a frame (block context map,
/// quantizer, HF metadata, coefficient orders, HF histograms, ...).
#[derive(Debug, Default)]
pub struct GlobalState {}

pub fn lf_global(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.unsupported("VarDCT LfGlobal is not implemented yet")
}

pub fn lf_coefficients(r: &mut Reader, _st: &mut FrameState, _group: u64) -> R<()> {
    r.unsupported("VarDCT LF coefficients are not implemented yet")
}

pub fn hf_metadata(r: &mut Reader, _st: &mut FrameState, _group: u64) -> R<()> {
    r.unsupported("VarDCT HF metadata is not implemented yet")
}

pub fn hf_global(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.unsupported("VarDCT HfGlobal is not implemented yet")
}

pub fn pass_group(r: &mut Reader, _st: &mut FrameState, _pass: u32, _group: u64) -> R<()> {
    r.unsupported("VarDCT PassGroup is not implemented yet")
}
