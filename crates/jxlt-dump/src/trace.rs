//! Tracing bit reader: every read is recorded as a token, so the printed
//! text accounts for every bit of the input.

use jxlt_asm::ast::Dist;

/// How a field was encoded, with the exact degrees of freedom observed.
#[derive(Debug, Clone, PartialEq)]
pub enum Enc {
    U(u32),
    U32 { dists: [Dist; 4], sel: u8 },
    U64 { sel: u8, extra: u8 },
    F16,
    Be(u32),
    /// Bytes printed as a string or hex string.
    Bytes(Vec<u8>),
    /// A variable-length code, printed as its bits in stream order; the
    /// value is the decoded meaning.
    Code { pos: u64, nbits: u64 },
}

/// One bit-carrying part of an entropy-coded symbol.
#[derive(Debug, Clone, PartialEq)]
pub enum Part {
    /// Prefix codeword, in stream order.
    Bits { pos: u64, nbits: u64 },
    /// ANS refill or hybrid-uint extra bits.
    U { n: u32, v: u64 },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Disp {
    Dec,
    Hex,
    Bool,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Val {
    Lit(u64),
    /// An expression (without the leading `=`) known to evaluate to the value.
    Expr(String, u64),
}

impl Val {
    pub fn get(&self) -> u64 {
        match self {
            Val::Lit(v) | Val::Expr(_, v) => *v,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Tok {
    Begin { name: String, label: Option<String>, annots: Vec<String>, pos: u64 },
    End,
    Field { name: String, enc: Enc, val: Val, disp: Disp, annots: Vec<String>, pos: u64 },
    /// Bits copied verbatim from the input.
    Raw { pos: u64, nbits: u64 },
    /// Zero padding to a byte boundary.
    Align { pos: u64 },
    Annot(String),
    /// A zero-length label.
    Point(String),
    Splice { stream: String, from: u64, to: Option<u64> },
    /// An entropy-coded symbol (frozen form). `live` is its value for the
    /// live form; `None` for values produced by an LZ77 copy.
    Sym { annot: String, parts: Vec<Part>, ctx: u32, live: Option<LiveSym>, label: String },
    /// Structure of entropy-coded data, for the live form. Not printed.
    Mark(Mark),
    /// Live form of an entropy code header; `frozen` keeps the header bits.
    LiveCode { label: String, keys: String, frozen: Option<Vec<Tok>> },
    /// Live form of one symbol stream.
    LiveSymbols { label: String, ctx: Option<u32>, lines: Vec<String> },
    /// A non-emitting alternative interpretation, shown as hex bytes.
    View { name: String, bytes: Vec<u8> },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiveSym {
    Val(u64),
    /// LZ77 copy: (length, raw distance value).
    Lz(u64, u64),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mark {
    CodeBegin { id: usize, pos: u64 },
    CodeEnd { pos: u64 },
    StreamBegin { code: usize, pos: u64 },
    StreamEnd { pos: u64 },
}

#[derive(Debug, Clone)]
pub enum Error {
    /// Read past the current limit.
    Eof { at: u64, want: u64, limit: u64 },
    Invalid { at: u64, msg: String },
    /// Valid as far as we know, but the dumper cannot interpret it yet.
    Unsupported { at: u64, msg: String },
}

impl Error {
    pub fn describe(&self) -> String {
        match self {
            Error::Eof { at, want, limit } => {
                format!("read of {want} bits at {} runs past the end at {}", fmt_pos(*at), fmt_pos(*limit))
            }
            Error::Invalid { at, msg } | Error::Unsupported { at, msg } => format!("{msg} (at {})", fmt_pos(*at)),
        }
    }

    pub fn at(&self) -> u64 {
        match self {
            Error::Eof { at, .. } | Error::Invalid { at, .. } | Error::Unsupported { at, .. } => *at,
        }
    }
}

pub type R<T> = Result<T, Error>;

pub fn fmt_pos(bits: u64) -> String {
    jxlt_asm::fmt_pos(bits)
}

pub const fn d(bits: u32, offset: u64) -> Dist {
    Dist { bits, offset }
}

pub const fn c(v: u64) -> Dist {
    Dist { bits: 0, offset: v }
}

pub const ENUM: [Dist; 4] = [c(0), c(1), d(4, 2), d(6, 18)];

#[derive(Debug, Clone, Copy)]
pub struct Checkpoint {
    pos: u64,
    ntoks: usize,
}

pub struct Reader<'a> {
    data: &'a [u8],
    pos: u64,
    limit: u64,
    pub toks: Vec<Tok>,
    /// Every entropy code parsed, by id (see `Mark::CodeBegin`).
    pub codes: Vec<Option<crate::entropy::Code>>,
    /// The `jbrd` box of a container, for checks that need the codestream.
    pub jbrd: Option<crate::jbrd::Info>,
    /// What the first frame says about JPEG reconstruction.
    pub jpeg_frame: Option<crate::jbrd::FrameFacts>,
    /// Reads past the limit give zero bits instead of failing, as libjxl's
    /// bit reader does; the caller checks `pos() > limit()` afterwards.
    pub zero_fill: bool,
}

impl<'a> Reader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Reader { data, pos: 0, limit: 8 * data.len() as u64, toks: Vec::new(), codes: Vec::new(), jbrd: None, jpeg_frame: None, zero_fill: false }
    }

    pub fn data(&self) -> &'a [u8] {
        self.data
    }

    pub fn pos(&self) -> u64 {
        self.pos
    }

    pub fn limit(&self) -> u64 {
        self.limit
    }

    pub fn total_bits(&self) -> u64 {
        8 * self.data.len() as u64
    }

    /// Sets the read limit, returning the previous one.
    pub fn set_limit(&mut self, limit: u64) -> u64 {
        let l = limit.min(self.total_bits());
        std::mem::replace(&mut self.limit, l)
    }

    pub fn checkpoint(&self) -> Checkpoint {
        Checkpoint { pos: self.pos, ntoks: self.toks.len() }
    }

    pub fn rollback(&mut self, cp: Checkpoint) {
        self.pos = cp.pos;
        self.toks.truncate(cp.ntoks);
    }

    pub fn invalid<T>(&self, msg: impl Into<String>) -> R<T> {
        Err(Error::Invalid { at: self.pos, msg: msg.into() })
    }

    pub fn unsupported<T>(&self, msg: impl Into<String>) -> R<T> {
        Err(Error::Unsupported { at: self.pos, msg: msg.into() })
    }

    /// Removes and returns the tokens recorded since `cp`.
    pub fn take_since(&mut self, cp: Checkpoint) -> Vec<Tok> {
        self.toks.split_off(cp.ntoks)
    }

    pub fn peek_bit(&self, at: u64) -> bool {
        self.data[(at / 8) as usize] >> (at % 8) & 1 != 0
    }

    /// Reads `n` bits without recording a token.
    pub fn read_untraced(&mut self, n: u32) -> R<u64> {
        debug_assert!(n <= 64);
        let mut n_in = n;
        if self.pos + n as u64 > self.limit {
            if !self.zero_fill {
                return Err(Error::Eof { at: self.pos, want: n as u64, limit: self.limit });
            }
            n_in = self.limit.saturating_sub(self.pos) as u32;
        }
        let mut v = 0u64;
        let mut i = 0;
        while i < n_in {
            let p = self.pos + i as u64;
            let byte = self.data[(p / 8) as usize] as u64;
            let off = (p % 8) as u32;
            let take = (8 - off).min(n_in - i);
            v |= ((byte >> off) & ((1 << take) - 1)) << i;
            i += take;
        }
        self.pos += n as u64;
        Ok(v)
    }

    fn push_field(&mut self, name: &str, enc: Enc, val: u64, disp: Disp, pos: u64) {
        self.toks.push(Tok::Field { name: name.into(), enc, val: Val::Lit(val), disp, annots: Vec::new(), pos });
    }

    pub fn bits(&mut self, n: u32, name: &str) -> R<u64> {
        if n == 0 {
            return Ok(0);
        }
        let pos = self.pos;
        let v = self.read_untraced(n)?;
        self.push_field(name, Enc::U(n), v, if n >= 16 { Disp::Hex } else { Disp::Dec }, pos);
        Ok(v)
    }

    pub fn bits_dec(&mut self, n: u32, name: &str) -> R<u64> {
        if n == 0 {
            return Ok(0);
        }
        let v = self.bits(n, name)?;
        self.set_disp(Disp::Dec);
        Ok(v)
    }

    pub fn bool(&mut self, name: &str) -> R<bool> {
        let pos = self.pos;
        let v = self.read_untraced(1)?;
        self.push_field(name, Enc::U(1), v, Disp::Bool, pos);
        Ok(v != 0)
    }

    pub fn u32(&mut self, dists: [Dist; 4], name: &str) -> R<u32> {
        let pos = self.pos;
        let sel = self.read_untraced(2)? as u8;
        let dd = dists[sel as usize];
        let raw = if dd.bits > 0 { self.read_untraced(dd.bits)? } else { 0 };
        let v = dd.offset + raw;
        self.push_field(name, Enc::U32 { dists, sel }, v, Disp::Dec, pos);
        // A U32 field yields a 32-bit value; the offsets can overflow it.
        if v > u32::MAX as u64 {
            return self.invalid(format!("U32 value {v} of `{name}` overflows 32 bits"));
        }
        Ok(v as u32)
    }

    pub fn enum_(&mut self, name: &str) -> R<u32> {
        self.u32(ENUM, name)
    }

    pub fn u64(&mut self, name: &str) -> R<u64> {
        let pos = self.pos;
        let sel = self.read_untraced(2)? as u8;
        let (v, extra) = match sel {
            0 => (0, 0),
            1 => (1 + self.read_untraced(4)?, 0),
            2 => (17 + self.read_untraced(8)?, 0),
            _ => {
                let mut v = self.read_untraced(12)?;
                let mut shift = 12;
                let mut k = 0u8;
                while self.read_untraced(1)? == 1 {
                    k += 1;
                    if shift == 60 {
                        v |= self.read_untraced(4)? << 60;
                        break;
                    }
                    v |= self.read_untraced(8)? << shift;
                    shift += 8;
                }
                (v, k)
            }
        };
        self.push_field(name, Enc::U64 { sel, extra }, v, Disp::Dec, pos);
        Ok(v)
    }

    /// Reads an F16 the way libjxl's `F16Coder::Read` does: infinity and
    /// NaN are errors.
    pub fn f16(&mut self, name: &str) -> R<f32> {
        let pos = self.pos;
        let v = self.read_untraced(16)? as u16;
        self.push_field(name, Enc::F16, v as u64, Disp::Dec, pos);
        if (v >> 10) & 0x1f == 31 {
            return self.invalid("F16 infinity or NaN are not supported");
        }
        Ok(f16_value(v))
    }

    /// Runs `f` (which reads untraced) and records the bits it consumed as
    /// one coded field whose value is the closure's result.
    pub fn coded<T: Into<u64> + Copy>(&mut self, name: &str, f: impl FnOnce(&mut Self) -> R<T>) -> R<T> {
        let pos = self.pos;
        let v = f(self)?;
        let nbits = self.pos - pos;
        self.push_field(name, Enc::Code { pos, nbits }, v.into(), Disp::Dec, pos);
        Ok(v)
    }

    /// Appends text to the annotation of the most recent symbol.
    pub fn note_sym(&mut self, s: &str) {
        if let Some(Tok::Sym { annot, label, .. }) = self.toks.last_mut() {
            annot.push(' ');
            annot.push_str(s);
            if !label.is_empty() {
                label.push(' ');
            }
            label.push_str(s);
        }
    }

    /// Reads `n` bytes as one string-like field.
    pub fn bytes(&mut self, n: usize, name: &str) -> R<Vec<u8>> {
        let pos = self.pos;
        if self.pos + 8 * n as u64 > self.limit {
            return Err(Error::Eof { at: self.pos, want: 8 * n as u64, limit: self.limit });
        }
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_untraced(8)? as u8);
        }
        self.push_field(name, Enc::Bytes(out.clone()), 0, Disp::Dec, pos);
        Ok(out)
    }

    /// Big-endian integer of `n` bytes.
    pub fn be(&mut self, n: u32, name: &str) -> R<u64> {
        let pos = self.pos;
        let mut v = 0u64;
        if self.pos + 8 * n as u64 > self.limit {
            return Err(Error::Eof { at: self.pos, want: 8 * n as u64, limit: self.limit });
        }
        for _ in 0..n {
            v = v << 8 | self.read_untraced(8)?;
        }
        self.push_field(name, Enc::Be(n), v, Disp::Dec, pos);
        Ok(v)
    }

    /// Reads padding up to a byte boundary. A zero-width `align` is still
    /// recorded: it keeps the layout of hand-edited text robust.
    pub fn align(&mut self) -> R<()> {
        let pos = self.pos;
        let n = ((8 - pos % 8) % 8) as u32;
        let v = if n == 0 { 0 } else { self.read_untraced(n)? };
        if v == 0 {
            self.toks.push(Tok::Align { pos });
        } else {
            self.toks.push(Tok::Raw { pos, nbits: n as u64 });
            self.annot("!nonzero-pad");
        }
        Ok(())
    }

    /// Records `nbits` of uninterpreted bits.
    pub fn raw(&mut self, nbits: u64) -> R<()> {
        if self.pos.checked_add(nbits).is_none_or(|e| e > self.limit) {
            return Err(Error::Eof { at: self.pos, want: nbits, limit: self.limit });
        }
        if nbits > 0 {
            self.toks.push(Tok::Raw { pos: self.pos, nbits });
            self.pos += nbits;
        }
        Ok(())
    }

    /// Records everything up to the limit as raw bits.
    pub fn raw_to_limit(&mut self) {
        let n = self.limit - self.pos;
        self.raw(n).unwrap();
    }

    pub fn begin(&mut self, name: &str) {
        self.toks.push(Tok::Begin { name: name.into(), label: None, annots: Vec::new(), pos: self.pos });
    }

    pub fn begin_labeled(&mut self, name: &str, label: String, annots: Vec<String>) {
        self.toks.push(Tok::Begin { name: name.into(), label: Some(label), annots, pos: self.pos });
    }

    pub fn end(&mut self) {
        self.toks.push(Tok::End);
    }

    pub fn annot(&mut self, s: impl Into<String>) {
        self.toks.push(Tok::Annot(s.into()));
    }

    /// Adds an annotation to the most recent field or block.
    pub fn note(&mut self, s: impl Into<String>) {
        for t in self.toks.iter_mut().rev() {
            match t {
                Tok::Field { annots, .. } | Tok::Begin { annots, .. } => {
                    annots.push(s.into());
                    return;
                }
                _ => {}
            }
        }
    }

    pub fn set_disp(&mut self, d: Disp) {
        if let Some(Tok::Field { disp, .. }) = self.toks.last_mut() {
            *disp = d;
        }
    }

    /// Index of the last token, for later patching (e.g. TOC expressions).
    pub fn last_index(&self) -> usize {
        self.toks.len() - 1
    }

    pub fn push(&mut self, t: Tok) {
        self.toks.push(t);
    }

    /// Bits remaining before the limit.
    pub fn remaining(&self) -> u64 {
        self.limit - self.pos
    }

    /// Moves the position without recording (used by callers that
    /// account for the bits themselves).
    pub fn seek(&mut self, pos: u64) {
        self.pos = pos;
    }
}

/// Formats a list compactly, collapsing runs (`0*41`).
pub fn compact_list<T: PartialEq + std::fmt::Display>(v: &[T]) -> String {
    let mut parts = Vec::new();
    let mut i = 0;
    while i < v.len() {
        let mut j = i + 1;
        while j < v.len() && v[j] == v[i] {
            j += 1;
        }
        if j - i >= 3 {
            parts.push(format!("{}*{}", v[i], j - i));
        } else {
            for x in &v[i..j] {
                parts.push(x.to_string());
            }
        }
        i = j;
    }
    format!("[{}]", parts.join(" "))
}

/// The value of a finite F16 bit pattern.
pub fn f16_value(v: u16) -> f32 {
    let sign = if v >> 15 != 0 { -1.0 } else { 1.0 };
    let exp = ((v >> 10) & 0x1f) as i32;
    let mant = (v & 0x3ff) as f32;
    if exp == 0 { sign * mant / 1024.0 / 16384.0 } else { sign * (1.0 + mant / 1024.0) * 2f32.powi(exp - 15) }
}
