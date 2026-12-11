//! Offline checks over `corpus/cases`, using the recorded `# expect:` lines
//! (no libjxl needed):
//! - every case round-trips through the dumper: `asm(dump(asm(case))) == asm(case)`;
//! - the dumper's `<!...>` markers agree with libjxl's recorded verdict,
//!   except for the cases in `corpus/known-disagreements.txt`.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

fn corpus() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../corpus")
}

fn cases() -> Vec<PathBuf> {
    let mut v = Vec::new();
    for area in std::fs::read_dir(corpus().join("cases")).unwrap() {
        for f in std::fs::read_dir(area.unwrap().path()).unwrap() {
            let p = f.unwrap().path();
            if p.extension().is_some_and(|e| e == "jxlt") {
                v.push(p);
            }
        }
    }
    v.sort();
    assert!(v.len() > 1000, "corpus looks incomplete: {} cases", v.len());
    v
}

fn name(p: &Path) -> String {
    p.strip_prefix(corpus().join("cases")).unwrap().to_string_lossy().into_owned()
}

/// "missed", "strict" or None; same rules as `run.py agree`.
fn verdict(src: &str, dump: &str) -> Option<&'static str> {
    let want = src.lines().find_map(|l| l.strip_prefix("# expect: ")).unwrap_or("");
    // Passes 4 and 5 only change output options (see run.py `rejected`).
    let rejects = !want.starts_with("ok ") || [" pass1=", " pass2=", " pass3="].iter().any(|p| want.contains(p));
    let marked = dump.contains("<!");
    match (rejects, marked) {
        (true, false) => Some("missed"),
        (false, true) => Some("strict"),
        _ => None,
    }
}

fn known() -> BTreeMap<String, String> {
    let text = std::fs::read_to_string(corpus().join("known-disagreements.txt")).unwrap();
    text.lines()
        .map(|l| l.split('#').next().unwrap().trim())
        .filter(|l| !l.is_empty())
        .map(|l| {
            let mut it = l.split_whitespace();
            let kind = it.next().unwrap().to_string();
            (it.next().expect("kind and case name").to_string(), kind)
        })
        .collect()
}

#[test]
fn corpus_roundtrips_and_agrees_with_libjxl() {
    let cases = cases();
    let n = std::thread::available_parallelism().map_or(4, |n| n.get());
    let results: Vec<(String, Result<Option<&'static str>, String>)> = std::thread::scope(|s| {
        let chunks: Vec<_> = cases
            .chunks(cases.len().div_ceil(n))
            .map(|chunk| {
                s.spawn(move || {
                    chunk
                        .iter()
                        .map(|p| {
                            let nm = name(p);
                            let src = std::fs::read_to_string(p).unwrap();
                            let r = std::panic::catch_unwind(|| {
                                let bin = jxlt_asm::assemble(&nm, &src, &jxlt_asm::Options::default())
                                    .map_err(|e| format!("assembly failed: {e}"))?;
                                let opts = jxlt_dump::Options { pos: jxlt_dump::print::PosMode::None, ..Default::default() };
                                let text = jxlt_dump::dump(&bin, &opts);
                                let again = jxlt_asm::assemble(&nm, &text, &jxlt_asm::Options::default())
                                    .map_err(|e| format!("re-assembly of the dump failed: {e}"))?;
                                if again != bin {
                                    return Err("dump does not round-trip".to_string());
                                }
                                Ok(verdict(&src, &text))
                            })
                            .unwrap_or_else(|e| {
                                let m = e.downcast_ref::<String>().cloned()
                                    .or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string()))
                                    .unwrap_or_default();
                                Err(format!("panic: {m}"))
                            });
                            (nm, r)
                        })
                        .collect::<Vec<_>>()
                })
            })
            .collect();
        chunks.into_iter().flat_map(|h| h.join().unwrap()).collect()
    });
    let known = known();
    let mut errors = Vec::new();
    let mut fixed = Vec::new();
    for (nm, r) in &results {
        match (r, known.get(nm)) {
            (Err(e), _) => errors.push(format!("{nm}: {e}")),
            (Ok(Some(k)), Some(kk)) if kk == k => {}
            (Ok(Some(k)), _) => errors.push(format!("{k:7} {nm} (new disagreement with libjxl)")),
            (Ok(None), Some(_)) => fixed.push(nm.clone()),
            (Ok(None), None) => {}
        }
    }
    for nm in known.keys() {
        if !results.iter().any(|(n, _)| n == nm) {
            errors.push(format!("{nm}: listed in known-disagreements.txt but not in the corpus"));
        }
    }
    if !fixed.is_empty() {
        errors.push(format!("now agreeing, remove from known-disagreements.txt:\n  {}", fixed.join("\n  ")));
    }
    assert!(errors.is_empty(), "{}", errors.join("\n"));
}
