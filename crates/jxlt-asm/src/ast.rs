//! Flattened program representation produced by the parser.

use crate::error::Loc;
use crate::entropy::ast::{CodeDecl, SymbolsDecl};

pub type LabelId = usize;
pub type StreamId = usize;

/// One of the four U32 distributions: `c` (constant) or `u<n>+<off>`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Dist {
    pub bits: u32,
    pub offset: u64,
}

impl Dist {
    pub fn max(&self) -> u64 {
        self.offset + ((1u64 << self.bits) - 1)
    }

    pub fn fits(&self, v: i128) -> bool {
        v >= self.offset as i128 && v <= self.max() as i128
    }
}

/// An encoding without its value: what `%def` and `%field` bind.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Tmpl {
    U(u32),
    Be(u32),
    U32 { dists: [Dist; 4], sel: Option<u8> },
    U64 { sel: Option<u8>, extra: Option<u8> },
    F16,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Func {
    Start,
    End,
    Bits,
    Bytes,
}

#[derive(Debug, Clone)]
pub enum Expr {
    Lit(i128),
    Neg(Box<Expr>),
    Bin(char, Box<Expr>, Box<Expr>),
    Label(Func, LabelId),
    Zz(Box<Expr>),
}

#[derive(Debug, Clone)]
pub enum Value {
    Lit(i128),
    Expr(Box<Expr>),
}

#[derive(Debug, Clone)]
pub enum Emit {
    U { n: u32, v: Value },
    Bits(Vec<bool>),
    Bytes(Vec<u8>),
    Be { nbytes: u32, v: Value },
    Align,
    U32 { dists: [Dist; 4], sel: Option<u8>, v: Value },
    U64 { sel: Option<u8>, extra: Option<u8>, v: Value },
    F16(u16),
}

#[derive(Debug, Clone)]
pub enum Bound {
    Byte(u64),
    Label(LabelId),
    End,
}

#[derive(Debug, Clone)]
pub enum Ir {
    Emit(Emit, Loc),
    Start(LabelId),
    End(LabelId),
    /// Asserts the current position, in bits.
    Pos(u64, Loc),
    Splice { stream: StreamId, from: Bound, to: Bound, loc: Loc },
    Code(Box<CodeDecl>),
    Symbols(Box<SymbolsDecl>),
}

#[derive(Debug, Default)]
pub struct Label {
    pub name: String,
    pub defined: Option<Loc>,
    pub first_use: Option<Loc>,
}

#[derive(Debug)]
pub struct Stream {
    pub name: String,
    pub defined: Option<Loc>,
    pub first_use: Option<Loc>,
    pub items: Vec<Ir>,
    pub labels: Vec<Label>,
}

#[derive(Debug)]
pub struct Program {
    pub streams: Vec<Stream>,
    pub output: StreamId,
}
