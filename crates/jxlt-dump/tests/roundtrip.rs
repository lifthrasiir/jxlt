//! The central invariant: `asm(dump(f)) == f` for every input, valid or not.

use std::path::PathBuf;

use jxlt_dump::print::PosMode;

fn data_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../tests/data")
}

fn fixtures() -> Vec<(String, Vec<u8>)> {
    let mut v: Vec<_> = std::fs::read_dir(data_dir())
        .unwrap()
        .filter_map(|e| {
            let p = e.unwrap().path();
            (p.extension()? == "jxl").then(|| (p.file_name().unwrap().to_string_lossy().into_owned(), std::fs::read(&p).unwrap()))
        })
        .collect();
    v.sort();
    assert!(!v.is_empty());
    v
}

fn check(name: &str, data: &[u8], pos: PosMode) {
    let opts = jxlt_dump::Options { pos, ..Default::default() };
    let text = jxlt_dump::dump(data, &opts);
    let out = match jxlt_asm::assemble(name, &text, &jxlt_asm::Options::default()) {
        Ok(o) => o,
        Err(e) => panic!("{name}: assembly failed: {e}\n--- text ---\n{text}"),
    };
    if out != data {
        let at = out.iter().zip(data).position(|(a, b)| a != b).unwrap_or(out.len().min(data.len()));
        panic!("{name}: round trip differs at byte {at} (len {} vs {})\n--- text ---\n{text}", out.len(), data.len());
    }
}

#[test]
fn fixtures_roundtrip() {
    for (name, data) in fixtures() {
        for pos in [PosMode::None, PosMode::Blocks, PosMode::All] {
            check(&name, &data, pos);
        }
        let text = jxlt_dump::dump(&data, &Default::default());
        assert!(!text.contains("<!"), "{name}: unexpected anomaly in a valid file:\n{text}");
        assert!(!text.contains("<unsupported"), "{name}: a section is not interpreted:\n{text}");
    }
}

#[test]
fn no_prelude_roundtrip() {
    for (name, data) in fixtures() {
        let text = jxlt_dump::dump(&data, &jxlt_dump::Options { no_prelude: true, ..Default::default() });
        assert!(!text.contains("%prelude"));
        assert_eq!(jxlt_asm::assemble(&name, &text, &Default::default()).unwrap(), data, "{name}");
    }
}

/// Re-wraps a naked codestream into a container with several `jxlp` boxes.
fn split_into_jxlp(cs: &[u8], parts: &[usize]) -> Vec<u8> {
    let mut out = jxlt_dump::container::SIGNATURE.to_vec();
    out.extend_from_slice(&[0, 0, 0, 0x14]);
    out.extend_from_slice(b"ftypjxl \0\0\0\0jxl ");
    let mut cuts = vec![0];
    cuts.extend(parts.iter().map(|&p| p.min(cs.len())));
    cuts.push(cs.len());
    for (i, w) in cuts.windows(2).enumerate() {
        let chunk = &cs[w[0]..w[1]];
        let mut idx = i as u32;
        if i == cuts.len() - 2 {
            idx |= 0x8000_0000;
        }
        out.extend_from_slice(&(12 + chunk.len() as u32).to_be_bytes());
        out.extend_from_slice(b"jxlp");
        out.extend_from_slice(&idx.to_be_bytes());
        out.extend_from_slice(chunk);
    }
    out
}

#[test]
fn jxlp_container() {
    let cs = std::fs::read(data_dir().join("vardct_grad.jxl")).unwrap();
    let f = split_into_jxlp(&cs, &[3, 7, 100]);
    check("jxlp", &f, PosMode::Blocks);
    let text = jxlt_dump::dump(&f, &Default::default());
    assert!(text.contains("%splice cs[3, 7]"), "{text}");
    assert!(!text.contains("<!"), "{text}");
}

/// Small deterministic PRNG (xorshift64*).
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
    }

    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

fn mutate(rng: &mut Rng, data: &[u8]) -> Vec<u8> {
    let mut d = data.to_vec();
    match rng.below(5) {
        0 => {
            for _ in 0..1 + rng.below(3) {
                let i = rng.below(d.len() * 8);
                d[i / 8] ^= 1 << (i % 8);
            }
        }
        1 => d.truncate(rng.below(d.len())),
        2 => {
            let i = rng.below(d.len());
            d[i] = rng.next() as u8;
        }
        3 => {
            let i = rng.below(d.len() + 1);
            let n = 1 + rng.below(16);
            let junk: Vec<u8> = (0..n).map(|_| rng.next() as u8).collect();
            d.splice(i..i, junk);
        }
        _ => {
            // Bit flips confined to the headers, where structure is densest.
            let lim = d.len().min(40);
            let i = rng.below(lim * 8);
            d[i / 8] ^= 1 << (i % 8);
        }
    }
    d
}

#[test]
fn mutated_roundtrip() {
    let mut rng = Rng(0x9e37_79b9_7f4a_7c15);
    let fx = fixtures();
    let iters: usize = std::env::var("JXLT_FUZZ_ITERS").ok().and_then(|s| s.parse().ok()).unwrap_or(400);
    for it in 0..iters {
        let (name, data) = &fx[it % fx.len()];
        let m = mutate(&mut rng, data);
        check(&format!("{name}#{it}"), &m, PosMode::Blocks);
    }
}

#[test]
fn garbage_roundtrip() {
    let mut rng = Rng(42);
    for it in 0..200 {
        let n = rng.below(300);
        let mut d: Vec<u8> = (0..n).map(|_| rng.next() as u8).collect();
        match it % 3 {
            0 if d.len() >= 2 => d[..2].copy_from_slice(&[0xff, 0x0a]),
            1 if d.len() >= 12 => d[..12].copy_from_slice(&jxlt_dump::container::SIGNATURE),
            _ => {}
        }
        check(&format!("garbage#{it}"), &d, PosMode::Blocks);
    }
    check("empty", &[], PosMode::Blocks);
}

#[test]
fn frozen_roundtrip() {
    for (name, data) in fixtures() {
        let text = jxlt_dump::dump(&data, &jxlt_dump::Options { frozen: true, ..Default::default() });
        assert!(!text.contains("%symbols"), "{name}: --frozen still uses the live form");
        assert_eq!(jxlt_asm::assemble(&name, &text, &Default::default()).unwrap(), data, "{name}");
    }
}

/// Symbol streams of valid files use the live form; only streams nested in
/// frozen headers (context maps) may stay frozen.
#[test]
fn live_form_used() {
    for (name, data) in fixtures() {
        let text = jxlt_dump::dump(&data, &Default::default());
        let mut depth_frozen = 0i32;
        let mut depth = 0i32;
        for line in text.lines() {
            let l = line.trim();
            if l.contains("%code frozen") {
                depth_frozen = depth + 1;
            }
            depth += l.matches('{').count() as i32 - l.matches('}').count() as i32;
            if depth_frozen > 0 && depth < depth_frozen {
                depth_frozen = 0;
            }
            if l.starts_with("<c=") && depth_frozen == 0 {
                panic!("{name}: frozen symbol outside a frozen header: {l}");
            }
        }
    }
}

#[test]
fn collapse_roundtrip() {
    for (name, data) in fixtures() {
        for sel in ["all", "PassGroup", "HfGlobal", "LfGlobal,f0s1"] {
            let opts = jxlt_dump::Options { collapse: vec![sel.into()], ..Default::default() };
            let text = jxlt_dump::dump(&data, &opts);
            assert_eq!(jxlt_asm::assemble(&name, &text, &Default::default()).unwrap(), data, "{name} --collapse={sel}");
        }
    }
}

#[test]
fn lint_accepts_collapsed_dumps() {
    for (name, data) in fixtures() {
        for sel in ["all", "PassGroup", "f0s1"] {
            let opts = jxlt_dump::Options { collapse: vec![sel.into()], ..Default::default() };
            let text = jxlt_dump::dump(&data, &opts);
            assert_eq!(jxlt_dump::lint::lint(&name, &text).unwrap(), Vec::<String>::new(), "{name} --collapse={sel}");
        }
    }
}

#[test]
fn lint_dumps_are_clean() {
    for (name, data) in fixtures() {
        let text = jxlt_dump::dump(&data, &Default::default());
        assert_eq!(jxlt_dump::lint::lint(&name, &text).unwrap(), Vec::<String>::new(), "{name}");
    }
}

#[test]
fn lint_finds_structure_errors() {
    let data = std::fs::read(data_dir().join("tiny.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &jxlt_dump::Options { no_prelude: true, ..Default::default() });
    let renamed = text.replacen("    ratio: u3", "    aspect: u3", 1);
    let d = jxlt_dump::lint::lint("t", &renamed).unwrap();
    assert!(d[0].contains("`aspect`") && d[0].contains("`ratio`"), "{d:?}");
    let removed: String = text.lines().filter(|l| !l.trim_start().starts_with("ratio:")).map(|l| format!("{l}\n")).collect();
    let d = jxlt_dump::lint::lint("t", &removed).unwrap();
    assert!(d.iter().any(|x| x.contains("<!")), "{d:?}");
}

#[test]
fn fmt_is_identity_on_dumps_and_fixes_edits() {
    use jxlt_dump::fmt::{Mode, fmt};
    for (name, data) in fixtures() {
        let text = jxlt_dump::dump(&data, &jxlt_dump::Options { pos: PosMode::All, ..Default::default() });
        let f = fmt(&name, &text, Mode::Positions).unwrap();
        assert!(f.text == text && f.notes.is_empty(), "{name}: fmt changed a dump");
        for mode in [Mode::Canonical, Mode::Expand] {
            let t = fmt(&name, &text, mode).unwrap().text;
            assert_eq!(jxlt_asm::assemble(&name, &t, &Default::default()).unwrap(), data, "{name} {mode:?}");
        }
    }
    // Inserting bits breaks every later assertion; fmt repairs them.
    let data = std::fs::read(data_dir().join("tiny.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &jxlt_dump::Options { pos: PosMode::All, ..Default::default() });
    let edited = text.replacen("<1:1 xsize=1>", "<1:1 xsize=1> u3 0", 1);
    assert!(jxlt_asm::assemble("t", &edited, &Default::default()).is_err());
    let fixed = fmt("t", &edited, Mode::Positions).unwrap().text;
    let loose = jxlt_asm::Options { check_pos: false };
    assert_eq!(
        jxlt_asm::assemble("t", &fixed, &Default::default()).unwrap(),
        jxlt_asm::assemble("t", &edited, &loose).unwrap()
    );
}

#[test]
fn brob_view_checked_by_lint() {
    let data = std::fs::read(data_dir().join("brob_meta.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &Default::default());
    assert!(text.contains("%view brotli") && text.contains("<dc:title>jxlt brob test</dc:t"));
    assert!(jxlt_dump::lint::lint("t", &text).unwrap().is_empty());
    let edited = text.replacen("jxlt brob test</dc:t", "jxlt BROB test</dc:t", 1);
    // Views are not emitted, so the bytes are unchanged; lint notices.
    assert_eq!(jxlt_asm::assemble("t", &edited, &Default::default()).unwrap(), data);
    let d = jxlt_dump::lint::lint("t", &edited).unwrap();
    assert!(d[0].contains("%view brotli does not match"), "{d:?}");
}

/// Patches must name a slot that an earlier frame saved (before the color
/// transform) and fit inside it.
#[test]
fn patches_check_reference_slot() {
    let data = std::fs::read(data_dir().join("patches_ref.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &jxlt_dump::Options { no_prelude: true, ..Default::default() });
    let from = "save_as_reference: U32[0 | 1 | 2 | 3] 3";
    assert!(text.contains(from));
    let edited = text.replacen(from, "save_as_reference: U32[0 | 1 | 2 | 3] 2", 1);
    let bytes = jxlt_asm::assemble("t", &edited, &Default::default()).unwrap();
    let redump = jxlt_dump::dump(&bytes, &Default::default());
    assert!(redump.contains("invalid reference frame ID"), "slot change not detected");
}

/// Quantization tables pass the decode-time checks but have weights out of
/// range once computed (`EnsureComputed`): the frame must be flagged.
#[test]
fn quant_tables_checked_when_computed() {
    let data = std::fs::read(data_dir().join("vardct_grad.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &jxlt_dump::Options { pos: PosMode::None, no_prelude: true, ..Default::default() });
    let band = "num_distance_bands_minus_1: u4 1 ".to_string() + &"distance_band: F16 65504 distance_band: F16 65504 ".repeat(3);
    let table = format!("QuantEncoding {{ mode: u3 6 DctParams {{ {band} }} }}\n");
    let custom = format!("DequantMatrices {{ all_default: u1 false\n{} }}", table.repeat(17));
    let at = text.find("DequantMatrices {").unwrap();
    let end = at + text[at..].find('}').unwrap() + 1;
    let edited = format!("{}{custom}{}", &text[..at], &text[end..]);
    let bytes = jxlt_asm::assemble("t", &edited, &Default::default()).unwrap();
    let redump = jxlt_dump::dump(&bytes, &Default::default());
    assert!(redump.contains("Invalid quantization table"), "out-of-range weights not detected");
}

/// A frozen %code whose keys disagree with its header bits gets a specific
/// diagnostic, even when the disagreement keeps the text from assembling.
#[test]
fn lint_checks_frozen_header_keys() {
    // A big context map with LZ77 in its nested stream keeps the header frozen.
    let data = std::fs::read(data_dir().join("noise_lossy.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &Default::default());
    let from = "%code frozen { ctxs=1485 hybrid=(4,2,0)";
    assert!(text.contains(from));
    let edited = text.replacen(from, "%code frozen { ctxs=1485 hybrid=(4,0,0)", 1);
    let err = jxlt_dump::lint::lint("t", &edited).unwrap_err();
    assert!(err.contains("keys say `(4,0,0)`, header says `(4,2,0)`"), "{err}");
}

/// A prelude `%def` named like a block would make `Name <...> {` parse as a
/// field encoding.
#[test]
fn prelude_defs_are_not_block_names() {
    let defs = jxlt_asm::prelude_tables("jxl-2024").unwrap().defs;
    let corpus = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../corpus/cases");
    let mut texts: Vec<String> = fixtures().iter().map(|(_, d)| jxlt_dump::dump(d, &Default::default())).collect();
    for area in std::fs::read_dir(corpus).unwrap() {
        for f in std::fs::read_dir(area.unwrap().path()).unwrap() {
            let p = f.unwrap().path();
            if p.extension().is_some_and(|e| e == "jxlt") {
                texts.push(std::fs::read_to_string(p).unwrap());
            }
        }
    }
    for t in &texts {
        for l in t.lines() {
            let l = l.trim();
            if !l.ends_with('{') {
                continue;
            }
            for w in l.split_whitespace().filter(|w| !w.starts_with(['@', '$'])).take(1) {
                assert!(!defs.contains_key(w), "block `{w}` is also a prelude %def: {l}");
            }
        }
    }
}

/// libjxl serializes prefix code lengths with brotli's rule (repeat codes,
/// hskip); such codes still dump live, via `lengths.method=brotli`.
#[test]
fn libjxl_prefix_codes_are_live() {
    let data = std::fs::read(data_dir().join("icc_prefix_rle.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &Default::default());
    assert!(text.contains("lengths.method=brotli"), "{text}");
    assert!(!text.lines().any(|l| l.contains("%code frozen") && l.contains(" prefix")), "{text}");
}

/// Codes written by libjxl (cjxl 0.11, and 0.14 for glyphs_v014) dump live through the libjxl
/// serialization rules; only big context maps whose nested stream uses LZ77
/// stay frozen, and the fixtures below have none.
#[test]
fn libjxl_ans_codes_are_live() {
    let frozen_ok = ["container_big", "dc_frame", "jpeg_420", "jpeg_422", "noise_lossy", "patches_lossy", "perm_big", "prog_big"];
    let mut live = 0;
    for (name, data) in fixtures() {
        let text = jxlt_dump::dump(&data, &Default::default());
        live += text.matches("hist.rule=libjxl_0_7").count();
        if !frozen_ok.iter().any(|f| name == format!("{f}.jxl")) {
            assert!(!text.contains("%code frozen"), "{name}: frozen code");
        }
    }
    assert!(live >= 40, "only {live} codes live with the libjxl rules");
    // libjxl 0.12+ serializes histograms differently.
    let data = std::fs::read(data_dir().join("glyphs_v014.jxl")).unwrap();
    let text = jxlt_dump::dump(&data, &Default::default());
    assert!(text.contains("hist.rule=libjxl_0_12") && !text.contains("%code frozen"), "{text}");
}

/// libjxl reads zeros past the end of an AC group and checks the bounds only
/// after the group: a block whose coefficients run past the end fails the
/// per-block checks first, as in libjxl.
#[test]
fn ac_group_reads_zeros_past_the_end() {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../corpus/cases/jpeg/cs_nzeros_left.jxlt");
    let text = std::fs::read_to_string(path).unwrap();
    let bytes = jxlt_asm::assemble("t", &text, &Default::default()).unwrap();
    let dump = jxlt_dump::dump(&bytes, &Default::default());
    assert!(dump.contains("Invalid AC: nzeros at end of block is 21"), "{}", dump.lines().filter(|l| l.contains("<!error")).collect::<Vec<_>>().join("\n"));
}

/// An empty brotli payload dumps as an empty `%view brotli {}`, which lint
/// must accept as zero bytes.
#[test]
fn lint_accepts_empty_view() {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../corpus/cases/jpeg/jbrd_empty_payload_ok.jxlt");
    let text = std::fs::read_to_string(path).unwrap();
    let bytes = jxlt_asm::assemble("t", &text, &Default::default()).unwrap();
    let dump = jxlt_dump::dump(&bytes, &Default::default());
    assert!(dump.contains("%view brotli {\n"));
    assert_eq!(jxlt_dump::lint::lint("t", &dump).unwrap(), Vec::<String>::new());
}
