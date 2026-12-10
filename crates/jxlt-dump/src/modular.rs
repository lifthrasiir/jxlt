//! Modular image decoding (GlobalModular and per-group modular streams).

use crate::sections::FrameState;
use crate::trace::{R, Reader};

/// Modular state shared across the sections of a frame (global tree and
/// code, channel list after transforms, ...).
#[derive(Debug, Default)]
pub struct GlobalState {}

pub fn global(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.unsupported("GlobalModular is not implemented yet")
}

pub fn lf_group(r: &mut Reader, _st: &mut FrameState, _group: u64) -> R<()> {
    r.unsupported("modular LfGroup is not implemented yet")
}

pub fn pass_group(r: &mut Reader, _st: &mut FrameState, _pass: u32, _group: u64) -> R<()> {
    r.unsupported("modular PassGroup is not implemented yet")
}
