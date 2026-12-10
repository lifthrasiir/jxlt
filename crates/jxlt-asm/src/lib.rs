//! JXLT assembler: turns the textual representation back into bits.
//!
//! The core (L0/L1/L1+) knows only field *encodings*, never bundle schemas.

pub mod ast;
pub mod bits;
pub mod entropy;
pub mod error;
pub mod f16;
mod layout;
mod lexer;
mod parser;
pub mod prelude;

pub use error::Error;
pub use layout::{Options, fmt_pos};
pub use parser::PreludeTables;

/// Assembles a JXLT document and returns the bytes of its output stream.
pub fn assemble(file: &str, src: &str, opts: &Options) -> Result<Vec<u8>, Error> {
    let mut p = parser::parse(file, src)?;
    entropy::lower(&mut p)?;
    let mut outs = layout::assemble(&p, opts)?;
    Ok(std::mem::take(&mut outs[p.output]))
}

/// Loads a standard prelude's tables.
pub fn prelude_tables(name: &str) -> Result<PreludeTables, Error> {
    parser::prelude_tables(name)
}
