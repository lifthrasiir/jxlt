//! LfGlobal image features: patches, splines and noise.

use crate::sections::FrameState;
use crate::trace::{R, Reader};

pub fn patches(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.unsupported("patches are not implemented yet")
}

pub fn splines(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.unsupported("splines are not implemented yet")
}

pub fn noise(r: &mut Reader, _st: &mut FrameState) -> R<()> {
    r.unsupported("noise is not implemented yet")
}
