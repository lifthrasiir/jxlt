//! `jxlt lint`: checks a (hand-written) JXLT text against what a decoder
//! reads. The text is assembled, the result is dumped again, and the two
//! sequences of field names are compared. Anomalies the dumper finds in
//! the result are reported as well.
//!
//! The scan is lexical and needs no schema: it collects `name:` in order,
//! skipping strings, annotations, comments and the bodies of `%code`,
//! `%symbols` and `%view` (entropy-coded data is checked by assembling).

/// A field occurrence: name, 1-based line, enclosing block names.
#[derive(Debug, Clone)]
struct Field {
    name: String,
    line: usize,
    path: String,
}

fn is_ident_start(c: u8) -> bool {
    c.is_ascii_alphabetic() || c == b'_'
}

fn is_ident(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_' || c == b'.'
}

struct Scanner<'a> {
    s: &'a [u8],
    i: usize,
    line: usize,
}

impl Scanner<'_> {
    fn peek(&self) -> Option<u8> {
        self.s.get(self.i).copied()
    }

    fn bump(&mut self) -> Option<u8> {
        let c = self.peek()?;
        self.i += 1;
        if c == b'\n' {
            self.line += 1;
        }
        Some(c)
    }

    fn skip_string(&mut self) {
        // At the opening quote.
        self.bump();
        while let Some(c) = self.bump() {
            match c {
                b'\\' => {
                    self.bump();
                }
                b'"' => return,
                _ => {}
            }
        }
    }

    fn skip_annotation(&mut self) {
        // At `<`.
        self.bump();
        let mut depth = 1;
        while let Some(c) = self.peek() {
            match c {
                b'"' => self.skip_string(),
                b'<' => {
                    depth += 1;
                    self.bump();
                }
                b'>' => {
                    depth -= 1;
                    self.bump();
                    if depth == 0 {
                        return;
                    }
                }
                _ => {
                    self.bump();
                }
            }
        }
    }

    /// Skips whitespace, comments and annotations.
    fn skip_trivia(&mut self) {
        while let Some(c) = self.peek() {
            match c {
                b' ' | b'\t' | b'\r' | b'\n' => {
                    self.bump();
                }
                b'#' => {
                    while let Some(c) = self.peek() {
                        if c == b'\n' {
                            break;
                        }
                        self.bump();
                    }
                }
                b'<' => self.skip_annotation(),
                _ => return,
            }
        }
    }

    /// Skips a balanced `{ … }` group (at `{`).
    fn skip_group(&mut self) {
        let mut depth = 0;
        while let Some(c) = self.peek() {
            match c {
                b'"' => self.skip_string(),
                b'<' => self.skip_annotation(),
                b'#' => self.skip_trivia(),
                b'{' => {
                    depth += 1;
                    self.bump();
                }
                b'}' => {
                    depth -= 1;
                    self.bump();
                    if depth == 0 {
                        return;
                    }
                }
                _ => {
                    self.bump();
                }
            }
        }
    }

    fn ident(&mut self) -> String {
        let st = self.i;
        while self.peek().is_some_and(is_ident) {
            self.bump();
        }
        String::from_utf8_lossy(&self.s[st..self.i]).into_owned()
    }
}

/// A frozen `%code`: line, key text, header text.
#[derive(Debug, Clone)]
struct Frozen {
    line: usize,
    keys: String,
    header: String,
}

/// A `%view` block: name, 1-based line, body text.
#[derive(Debug, Clone)]
struct View {
    name: String,
    line: usize,
    body: String,
}

fn scan(src: &str) -> (Vec<Field>, Vec<View>, Vec<Frozen>) {
    let mut sc = Scanner { s: src.as_bytes(), i: 0, line: 1 };
    let mut out = Vec::new();
    let mut views = Vec::new();
    let mut frozen = Vec::new();
    let mut path: Vec<String> = Vec::new();
    let mut last_ident: Option<String> = None;
    loop {
        sc.skip_trivia();
        let Some(c) = sc.peek() else { break };
        match c {
            b'"' => {
                sc.skip_string();
                last_ident = None;
            }
            b'{' => {
                path.push(last_ident.take().unwrap_or_default());
                sc.bump();
            }
            b'}' => {
                path.pop();
                sc.bump();
                last_ident = None;
            }
            b'%' => {
                sc.bump();
                let kw = sc.ident();
                if kw == "view" {
                    let line = sc.line;
                    sc.skip_trivia();
                    let name = sc.ident();
                    sc.skip_trivia();
                    if sc.peek() == Some(b'{') {
                        let st = sc.i;
                        sc.skip_group();
                        let body = String::from_utf8_lossy(&sc.s[st + 1..sc.i.saturating_sub(1).max(st + 1)]).into_owned();
                        views.push(View { name, line, body });
                    }
                } else if matches!(kw.as_str(), "code" | "symbols") {
                    // Skip up to and including the body (two groups for a
                    // frozen %code, whose texts are kept).
                    let line = sc.line;
                    let mut groups = 1;
                    let mut texts = Vec::new();
                    loop {
                        sc.skip_trivia();
                        match sc.peek() {
                            Some(b'{') => {
                                let st = sc.i;
                                sc.skip_group();
                                texts.push(String::from_utf8_lossy(&sc.s[st + 1..sc.i.saturating_sub(1).max(st + 1)]).into_owned());
                                groups -= 1;
                                if groups == 0 && texts.len() == 2 {
                                    let header = texts.pop().unwrap();
                                    frozen.push(Frozen { line, keys: texts.pop().unwrap(), header });
                                }
                                if groups == 0 {
                                    break;
                                }
                            }
                            Some(_) => {
                                let w = sc.ident();
                                if w == "frozen" {
                                    groups = 2;
                                }
                                if w.is_empty() {
                                    sc.bump();
                                }
                            }
                            None => break,
                        }
                    }
                } else if kw == "stream" {
                    sc.skip_trivia();
                    last_ident = Some(sc.ident());
                }
                last_ident = last_ident.filter(|_| kw == "stream");
            }
            c if is_ident_start(c) => {
                let line = sc.line;
                let id = sc.ident();
                // `x"…"` and `b"…"` literals.
                if (id == "x" || id == "b") && sc.peek() == Some(b'"') {
                    sc.skip_string();
                    last_ident = None;
                    continue;
                }
                let save = (sc.i, sc.line);
                while sc.peek().is_some_and(|c| c == b' ' || c == b'\t') {
                    sc.bump();
                }
                if sc.peek() == Some(b':') {
                    sc.bump();
                    out.push(Field { name: id, line, path: path.join("/") });
                    last_ident = None;
                } else {
                    (sc.i, sc.line) = save;
                    last_ident = Some(id);
                }
            }
            _ => {
                sc.bump();
                // `@pos`, `$label` and values do not name blocks.
                if c != b'$' && c != b'@' && c != b'.' {
                    last_ident = None;
                }
                if c == b'$' {
                    // Skip the label name so it is not taken for a block name.
                    sc.ident();
                }
            }
        }
    }
    (out, views, frozen)
}

/// Anomaly annotations (`<!…>`, `<unsupported …>`) with their line.
fn anomalies(text: &str) -> Vec<(usize, String)> {
    let mut v = Vec::new();
    for (i, l) in text.lines().enumerate() {
        let mut rest = l;
        while let Some(p) = rest.find('<') {
            let a = &rest[p..];
            if a.starts_with("<!") || a.starts_with("<unsupported") {
                let end = a.find('>').map_or(a.len(), |e| e + 1);
                v.push((i + 1, a[..end].to_string()));
            }
            rest = &rest[p + 1..];
        }
    }
    v
}

/// Lints `src`; returns diagnostics (empty if clean), or an error if the
/// text does not assemble.
pub fn lint(name: &str, src: &str) -> Result<Vec<String>, String> {
    let (a, va, fa) = scan(src);
    // Frozen headers are checked on their own first: a key that disagrees
    // with its header often keeps the whole text from assembling.
    let mut diags = Vec::new();
    // Name typing for the headers: the text's one-line declarations.
    let decls: String = src
        .lines()
        .filter(|l| l.starts_with("%prelude") || l.starts_with("%field"))
        .map(|l| format!("{l}\n"))
        .collect();
    for f in &fa {
        check_frozen(name, f, &decls, &mut diags);
    }
    // Positions in an edited text are stale; they are not what lint checks.
    let opts = jxlt_asm::Options { check_pos: false };
    let bytes = match jxlt_asm::assemble(name, src, &opts) {
        Ok(b) => b,
        Err(e) => {
            diags.push(e.to_string());
            return Err(diags.join("\n"));
        }
    };
    // Sections the text keeps collapsed are collapsed in the re-dump too.
    let ropts = crate::Options { collapse: collapsed_sections(src), ..Default::default() };
    let redump = crate::dump(&bytes, &ropts);
    let src_anoms = anomalies(src).len();
    let found = anomalies(&redump);
    if found.len() > src_anoms {
        for (l, a) in &found {
            diags.push(format!("re-dump line {l}: {a}"));
        }
    }
    let (b, vb, _) = scan(&redump);
    check_views(name, &va, &vb, &mut diags);
    let n = a.len().min(b.len());
    if let Some(i) = (0..n).find(|&i| a[i].name != b[i].name) {
        diags.push(format!(
            "{name}:{}: field `{}` (in {}), but a decoder reads `{}` here (in {}; re-dump line {})",
            a[i].line, a[i].name, a[i].path, b[i].name, b[i].path, b[i].line
        ));
    } else if a.len() > n {
        diags.push(format!(
            "{name}:{}: field `{}` and {} more fields are not read by a decoder",
            a[n].line,
            a[n].name,
            a.len() - n - 1
        ));
    } else if b.len() > n {
        diags.push(format!(
            "a decoder reads {} more fields than the text has, starting with `{}` (in {}; re-dump line {})",
            b.len() - n,
            b[n].name,
            b[n].path,
            b[n].line
        ));
    }
    if !diags.is_empty() {
        diags.push(format!("(re-dump of the assembled bytes: {} lines; `jxlt asm` then `jxlt dump` to inspect)", redump.lines().count()));
    }
    Ok(diags)
}

/// The bytes a view body denotes (it is ordinary JXLT data; an empty body is
/// no bytes, while an empty document is an error to the assembler).
fn view_bytes(body: &str) -> Result<Vec<u8>, String> {
    if body.trim().is_empty() {
        return Ok(Vec::new());
    }
    jxlt_asm::assemble("view", &format!("%jxlt 1\n{body}\n"), &Default::default()).map_err(|e| e.to_string())
}

/// Each view of the text is compared with the view of the same name and
/// occurrence in the re-dump, which the dumper derived from the data.
fn check_views(name: &str, src: &[View], redump: &[View], diags: &mut Vec<String>) {
    let mut seen: std::collections::HashMap<&str, usize> = Default::default();
    for v in src {
        let k = seen.entry(&v.name).or_default();
        let nth = *k;
        *k += 1;
        let Some(r) = redump.iter().filter(|r| r.name == v.name).nth(nth) else {
            diags.push(format!("{name}:{}: %view {} has no counterpart in the data", v.line, v.name));
            continue;
        };
        let (Ok(x), Ok(y)) = (view_bytes(&v.body), view_bytes(&r.body)) else {
            diags.push(format!("{name}:{}: %view {} is not plain data", v.line, v.name));
            continue;
        };
        if x != y {
            let at = x.iter().zip(&y).position(|(p, q)| p != q).unwrap_or(x.len().min(y.len()));
            diags.push(format!(
                "{name}:{}: %view {} does not match the data: differs at byte {at} ({} vs {} bytes; re-dump line {})",
                v.line,
                v.name,
                x.len(),
                y.len(),
                r.line
            ));
        }
    }
}

/// Keys as a map with lists expanded, `hybrid=` spread over the clusters
/// and an identity `map` dropped, so that equivalent spellings compare equal.
fn normalize_keys(text: &str) -> Result<std::collections::BTreeMap<String, String>, String> {
    let mut m = std::collections::BTreeMap::new();
    let mut rest = text.trim();
    while !rest.is_empty() {
        let end = if let Some(eq) = rest.find('=').filter(|&e| !rest[..e].contains(char::is_whitespace)) {
            let v = &rest[eq + 1..];
            eq + 1
                + match v.as_bytes().first() {
                    Some(b'[') => v.find(']').ok_or("unclosed [")? + 1,
                    Some(b'(') => v.find(')').ok_or("unclosed (")? + 1,
                    _ => v.find(char::is_whitespace).unwrap_or(v.len()),
                }
        } else {
            rest.find(char::is_whitespace).unwrap_or(rest.len())
        };
        let item = &rest[..end];
        rest = rest[end..].trim_start();
        let (k, v) = item.split_once('=').unwrap_or((item, ""));
        let v = if let Some(list) = v.strip_prefix('[').and_then(|l| l.strip_suffix(']')) {
            let mut out = Vec::new();
            for t in list.split_whitespace() {
                let (x, n) = t.split_once('*').unwrap_or((t, "1"));
                let n: usize = n.parse().map_err(|_| format!("bad repeat in `{t}`"))?;
                let x: i64 = x.parse().map_err(|_| format!("bad number `{x}`"))?;
                out.extend(std::iter::repeat_n(x.to_string(), n));
            }
            out.join(" ")
        } else {
            v.split_whitespace().collect::<Vec<_>>().join("").replace(' ', "")
        };
        m.insert(k.to_string(), v);
    }
    if m.get("map").is_some_and(|map| map.split(' ').enumerate().all(|(i, c)| c == i.to_string())) {
        m.remove("map");
    }
    let nclusters = m.get("map").map_or_else(
        || m.get("ctxs").and_then(|c| c.parse::<usize>().ok()).unwrap_or(1),
        |map| map.split(' ').filter_map(|c| c.parse::<usize>().ok()).max().map_or(1, |x| x + 1),
    );
    if let Some(h) = m.remove("hybrid") {
        for i in 0..nclusters {
            m.entry(format!("hybrid[{i}]")).or_insert_with(|| h.clone());
        }
    }
    // Trailing zeros of a histogram or length list carry no information.
    for (k, v) in m.iter_mut() {
        if k.starts_with("hist[") || k.starts_with("lengths[") {
            while let Some(t) = v.strip_suffix(" 0") {
                *v = t.to_string();
            }
        }
    }
    Ok(m)
}

/// Checks that a frozen header encodes the keys written next to it.
fn check_frozen(name: &str, f: &Frozen, decls: &str, diags: &mut Vec<String>) {
    let line = f.line;
    let keys = match normalize_keys(&f.keys) {
        Ok(k) => k,
        Err(e) => return diags.push(format!("{name}:{line}: frozen %code keys: {e}")),
    };
    let Some(ctxs) = keys.get("ctxs").and_then(|c| c.parse::<u32>().ok()) else { return };
    // The header bits, and their exact length (from a position report).
    let src = format!("%jxlt 1\n{decls}{}\n@0 align\n", f.header);
    let opts = jxlt_asm::Options { check_pos: false };
    let (bytes, report) = match jxlt_asm::assemble_with_report("header", &src, &opts) { Ok(x) => x, Err(e) => {
        return diags.push(format!("{name}:{line}: frozen %code header is not plain data: {e}"));
    } };
    let nbits = report.iter().filter(|r| &*r.loc.file == "header").map(|r| r.actual).max().unwrap_or(0);
    let mut r = crate::trace::Reader::new(&bytes);
    r.set_limit(nbits);
    let code = match crate::entropy::Code::parse(&mut r, ctxs) {
        Ok(c) => c,
        Err(e) => return diags.push(format!("{name}:{line}: frozen %code header does not parse as an entropy code with ctxs={ctxs}: {}", e.describe())),
    };
    if r.pos() != nbits {
        diags.push(format!("{name}:{line}: frozen %code header has {} bits after the entropy code", nbits - r.pos()));
    }
    let Ok(want) = normalize_keys(&crate::live::keys(&code, 3)) else { return };
    // Lists are shown compactly again.
    let show = |v: &str| {
        let items: Vec<&str> = v.split(' ').collect();
        if items.len() > 1 { crate::trace::compact_list(&items) } else { v.to_string() }
    };
    let mut bad = Vec::new();
    for (k, v) in &want {
        match keys.get(k) {
            Some(w) if w == v => {}
            Some(w) => bad.push(format!("{k}: keys say `{}`, header says `{}`", show(w), show(v))),
            // Pins the assembler fills in itself.
            None if k.starts_with("alphabet[") || k == "log_alpha" => {}
            None => bad.push(format!("{k}: missing (header says `{}`)", show(v))),
        }
    }
    for k in keys.keys() {
        let base = k.split('.').next().unwrap_or(k);
        if !want.contains_key(k) && !k.contains('.') && !want.contains_key(base) && k != "ans" {
            bad.push(format!("{k}: not in the header"));
        }
    }
    if !bad.is_empty() {
        diags.push(format!("{name}:{line}: frozen %code keys disagree with its header: {}", bad.join("; ")));
    }
}

/// Labels (or, for unlabeled blocks, kinds) of the blocks whose body starts
/// with `<collapsed>`, as `jxlt dump --collapse=...` writes them.
fn collapsed_sections(src: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut lines = src.lines().map(str::trim).filter(|l| !l.is_empty()).peekable();
    while let Some(l) = lines.next() {
        if !l.ends_with('{') || lines.peek() != Some(&"<collapsed>") {
            continue;
        }
        let mut words = l.split_whitespace().filter(|w| !w.starts_with('@'));
        let Some(first) = words.next() else { continue };
        let key = match first.strip_prefix('$') {
            Some(label) => label.to_string(),
            None => first.to_string(),
        };
        if !out.contains(&key) {
            out.push(key);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scans_fields() {
        let (f, v, z) = scan(
            "%jxlt 1\nA <x: 1> { a: u1 1 b: \"s:\" x\"00\" }\n$c %code frozen { k=1 } { q: u1 0 }\n%symbols $c { 0:1 }\nB { c: 2 }\n",
        );
        let names: Vec<_> = f.iter().map(|x| (x.name.as_str(), x.path.as_str())).collect();
        assert_eq!(names, vec![("a", "A"), ("b", "A"), ("c", "B")]);
        assert!(v.is_empty());
        assert_eq!((z.len(), z[0].keys.trim(), z[0].header.trim()), (1, "k=1", "q: u1 0"));
    }
}
