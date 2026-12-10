//! L2: entropy coding module.

pub mod ast;

use crate::ast::{Ir, Program};
use crate::error::Error;

/// Replaces `%code` / `%symbols` with plain emitters.
pub fn lower(p: &mut Program) -> Result<(), Error> {
    for s in &p.streams {
        for ir in &s.items {
            match ir {
                Ir::Code(c) => return Err(Error::new(c.loc.clone(), "%code is not implemented yet")),
                Ir::Symbols(c) => return Err(Error::new(c.loc.clone(), "%symbols is not implemented yet")),
                _ => {}
            }
        }
    }
    Ok(())
}
