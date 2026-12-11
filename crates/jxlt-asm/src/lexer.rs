//! On-demand tokenizer. The parser drives it, and a few constructs
//! (annotations, views, positions, f16 literals) are scanned in raw mode.

use crate::error::{Error, Loc};

#[derive(Debug, Clone, PartialEq)]
pub enum Tok {
    Ident(String),
    Int(i128),
    /// `"..."`: UTF-8 bytes.
    Str(Vec<u8>),
    /// `x"..."`: hex bytes.
    Hex(Vec<u8>),
    /// `b"..."`: bits in stream order.
    Bits(Vec<bool>),
    Punct(char),
    Eof,
}

impl Tok {
    pub fn describe(&self) -> String {
        match self {
            Tok::Ident(s) => format!("identifier `{s}`"),
            Tok::Int(v) => format!("integer `{v}`"),
            Tok::Str(_) => "string".into(),
            Tok::Hex(_) => "hex string".into(),
            Tok::Bits(_) => "bit string".into(),
            Tok::Punct(c) => format!("`{c}`"),
            Tok::Eof => "end of input".into(),
        }
    }
}

pub struct Lexer<'a> {
    src: &'a [u8],
    pos: usize,
    line: u32,
    line_start: usize,
    file: std::rc::Rc<str>,
    /// The peeked token, with the lexer state from before it was scanned.
    peeked: Option<(Tok, Loc, (usize, u32, usize))>,
}

/// Upper bound of integer literals: [-2^63, 2^64).
pub const INT_MAX: i128 = (1i128 << 64) - 1;

impl<'a> Lexer<'a> {
    pub fn new(file: &str, src: &'a str) -> Self {
        Lexer { src: src.as_bytes(), pos: 0, line: 1, line_start: 0, file: file.into(), peeked: None }
    }

    pub fn loc(&self) -> Loc {
        Loc { file: self.file.clone(), line: self.line, col: (self.pos - self.line_start + 1) as u32 }
    }

    fn err<T>(&self, msg: impl Into<String>) -> Result<T, Error> {
        Err(Error::new(self.loc(), msg))
    }

    fn cur(&self) -> Option<u8> {
        self.src.get(self.pos).copied()
    }

    fn at(&self, off: usize) -> Option<u8> {
        self.src.get(self.pos + off).copied()
    }

    fn bump(&mut self) -> Option<u8> {
        let c = self.cur()?;
        self.pos += 1;
        if c == b'\n' {
            self.line += 1;
            self.line_start = self.pos;
        }
        Some(c)
    }

    fn skip_ws(&mut self) {
        while let Some(c) = self.cur() {
            if c == b'#' {
                while let Some(c) = self.cur() {
                    if c == b'\n' {
                        break;
                    }
                    self.bump();
                }
            } else if c.is_ascii_whitespace() {
                self.bump();
            } else {
                break;
            }
        }
    }

    pub fn peek(&mut self) -> Result<&Tok, Error> {
        if self.peeked.is_none() {
            let saved = (self.pos, self.line, self.line_start);
            let (t, l) = self.lex()?;
            self.peeked = Some((t, l, saved));
        }
        Ok(&self.peeked.as_ref().unwrap().0)
    }

    pub fn peek_loc(&mut self) -> Result<Loc, Error> {
        self.peek()?;
        Ok(self.peeked.as_ref().unwrap().1.clone())
    }

    pub fn next(&mut self) -> Result<(Tok, Loc), Error> {
        if let Some((t, l, _)) = self.peeked.take() {
            return Ok((t, l));
        }
        self.lex()
    }

    /// Rewinds a peeked token so that raw scanning can start from it.
    fn unpeek(&mut self) {
        if let Some((_, _, (pos, line, ls))) = self.peeked.take() {
            self.pos = pos;
            self.line = line;
            self.line_start = ls;
        }
    }

    fn lex(&mut self) -> Result<(Tok, Loc), Error> {
        self.skip_ws();
        let loc = self.loc();
        let Some(c) = self.cur() else { return Ok((Tok::Eof, loc)) };
        let tok = if (c == b'x' || c == b'b') && self.at(1) == Some(b'"') {
            self.bump();
            self.bump();
            let body = self.string_body()?;
            if c == b'x' {
                Tok::Hex(parse_hex(&body).map_err(|m| Error::new(loc.clone(), m))?)
            } else {
                Tok::Bits(parse_bits(&body).map_err(|m| Error::new(loc.clone(), m))?)
            }
        } else if c.is_ascii_alphabetic() || c == b'_' {
            let start = self.pos;
            while self.cur().is_some_and(|c| c.is_ascii_alphanumeric() || c == b'_') {
                self.bump();
            }
            Tok::Ident(String::from_utf8(self.src[start..self.pos].to_vec()).unwrap())
        } else if c.is_ascii_digit() {
            Tok::Int(self.int_literal()?)
        } else if c == b'"' {
            self.bump();
            Tok::Str(self.string_body()?)
        } else if b"{}[]():;=|.+-*/,$@%<>!".contains(&c) {
            self.bump();
            Tok::Punct(c as char)
        } else {
            let ch = std::str::from_utf8(&self.src[self.pos..]).ok().and_then(|s| s.chars().next());
            return self.err(format!("unexpected character {:?}", ch.unwrap_or('?')));
        };
        Ok((tok, loc))
    }

    fn int_literal(&mut self) -> Result<i128, Error> {
        let loc = self.loc();
        let (radix, skip) = match (self.cur(), self.at(1)) {
            (Some(b'0'), Some(b'x' | b'X')) => (16, 2),
            (Some(b'0'), Some(b'b' | b'B')) => (2, 2),
            _ => (10, 0),
        };
        for _ in 0..skip {
            self.bump();
        }
        let mut v: i128 = 0;
        let mut ndigits = 0;
        while let Some(c) = self.cur() {
            if c == b'_' {
                self.bump();
                continue;
            }
            let Some(d) = (c as char).to_digit(radix) else { break };
            v = v * radix as i128 + d as i128;
            if v > INT_MAX {
                return Err(Error::new(loc, "integer literal out of range (must be < 2^64)"));
            }
            ndigits += 1;
            self.bump();
        }
        if ndigits == 0 {
            return Err(Error::new(loc, "malformed integer literal"));
        }
        if self.cur().is_some_and(|c| c.is_ascii_alphanumeric()) {
            return Err(Error::new(self.loc(), "malformed integer literal"));
        }
        Ok(v)
    }

    /// Reads the body of a string after the opening quote, handling escapes.
    fn string_body(&mut self) -> Result<Vec<u8>, Error> {
        let mut out = Vec::new();
        loop {
            let loc = self.loc();
            match self.bump() {
                None => return Err(Error::new(loc, "unterminated string")),
                Some(b'"') => return Ok(out),
                Some(b'\\') => {
                    let e = self.bump().ok_or_else(|| Error::new(loc.clone(), "unterminated string"))?;
                    match e {
                        b'\\' => out.push(b'\\'),
                        b'"' => out.push(b'"'),
                        b'n' => out.push(b'\n'),
                        b'r' => out.push(b'\r'),
                        b't' => out.push(b'\t'),
                        b'0' => out.push(0),
                        b'x' => {
                            let h = [self.bump(), self.bump()];
                            let s: Option<Vec<u8>> = h.into_iter().collect();
                            let v = s
                                .and_then(|s| u8::from_str_radix(std::str::from_utf8(&s).ok()?, 16).ok())
                                .ok_or_else(|| Error::new(loc.clone(), "bad \\x escape"))?;
                            out.push(v);
                        }
                        _ => return Err(Error::new(loc, "unknown escape")),
                    }
                }
                Some(c) => out.push(c),
            }
        }
    }

    /// Skips an annotation; the opening `<` has already been consumed.
    pub fn skip_annotation(&mut self) -> Result<(), Error> {
        self.unpeek();
        let loc = self.loc();
        let mut depth = 1;
        loop {
            match self.bump() {
                None => return Err(Error::new(loc, "unterminated annotation")),
                Some(b'"') => {
                    self.string_body()?;
                }
                Some(b'<') => depth += 1,
                Some(b'>') => {
                    depth -= 1;
                    if depth == 0 {
                        return Ok(());
                    }
                }
                Some(_) => {}
            }
        }
    }

    /// Skips a brace-balanced region; the opening `{` has already been consumed.
    /// Strings, comments and annotations are honored.
    pub fn skip_braces(&mut self) -> Result<(), Error> {
        self.unpeek();
        let loc = self.loc();
        let mut depth = 1;
        loop {
            match self.bump() {
                None => return Err(Error::new(loc, "unterminated block")),
                Some(b'"') => {
                    self.string_body()?;
                }
                Some(b'#') => {
                    while self.cur().is_some_and(|c| c != b'\n') {
                        self.bump();
                    }
                }
                Some(b'<') => self.skip_annotation()?,
                Some(b'{') => depth += 1,
                Some(b'}') => {
                    depth -= 1;
                    if depth == 0 {
                        return Ok(());
                    }
                }
                Some(_) => {}
            }
        }
    }

    /// The next byte after whitespace and comments, without tokenizing it:
    /// for deciding whether a raw word follows (an F16 literal such as
    /// `1e3` is not a valid token).
    pub fn peek_byte(&mut self) -> Option<u8> {
        self.unpeek();
        self.skip_ws();
        self.cur()
    }

    /// Reads a raw word made of characters in `[-+0-9A-Za-z._]`, used for
    /// f16 literals and positions.
    pub fn raw_word(&mut self) -> Result<(String, Loc), Error> {
        self.unpeek();
        self.skip_ws();
        let loc = self.loc();
        let start = self.pos;
        while self.cur().is_some_and(|c| c.is_ascii_alphanumeric() || b"-+._".contains(&c)) {
            self.bump();
        }
        if start == self.pos {
            return Err(Error::new(loc, "expected a literal"));
        }
        Ok((String::from_utf8(self.src[start..self.pos].to_vec()).unwrap(), loc))
    }

}

fn parse_hex(body: &[u8]) -> Result<Vec<u8>, String> {
    let digits: Vec<u8> = body.iter().copied().filter(|c| !c.is_ascii_whitespace() && *c != b'_').collect();
    if !digits.len().is_multiple_of(2) {
        return Err("odd number of hex digits".into());
    }
    digits
        .chunks(2)
        .map(|p| {
            let s = std::str::from_utf8(p).map_err(|_| "bad hex digit".to_string())?;
            u8::from_str_radix(s, 16).map_err(|_| format!("bad hex digits `{s}`"))
        })
        .collect()
}

fn parse_bits(body: &[u8]) -> Result<Vec<bool>, String> {
    let mut out = Vec::new();
    for &c in body {
        match c {
            b'0' => out.push(false),
            b'1' => out.push(true),
            b'_' => {}
            c if c.is_ascii_whitespace() => {}
            c => return Err(format!("bad bit `{}`", c as char)),
        }
    }
    Ok(out)
}
