//! Parsed form of `%code` and `%symbols`.

use crate::ast::{Emit, Ir, LabelId};
use crate::error::Loc;

#[derive(Debug, Clone, PartialEq)]
pub enum KeyValue {
    Int(i128),
    Ident(String),
    /// `(a, b, c)`
    Tuple(Vec<i128>),
    /// `[a b c]`
    List(Vec<i128>),
}

#[derive(Debug, Clone)]
pub struct Key {
    pub name: String,
    pub index: Option<u32>,
    pub value: KeyValue,
    pub loc: Loc,
}

#[derive(Debug, Clone)]
pub struct CodeDecl {
    /// The label naming this code; it also spans the header bits.
    pub label: LabelId,
    pub loc: Loc,
    pub keys: Vec<Key>,
    /// `%code frozen { keys } { items }`: header bits given verbatim.
    pub frozen: Option<Vec<Ir>>,
}

#[derive(Debug, Clone)]
pub enum SymVal {
    Int(u64),
    /// LZ77 copy: (length, raw distance value).
    Lz(u64, u64),
}

#[derive(Debug, Clone)]
pub enum SymElem {
    Sym { ctx: u32, val: SymVal, loc: Loc },
    Raw(Emit, Loc),
}

#[derive(Debug, Clone)]
pub struct SymbolsDecl {
    pub code: LabelId,
    pub loc: Loc,
    pub elems: Vec<SymElem>,
}
