//! Recursive-descent parser producing a flattened [`Program`].

use std::collections::HashMap;

use crate::ast::*;
use crate::entropy::ast::*;
use crate::error::{Error, Loc};
use crate::f16;
use crate::lexer::{Lexer, Tok};
use crate::prelude;

type R<T> = Result<T, Error>;

pub struct Parser<'a> {
    lx: Lexer<'a>,
    streams: Vec<Stream>,
    stream_ids: HashMap<String, StreamId>,
    label_ids: Vec<HashMap<String, LabelId>>,
    defs: HashMap<String, Tmpl>,
    fields: HashMap<String, Tmpl>,
    output: Option<(String, Loc)>,
    /// Stream whose body is being parsed.
    cur: StreamId,
    /// Innermost named block first (as a stack), for `%field` lookup.
    block_names: Vec<String>,
    /// Enclosing block labels, for `$.`.
    block_labels: Vec<LabelId>,
    implicit: Option<StreamId>,
    loaded_preludes: Vec<String>,
}

fn is_raw_u(id: &str) -> Option<u32> {
    let n = id.strip_prefix('u')?;
    if n.is_empty() || !n.bytes().all(|c| c.is_ascii_digit()) || (n.len() > 1 && n.starts_with('0')) {
        return None;
    }
    n.parse().ok()
}

fn is_keyword(id: &str) -> bool {
    is_raw_u(id).is_some()
        || matches!(id, "U32" | "U64" | "F16" | "be16" | "be32" | "be64" | "align" | "true" | "false")
}

impl<'a> Parser<'a> {
    pub fn new(file: &str, src: &'a str) -> Self {
        Parser {
            lx: Lexer::new(file, src),
            streams: Vec::new(),
            stream_ids: HashMap::new(),
            label_ids: Vec::new(),
            defs: HashMap::new(),
            fields: HashMap::new(),
            output: None,
            cur: 0,
            block_names: Vec::new(),
            block_labels: Vec::new(),
            implicit: None,
            loaded_preludes: Vec::new(),
        }
    }

    // ---- token helpers ----

    fn peek(&mut self) -> R<&Tok> {
        self.lx.peek()
    }

    fn next(&mut self) -> R<(Tok, Loc)> {
        self.lx.next()
    }

    fn is_punct(&mut self, c: char) -> R<bool> {
        Ok(*self.peek()? == Tok::Punct(c))
    }

    fn eat_punct(&mut self, c: char) -> R<bool> {
        if self.is_punct(c)? {
            self.next()?;
            Ok(true)
        } else {
            Ok(false)
        }
    }

    fn expect_punct(&mut self, c: char) -> R<Loc> {
        let (t, loc) = self.next()?;
        if t != Tok::Punct(c) {
            return Err(Error::new(loc, format!("expected `{c}`, found {}", t.describe())));
        }
        Ok(loc)
    }

    fn expect_ident(&mut self) -> R<(String, Loc)> {
        match self.next()? {
            (Tok::Ident(s), l) => Ok((s, l)),
            (t, l) => Err(Error::new(l, format!("expected identifier, found {}", t.describe()))),
        }
    }

    fn expect_int(&mut self) -> R<(i128, Loc)> {
        match self.next()? {
            (Tok::Int(v), l) => Ok((v, l)),
            (Tok::Punct('-'), l) => match self.next()? {
                (Tok::Int(v), _) => {
                    if v > 1i128 << 63 {
                        return Err(Error::new(l, "integer literal out of range (must be >= -2^63)"));
                    }
                    Ok((-v, l))
                }
                (t, l) => Err(Error::new(l, format!("expected integer, found {}", t.describe()))),
            },
            (t, l) => Err(Error::new(l, format!("expected integer, found {}", t.describe()))),
        }
    }

    fn expect_uint(&mut self, what: &str, max: i128) -> R<(i128, Loc)> {
        let (v, l) = self.expect_int()?;
        if v < 0 || v > max {
            return Err(Error::new(l, format!("{what} must be in 0..={max}")));
        }
        Ok((v, l))
    }

    // ---- name tables ----

    fn stream_id(&mut self, name: &str, loc: &Loc) -> StreamId {
        if let Some(&id) = self.stream_ids.get(name) {
            return id;
        }
        let id = self.streams.len();
        self.streams.push(Stream {
            name: name.to_string(),
            defined: None,
            first_use: Some(loc.clone()),
            items: Vec::new(),
            labels: Vec::new(),
        });
        self.label_ids.push(HashMap::new());
        self.stream_ids.insert(name.to_string(), id);
        id
    }

    fn label_ref(&mut self, stream: StreamId, name: &str, loc: &Loc) -> LabelId {
        if let Some(&id) = self.label_ids[stream].get(name) {
            return id;
        }
        let labels = &mut self.streams[stream].labels;
        let id = labels.len();
        labels.push(Label { name: name.to_string(), defined: None, first_use: Some(loc.clone()) });
        self.label_ids[stream].insert(name.to_string(), id);
        id
    }

    fn label_def(&mut self, name: &str, loc: &Loc) -> R<LabelId> {
        let id = self.label_ref(self.cur, name, loc);
        let l = &mut self.streams[self.cur].labels[id];
        if let Some(prev) = &l.defined {
            return Err(Error::new(loc.clone(), format!("label `${name}` already defined at {prev}")));
        }
        l.defined = Some(loc.clone());
        Ok(id)
    }

    fn anon_label(&mut self, loc: &Loc) -> LabelId {
        let labels = &mut self.streams[self.cur].labels;
        let id = labels.len();
        labels.push(Label { name: format!("<block#{id}>"), defined: Some(loc.clone()), first_use: None });
        id
    }

    // ---- top level ----

    pub fn parse_program(mut self) -> R<Program> {
        loop {
            if *self.peek()? == Tok::Eof {
                break;
            }
            if self.is_punct('%')? {
                let (_, ploc) = self.next()?;
                let (kw, loc) = self.expect_ident()?;
                match kw.as_str() {
                    "jxlt" => {
                        let (v, l) = self.expect_int()?;
                        if v != 1 {
                            return Err(Error::new(l, format!("unsupported jxlt version {v}")));
                        }
                    }
                    "output" => {
                        let (name, l) = self.expect_ident()?;
                        if self.output.is_some() {
                            return Err(Error::new(l, "duplicate %output"));
                        }
                        self.output = Some((name, l));
                    }
                    "stream" => self.stream_decl()?,
                    _ => {
                        if !self.directive(&kw, &loc, true)? {
                            let id = self.implicit_stream(&ploc);
                            self.cur = id;
                            let mut out = Vec::new();
                            self.stmt_directive(&kw, &loc, None, &mut out)?;
                            self.streams[id].items.extend(out);
                        }
                    }
                }
                continue;
            }
            let ploc = self.lx.peek_loc()?;
            let id = self.implicit_stream(&ploc);
            self.cur = id;
            let mut out = Vec::new();
            self.stmt(&mut out)?;
            self.streams[id].items.extend(out);
        }
        self.finish()
    }

    fn implicit_stream(&mut self, loc: &Loc) -> StreamId {
        if let Some(id) = self.implicit {
            return id;
        }
        let id = self.stream_id("main", loc);
        self.streams[id].defined = Some(loc.clone());
        self.implicit = Some(id);
        id
    }

    /// Handles declaration directives usable at top level and in preludes.
    /// Returns false if `kw` is not one of them.
    fn directive(&mut self, kw: &str, loc: &Loc, _top: bool) -> R<bool> {
        match kw {
            "prelude" => {
                let (t, l) = self.next()?;
                let Tok::Str(name) = t else {
                    return Err(Error::new(l, "expected prelude name string"));
                };
                let name = String::from_utf8_lossy(&name).into_owned();
                if self.loaded_preludes.contains(&name) {
                    return Ok(true);
                }
                let Some(text) = prelude::get(&name) else {
                    return Err(Error::new(l, format!("unknown prelude `{name}`")));
                };
                self.loaded_preludes.push(name.clone());
                let sub = Lexer::new(&format!("<prelude {name}>"), text);
                // SAFETY of lifetimes: prelude text is 'static.
                let saved = std::mem::replace(&mut self.lx, sub);
                let r = self.prelude_body();
                self.lx = saved;
                r?;
                Ok(true)
            }
            "def" => {
                let (name, l) = self.expect_ident()?;
                if is_keyword(&name) {
                    return Err(Error::new(l, format!("cannot redefine keyword `{name}`")));
                }
                self.expect_punct('=')?;
                let t = self.tmpl()?;
                self.defs.insert(name, t);
                Ok(true)
            }
            "field" => {
                let (first, _) = self.expect_ident()?;
                let mut path = first;
                while self.eat_punct('.')? {
                    let (s, _) = self.expect_ident()?;
                    path.push('.');
                    path.push_str(&s);
                }
                if !path.contains('.') {
                    return Err(Error::new(loc.clone(), "%field path must be `Block.field`"));
                }
                self.expect_punct('=')?;
                let t = self.tmpl()?;
                self.fields.insert(path, t);
                Ok(true)
            }
            _ => Ok(false),
        }
    }

    fn prelude_body(&mut self) -> R<()> {
        loop {
            match self.next()? {
                (Tok::Eof, _) => return Ok(()),
                (Tok::Punct('%'), _) => {
                    let (kw, loc) = self.expect_ident()?;
                    if !self.directive(&kw, &loc, false)? {
                        return Err(Error::new(loc, format!("`%{kw}` is not allowed in a prelude")));
                    }
                }
                (t, l) => return Err(Error::new(l, format!("unexpected {} in prelude", t.describe()))),
            }
        }
    }

    fn stream_decl(&mut self) -> R<()> {
        let (name, loc) = self.expect_ident()?;
        let id = self.stream_id(&name, &loc);
        if let Some(prev) = &self.streams[id].defined {
            return Err(Error::new(loc, format!("stream `{name}` already defined at {prev}")));
        }
        self.streams[id].defined = Some(loc.clone());
        self.cur = id;
        self.expect_punct('{')?;
        let mut out = Vec::new();
        while !self.eat_punct('}')? {
            if *self.peek()? == Tok::Eof {
                return Err(Error::new(loc, "unterminated %stream"));
            }
            self.stmt(&mut out)?;
        }
        self.streams[id].items = out;
        Ok(())
    }

    fn finish(self) -> R<Program> {
        for s in &self.streams {
            if s.defined.is_none() {
                return Err(Error::new(s.first_use.clone().unwrap(), format!("undefined stream `{}`", s.name)));
            }
            for l in &s.labels {
                if l.defined.is_none() {
                    return Err(Error::new(
                        l.first_use.clone().unwrap(),
                        format!("undefined label `${}` in stream `{}`", l.name, s.name),
                    ));
                }
            }
        }
        if self.streams.is_empty() {
            return Err(Error::bare("no streams"));
        }
        let output = match &self.output {
            Some((name, loc)) => *self
                .stream_ids
                .get(name)
                .ok_or_else(|| Error::new(loc.clone(), format!("undefined stream `{name}`")))?,
            None => self
                .streams
                .iter()
                .enumerate()
                .min_by_key(|(_, s)| {
                    let l = s.defined.as_ref().unwrap();
                    (l.line, l.col)
                })
                .unwrap()
                .0,
        };
        Ok(Program { streams: self.streams, output })
    }

    // ---- statements ----

    fn stmt(&mut self, out: &mut Vec<Ir>) -> R<()> {
        let (t, loc) = {
            let loc = self.lx.peek_loc()?;
            (self.peek()?.clone(), loc)
        };
        match t {
            Tok::Punct('@') => {
                self.next()?;
                let bits = self.position()?;
                out.push(Ir::Pos(bits, loc));
            }
            Tok::Punct('<') => {
                self.next()?;
                self.lx.skip_annotation()?;
            }
            Tok::Punct('%') => {
                self.next()?;
                let (kw, kloc) = self.expect_ident()?;
                self.stmt_directive(&kw, &kloc, None, out)?;
            }
            Tok::Punct('$') => {
                self.next()?;
                let (name, nloc) = self.expect_ident()?;
                let id = self.label_def(&name, &nloc)?;
                if self.eat_punct(';')? {
                    out.push(Ir::Start(id));
                    out.push(Ir::End(id));
                } else {
                    self.item(Some(id), out)?;
                }
            }
            _ => self.item(None, out)?,
        }
        Ok(())
    }

    fn stmt_directive(&mut self, kw: &str, loc: &Loc, label: Option<LabelId>, out: &mut Vec<Ir>) -> R<()> {
        match kw {
            "view" => {
                self.expect_ident()?;
                loop {
                    if self.eat_punct('<')? {
                        self.lx.skip_annotation()?;
                    } else {
                        break;
                    }
                }
                self.expect_punct('{')?;
                self.lx.skip_braces()?;
                Ok(())
            }
            "splice" => {
                let ir = self.splice()?;
                self.wrap(label, out, |_, o| {
                    o.push(ir);
                    Ok(())
                })
            }
            "code" => {
                let Some(label) = label else {
                    return Err(Error::new(loc.clone(), "%code needs a label (`$name %code …`)"));
                };
                self.code_decl(label, loc, out)
            }
            "symbols" => {
                let ir = self.symbols_decl(loc)?;
                self.wrap(label, out, |_, o| {
                    o.push(ir);
                    Ok(())
                })
            }
            "stream" | "def" | "field" | "prelude" | "jxlt" | "output" => {
                Err(Error::new(loc.clone(), format!("`%{kw}` is only allowed at top level")))
            }
            _ => Err(Error::new(loc.clone(), format!("unknown directive `%{kw}`"))),
        }
    }

    fn wrap(
        &mut self,
        label: Option<LabelId>,
        out: &mut Vec<Ir>,
        f: impl FnOnce(&mut Self, &mut Vec<Ir>) -> R<()>,
    ) -> R<()> {
        if let Some(id) = label {
            out.push(Ir::Start(id));
        }
        f(self, out)?;
        if let Some(id) = label {
            out.push(Ir::End(id));
        }
        Ok(())
    }

    /// Parses `B`, `B.b` or `.N` right after `@`, returning a bit position.
    fn position(&mut self) -> R<u64> {
        let (w, loc) = self.lx.raw_word()?;
        let bad = || Error::new(loc.clone(), format!("bad position `@{w}`"));
        let num = |s: &str| -> Option<u64> {
            let s = s.replace('_', "");
            if let Some(h) = s.strip_prefix("0x") {
                u64::from_str_radix(h, 16).ok()
            } else {
                s.parse().ok()
            }
        };
        if let Some(abs) = w.strip_prefix('.') {
            return num(abs).ok_or_else(bad);
        }
        let (b, bit) = match w.split_once('.') {
            Some((b, bit)) => (num(b).ok_or_else(bad)?, num(bit).ok_or_else(bad)?),
            None => (num(&w).ok_or_else(bad)?, 0),
        };
        if bit >= 8 {
            return Err(bad());
        }
        b.checked_mul(8).and_then(|v| v.checked_add(bit)).ok_or_else(bad)
    }

    fn item(&mut self, label: Option<LabelId>, out: &mut Vec<Ir>) -> R<()> {
        let loc = self.lx.peek_loc()?;
        let t = self.peek()?.clone();
        match t {
            Tok::Ident(_) => {
                let (first, floc) = self.expect_ident()?;
                self.after_ident(first, floc, label, None, out)
            }
            Tok::Punct('%') => {
                self.next()?;
                let (kw, kloc) = self.expect_ident()?;
                self.stmt_directive(&kw, &kloc, label, out)
            }
            Tok::Punct('{') => self.block(None, label, out),
            Tok::Str(_) | Tok::Hex(_) | Tok::Bits(_) => {
                self.next()?;
                let e = match t {
                    Tok::Str(b) | Tok::Hex(b) => Emit::Bytes(b),
                    Tok::Bits(b) => Emit::Bits(b),
                    _ => unreachable!(),
                };
                self.push_emit(label, e, loc, out);
                Ok(())
            }
            Tok::Int(_) | Tok::Punct('=') | Tok::Punct('-') => {
                Err(Error::new(loc, "a bare value needs a field name (`name: value`) to find its encoding"))
            }
            t => Err(Error::new(loc, format!("unexpected {}", t.describe()))),
        }
    }

    fn push_emit(&mut self, label: Option<LabelId>, e: Emit, loc: Loc, out: &mut Vec<Ir>) {
        if let Some(id) = label {
            out.push(Ir::Start(id));
        }
        out.push(Ir::Emit(e, loc));
        if let Some(id) = label {
            out.push(Ir::End(id));
        }
    }

    /// Continues after an identifier at item position: a field-name path,
    /// an encoding, a `%def` name or a block name.
    fn after_ident(
        &mut self,
        first: String,
        floc: Loc,
        label: Option<LabelId>,
        field: Option<String>,
        out: &mut Vec<Ir>,
    ) -> R<()> {
        // An F16 literal is a raw word, not a token: read it before anything
        // peeks at it.
        let is_f16 = first == "F16" || self.defs.get(&first) == Some(&Tmpl::F16);
        if is_f16 && self.lx.peek_byte().is_some_and(|c| c.is_ascii_digit()) {
            let e = self.emit_from_tmpl(Tmpl::F16, &floc)?;
            self.push_emit(label, e, floc, out);
            return Ok(());
        }
        let mut path = vec![first];
        let mut suffix_sel: Option<(i128, Loc)> = None;
        while self.is_punct('.')? {
            self.next()?;
            match self.peek()?.clone() {
                Tok::Ident(_) if field.is_none() => {
                    let (s, _) = self.expect_ident()?;
                    path.push(s);
                }
                Tok::Int(_) => {
                    suffix_sel = Some(self.expect_int()?);
                    break;
                }
                t => {
                    let l = self.lx.peek_loc()?;
                    return Err(Error::new(l, format!("unexpected {} after `.`", t.describe())));
                }
            }
        }
        if suffix_sel.is_none() && field.is_none() && self.is_punct(':')? {
            self.next()?;
            let fname = path.join(".");
            // A value starting with a digit, read without peeking at it as
            // a token in case the field is an F16 (`1e3`).
            if self.lx.peek_byte().is_some_and(|c| c.is_ascii_digit()) {
                let loc = self.lx.loc();
                let tmpl = self.field_tmpl(&fname, &loc)?;
                let e = self.emit_from_tmpl(tmpl, &loc)?;
                self.push_emit(label, e, loc, out);
                return Ok(());
            }
            // The item proper.
            let loc = self.lx.peek_loc()?;
            return match self.peek()?.clone() {
                Tok::Ident(id) if id != "true" && id != "false" => {
                    let (first, floc) = self.expect_ident()?;
                    self.after_ident(first, floc, label, Some(fname), out)
                }
                Tok::Int(_) | Tok::Punct('=') | Tok::Punct('-') | Tok::Ident(_) => {
                    let tmpl = self.field_tmpl(&fname, &loc)?;
                    let e = self.emit_from_tmpl(tmpl, &loc)?;
                    self.push_emit(label, e, loc, out);
                    Ok(())
                }
                _ => self.item(label, out),
            };
        }
        if path.len() > 1 {
            return Err(Error::new(floc, format!("expected `:` after field name `{}`", path.join("."))));
        }
        let id = path.pop().unwrap();
        // Encoding keyword or definition.
        if let Some(mut tmpl) = self.keyword_tmpl(&id, &floc)? {
            if suffix_sel.is_none() && matches!(tmpl, Tmpl::U32 { .. }) && self.eat_punct('.')? {
                // `U32[...].sel`
                suffix_sel = Some(self.expect_int()?);
            }
            if let Some((s, sloc)) = suffix_sel {
                tmpl = self.apply_suffix(tmpl, s, &sloc)?;
            }
            let e = self.emit_from_tmpl(tmpl, &floc)?;
            self.push_emit(label, e, floc, out);
            return Ok(());
        }
        if id == "align" {
            if suffix_sel.is_some() {
                return Err(Error::new(floc, "`align` takes no suffix"));
            }
            self.push_emit(label, Emit::Align, floc, out);
            return Ok(());
        }
        if let Some((_, sloc)) = suffix_sel {
            return Err(Error::new(sloc, format!("`{id}` is not an encoding")));
        }
        // Otherwise a block name.
        self.block(Some((id, floc)), label, out)
    }

    fn field_tmpl(&mut self, fname: &str, loc: &Loc) -> R<Tmpl> {
        let key = match self.block_names.last() {
            Some(b) => format!("{b}.{fname}"),
            None => fname.to_string(),
        };
        self.fields
            .get(&key)
            .cloned()
            .ok_or_else(|| Error::new(loc.clone(), format!("no encoding given and no %field for `{key}`")))
    }

    /// Returns the template of an encoding keyword or `%def` name, after
    /// parsing any bracketed parameters (`U32[...]`).
    fn keyword_tmpl(&mut self, id: &str, loc: &Loc) -> R<Option<Tmpl>> {
        if let Some(n) = is_raw_u(id) {
            if n == 0 || n > 64 {
                return Err(Error::new(loc.clone(), "u<N> needs 1 <= N <= 64"));
            }
            return Ok(Some(Tmpl::U(n)));
        }
        Ok(Some(match id {
            "U32" => {
                let dists = self.u32_dists()?;
                Tmpl::U32 { dists, sel: None }
            }
            "U64" => Tmpl::U64 { sel: None, extra: None },
            "F16" => Tmpl::F16,
            "be16" => Tmpl::Be(2),
            "be32" => Tmpl::Be(4),
            "be64" => Tmpl::Be(8),
            _ => match self.defs.get(id) {
                Some(t) => t.clone(),
                None => return Ok(None),
            },
        }))
    }

    fn u32_dists(&mut self) -> R<[Dist; 4]> {
        self.expect_punct('[')?;
        let mut v = Vec::new();
        loop {
            let loc = self.lx.peek_loc()?;
            let d = match self.next()? {
                (Tok::Int(c), _) => {
                    if c > u32::MAX as i128 {
                        return Err(Error::new(loc, "U32 constant out of range"));
                    }
                    Dist { bits: 0, offset: c as u64 }
                }
                (Tok::Ident(id), _) => {
                    let Some(n) = is_raw_u(&id).filter(|&n| (1..=32).contains(&n)) else {
                        return Err(Error::new(loc, "expected `c` or `u<n>[+off]` (1 <= n <= 32)"));
                    };
                    let off = if self.eat_punct('+')? { self.expect_uint("offset", u32::MAX as i128)?.0 } else { 0 };
                    Dist { bits: n, offset: off as u64 }
                }
                (t, l) => return Err(Error::new(l, format!("expected distribution, found {}", t.describe()))),
            };
            v.push(d);
            if self.eat_punct(']')? {
                break;
            }
            self.expect_punct('|')?;
        }
        let Ok(a) = <[Dist; 4]>::try_from(v) else {
            return Err(Error::new(self.lx.loc(), "U32 needs exactly 4 distributions"));
        };
        Ok(a)
    }

    fn apply_suffix(&mut self, t: Tmpl, s: i128, loc: &Loc) -> R<Tmpl> {
        match t {
            Tmpl::U32 { dists, .. } => {
                if !(0..4).contains(&s) {
                    return Err(Error::new(loc.clone(), "U32 selector must be 0..=3"));
                }
                Ok(Tmpl::U32 { dists, sel: Some(s as u8) })
            }
            Tmpl::U64 { .. } => {
                if !(0..4).contains(&s) {
                    return Err(Error::new(loc.clone(), "U64 selector must be 0..=3"));
                }
                let extra = if self.eat_punct('+')? {
                    if s != 3 {
                        return Err(Error::new(loc.clone(), "U64 extra chunks need selector 3"));
                    }
                    Some(self.expect_uint("U64 extra chunk count", 7)?.0 as u8)
                } else {
                    None
                };
                Ok(Tmpl::U64 { sel: Some(s as u8), extra })
            }
            _ => Err(Error::new(loc.clone(), "only U32 and U64 take a selector suffix")),
        }
    }

    fn tmpl(&mut self) -> R<Tmpl> {
        let (id, loc) = self.expect_ident()?;
        let Some(mut t) = self.keyword_tmpl(&id, &loc)? else {
            return Err(Error::new(loc, format!("`{id}` is not an encoding")));
        };
        if self.eat_punct('.')? {
            let (s, sloc) = self.expect_int()?;
            t = self.apply_suffix(t, s, &sloc)?;
        }
        Ok(t)
    }

    fn emit_from_tmpl(&mut self, t: Tmpl, loc: &Loc) -> R<Emit> {
        Ok(match t {
            Tmpl::F16 => {
                let (w, wloc) = self.lx.raw_word()?;
                Emit::F16(f16::parse(&w).map_err(|m| Error::new(wloc, m))?)
            }
            Tmpl::U(n) => Emit::U { n, v: self.value()? },
            Tmpl::Be(nbytes) => Emit::Be { nbytes, v: self.value()? },
            Tmpl::U32 { dists, sel } => Emit::U32 { dists, sel, v: self.value()? },
            Tmpl::U64 { sel, extra } => {
                let _ = loc;
                Emit::U64 { sel, extra, v: self.value()? }
            }
        })
    }

    fn value(&mut self) -> R<Value> {
        let loc = self.lx.peek_loc()?;
        match self.peek()?.clone() {
            Tok::Int(_) | Tok::Punct('-') => Ok(Value::Lit(self.expect_int()?.0)),
            Tok::Ident(id) if id == "true" => {
                self.next()?;
                Ok(Value::Lit(1))
            }
            Tok::Ident(id) if id == "false" => {
                self.next()?;
                Ok(Value::Lit(0))
            }
            Tok::Punct('=') => {
                self.next()?;
                Ok(Value::Expr(Box::new(self.expr()?)))
            }
            t => Err(Error::new(loc, format!("expected a value, found {}", t.describe()))),
        }
    }

    // ---- expressions ----

    fn expr(&mut self) -> R<Expr> {
        let mut l = self.term()?;
        loop {
            let op = if self.is_punct('+')? {
                '+'
            } else if self.is_punct('-')? {
                '-'
            } else {
                return Ok(l);
            };
            self.next()?;
            let r = self.term()?;
            l = Expr::Bin(op, Box::new(l), Box::new(r));
        }
    }

    fn term(&mut self) -> R<Expr> {
        let mut l = self.unary()?;
        loop {
            let op = if self.is_punct('*')? {
                '*'
            } else if self.is_punct('/')? {
                '/'
            } else {
                return Ok(l);
            };
            self.next()?;
            let r = self.unary()?;
            l = Expr::Bin(op, Box::new(l), Box::new(r));
        }
    }

    fn unary(&mut self) -> R<Expr> {
        if self.eat_punct('-')? {
            return Ok(Expr::Neg(Box::new(self.unary()?)));
        }
        let loc = self.lx.peek_loc()?;
        match self.next()? {
            (Tok::Int(v), _) => Ok(Expr::Lit(v)),
            (Tok::Punct('('), _) => {
                let e = self.expr()?;
                self.expect_punct(')')?;
                Ok(e)
            }
            (Tok::Ident(f), _) => {
                let func = match f.as_str() {
                    "start" => Func::Start,
                    "end" => Func::End,
                    "bits" => Func::Bits,
                    "bytes" => Func::Bytes,
                    "zz" => {
                        self.expect_punct('(')?;
                        let e = self.expr()?;
                        self.expect_punct(')')?;
                        return Ok(Expr::Zz(Box::new(e)));
                    }
                    "true" => return Ok(Expr::Lit(1)),
                    "false" => return Ok(Expr::Lit(0)),
                    _ => return Err(Error::new(loc, format!("unknown function `{f}`"))),
                };
                self.expect_punct('(')?;
                let id = self.label_operand()?;
                self.expect_punct(')')?;
                Ok(Expr::Label(func, id))
            }
            (t, l) => Err(Error::new(l, format!("expected expression, found {}", t.describe()))),
        }
    }

    fn label_operand(&mut self) -> R<LabelId> {
        let loc = self.expect_punct('$')?;
        if self.eat_punct('.')? {
            return self
                .block_labels
                .last()
                .copied()
                .ok_or_else(|| Error::new(loc, "`$.` used outside of a block"));
        }
        let (name, nloc) = self.expect_ident()?;
        Ok(self.label_ref(self.cur, &name, &nloc))
    }

    // ---- blocks ----

    fn block(&mut self, name: Option<(String, Loc)>, label: Option<LabelId>, out: &mut Vec<Ir>) -> R<()> {
        while self.eat_punct('<')? {
            self.lx.skip_annotation()?;
        }
        let loc = self.lx.peek_loc()?;
        if !self.is_punct('{')? {
            let t = self.peek()?.clone();
            return Err(match &name {
                Some((n, l)) => Error::new(
                    l.clone(),
                    format!("`{n}` is neither an encoding nor a %def name, and is not followed by a block `{{`"),
                ),
                None => Error::new(loc, format!("expected `{{`, found {}", t.describe())),
            });
        }
        self.next()?;
        let id = match label {
            Some(id) => id,
            None => self.anon_label(&loc),
        };
        out.push(Ir::Start(id));
        let named = name.is_some();
        if let Some((n, _)) = name {
            self.block_names.push(n);
        }
        self.block_labels.push(id);
        let r = (|| {
            while !self.eat_punct('}')? {
                if *self.peek()? == Tok::Eof {
                    return Err(Error::new(loc.clone(), "unterminated block"));
                }
                self.stmt(out)?;
            }
            Ok(())
        })();
        self.block_labels.pop();
        if named {
            self.block_names.pop();
        }
        r?;
        out.push(Ir::End(id));
        Ok(())
    }

    // ---- splice ----

    fn splice(&mut self) -> R<Ir> {
        let (name, loc) = self.expect_ident()?;
        let sid = self.stream_id(&name, &loc);
        self.expect_punct('[')?;
        let from = self.bound(sid)?;
        self.expect_punct(',')?;
        let to = self.bound(sid)?;
        self.expect_punct(']')?;
        Ok(Ir::Splice { stream: sid, from, to, loc })
    }

    fn bound(&mut self, sid: StreamId) -> R<Bound> {
        let loc = self.lx.peek_loc()?;
        match self.next()? {
            (Tok::Int(v), _) => {
                if v > u64::MAX as i128 / 8 {
                    return Err(Error::new(loc, "splice offset out of range"));
                }
                Ok(Bound::Byte(v as u64))
            }
            (Tok::Ident(id), _) if id == "end" => Ok(Bound::End),
            (Tok::Punct('$'), _) => {
                let (n, nloc) = self.expect_ident()?;
                Ok(Bound::Label(self.label_ref(sid, &n, &nloc)))
            }
            (t, l) => Err(Error::new(l, format!("expected splice bound, found {}", t.describe()))),
        }
    }

    // ---- L2 ----

    fn code_decl(&mut self, label: LabelId, loc: &Loc, out: &mut Vec<Ir>) -> R<()> {
        let frozen = if let Tok::Ident(id) = self.peek()?.clone() {
            if id != "frozen" {
                let l = self.lx.peek_loc()?;
                return Err(Error::new(l, format!("unknown %code mode `{id}`")));
            }
            self.next()?;
            true
        } else {
            false
        };
        self.expect_punct('{')?;
        let mut keys = Vec::new();
        while !self.eat_punct('}')? {
            keys.push(self.code_key()?);
        }
        let frozen_items = if frozen {
            let mut items = Vec::new();
            self.block_labels.push(label);
            let r = (|| {
                let bloc = self.expect_punct('{')?;
                while !self.eat_punct('}')? {
                    if *self.peek()? == Tok::Eof {
                        return Err(Error::new(bloc.clone(), "unterminated block"));
                    }
                    self.stmt(&mut items)?;
                }
                Ok(())
            })();
            self.block_labels.pop();
            r?;
            Some(items)
        } else {
            None
        };
        out.push(Ir::Code(Box::new(CodeDecl { label, loc: loc.clone(), keys, frozen: frozen_items })));
        Ok(())
    }

    fn code_key(&mut self) -> R<Key> {
        while self.eat_punct('<')? {
            self.lx.skip_annotation()?;
        }
        let (mut name, loc) = self.expect_ident()?;
        let mut index = None;
        loop {
            if self.eat_punct('[')? {
                if index.is_some() {
                    return Err(Error::new(loc, "only one index is allowed in a key"));
                }
                index = Some(self.expect_uint("index", u32::MAX as i128)?.0 as u32);
                self.expect_punct(']')?;
            } else if self.eat_punct('.')? {
                let (s, _) = self.expect_ident()?;
                name.push('.');
                name.push_str(&s);
            } else {
                break;
            }
        }
        if !self.eat_punct('=')? {
            // A bare flag, e.g. `prefix`.
            return Ok(Key { name, index, value: KeyValue::Ident(String::new()), loc });
        }
        let vloc = self.lx.peek_loc()?;
        let value = match self.peek()?.clone() {
            Tok::Int(_) | Tok::Punct('-') => KeyValue::Int(self.expect_int()?.0),
            Tok::Ident(_) => KeyValue::Ident(self.expect_ident()?.0),
            Tok::Punct('(') => {
                self.next()?;
                let mut v = Vec::new();
                if !self.eat_punct(')')? {
                    loop {
                        v.push(self.expect_int()?.0);
                        if self.eat_punct(')')? {
                            break;
                        }
                        self.expect_punct(',')?;
                    }
                }
                KeyValue::Tuple(v)
            }
            Tok::Punct('[') => {
                self.next()?;
                let mut v = Vec::new();
                while !self.eat_punct(']')? {
                    let x = self.expect_int()?.0;
                    // `x*n` repeats x n times.
                    let n = if self.eat_punct('*')? { self.expect_uint("repeat count", 1 << 24)?.0 } else { 1 };
                    v.extend(std::iter::repeat_n(x, n as usize));
                }
                KeyValue::List(v)
            }
            t => return Err(Error::new(vloc, format!("expected key value, found {}", t.describe()))),
        };
        Ok(Key { name, index, value, loc })
    }

    fn symbols_decl(&mut self, loc: &Loc) -> R<Ir> {
        let code = self.label_operand()?;
        let mut default_ctx = None;
        if let Tok::Ident(id) = self.peek()?.clone() {
            if id != "ctx" {
                let l = self.lx.peek_loc()?;
                return Err(Error::new(l, format!("unknown %symbols option `{id}`")));
            }
            self.next()?;
            self.expect_punct('=')?;
            default_ctx = Some(self.expect_uint("context", u32::MAX as i128)?.0 as u32);
        }
        self.expect_punct('{')?;
        let mut elems = Vec::new();
        loop {
            let eloc = self.lx.peek_loc()?;
            match self.peek()?.clone() {
                Tok::Punct('}') => {
                    self.next()?;
                    break;
                }
                Tok::Punct('<') => {
                    self.next()?;
                    self.lx.skip_annotation()?;
                }
                Tok::Eof => return Err(Error::new(loc.clone(), "unterminated %symbols")),
                Tok::Int(_) => {
                    let (v, _) = self.expect_uint("value", u64::MAX as i128)?;
                    if self.eat_punct(':')? {
                        if v > u32::MAX as i128 {
                            return Err(Error::new(eloc, "context out of range"));
                        }
                        let val = self.sym_val()?;
                        let n = self.sym_repeat()?;
                        elems.extend((0..n).map(|_| SymElem::Sym { ctx: v as u32, val: val.clone(), loc: eloc.clone() }));
                    } else {
                        let Some(ctx) = default_ctx else {
                            return Err(Error::new(eloc, "symbol without context (`ctx:value`) and no `ctx=` default"));
                        };
                        let n = self.sym_repeat()?;
                        elems.extend((0..n).map(|_| SymElem::Sym { ctx, val: SymVal::Int(v as u64), loc: eloc.clone() }));
                    }
                }
                Tok::Ident(id) if id == "zz" || id == "lz" => {
                    let Some(ctx) = default_ctx else {
                        return Err(Error::new(eloc, "symbol without context (`ctx:value`) and no `ctx=` default"));
                    };
                    let val = self.sym_val()?;
                    let n = self.sym_repeat()?;
                    elems.extend((0..n).map(|_| SymElem::Sym { ctx, val: val.clone(), loc: eloc.clone() }));
                }
                Tok::Ident(_) | Tok::Hex(_) | Tok::Bits(_) | Tok::Str(_) => {
                    let mut tmp = Vec::new();
                    self.item(None, &mut tmp)?;
                    for ir in tmp {
                        match ir {
                            Ir::Emit(e, l) => elems.push(SymElem::Raw(e, l)),
                            _ => return Err(Error::new(eloc.clone(), "only plain emitters are allowed in %symbols")),
                        }
                    }
                }
                t => return Err(Error::new(eloc, format!("unexpected {} in %symbols", t.describe()))),
            }
        }
        Ok(Ir::Symbols(Box::new(SymbolsDecl { code, loc: loc.clone(), elems })))
    }

    /// An optional `*N` after a symbol: N copies of it.
    fn sym_repeat(&mut self) -> R<usize> {
        if !self.eat_punct('*')? {
            return Ok(1);
        }
        let (n, _) = self.expect_uint("repeat count", 1 << 24)?;
        Ok(n as usize)
    }

    fn sym_val(&mut self) -> R<SymVal> {
        let loc = self.lx.peek_loc()?;
        match self.next()? {
            (Tok::Int(v), _) => {
                if v > u64::MAX as i128 {
                    return Err(Error::new(loc, "value out of range"));
                }
                Ok(SymVal::Int(v as u64))
            }
            (Tok::Ident(id), _) if id == "zz" => {
                self.expect_punct('(')?;
                let (v, vloc) = self.expect_int()?;
                self.expect_punct(')')?;
                let z = if v >= 0 { 2 * v } else { -2 * v - 1 };
                if z > u64::MAX as i128 {
                    return Err(Error::new(vloc, "zz value out of range"));
                }
                Ok(SymVal::Int(z as u64))
            }
            (Tok::Ident(id), _) if id == "lz" => {
                self.expect_punct('(')?;
                let (len, _) = self.expect_uint("length", u64::MAX as i128)?;
                self.expect_punct(',')?;
                let (dist, _) = self.expect_uint("distance", u64::MAX as i128)?;
                self.expect_punct(')')?;
                Ok(SymVal::Lz(len as u64, dist as u64))
            }
            (t, l) => Err(Error::new(l, format!("expected symbol value, found {}", t.describe()))),
        }
    }
}

pub fn parse(file: &str, src: &str) -> Result<Program, Error> {
    Parser::new(file, src).parse_program()
}

/// The `%def` and `%field` tables of a prelude.
#[derive(Debug, Default, Clone)]
pub struct PreludeTables {
    pub defs: HashMap<String, Tmpl>,
    pub fields: HashMap<String, Tmpl>,
}

pub fn prelude_tables(name: &str) -> Result<PreludeTables, Error> {
    let src = format!("%prelude \"{name}\"\n");
    let mut p = Parser::new("<prelude-tables>", &src);
    p.directive_line()?;
    Ok(PreludeTables { defs: p.defs, fields: p.fields })
}

impl Parser<'_> {
    fn directive_line(&mut self) -> R<()> {
        self.expect_punct('%')?;
        let (kw, loc) = self.expect_ident()?;
        if !self.directive(&kw, &loc, true)? {
            return Err(Error::new(loc, "expected a declaration directive"));
        }
        Ok(())
    }
}
