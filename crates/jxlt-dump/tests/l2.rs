//! Cross-checks the assembler's L2 encoder against the dumper's decoder:
//! random `%code`/`%symbols` texts are assembled, then decoded.

use jxlt_dump::entropy::{Code, Stream};
use jxlt_dump::trace::Reader;

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
    fn below(&mut self, n: u64) -> u64 {
        self.next() % n
    }
    /// Roughly geometric values, sometimes large.
    fn value(&mut self, scale: u32) -> u64 {
        let bits = self.below(scale as u64 + 1) as u32;
        self.next() & ((1u64 << bits) - 1)
    }
}

#[derive(Debug, Clone)]
enum El {
    Sym(u32, u64),
    Lz(u32, u64, u64),
    Raw(u32, u64),
}

struct Case {
    text: String,
    ctxs: u32,
    blocks: Vec<Vec<El>>,
    lz: Option<(u32, u32)>,
}

fn make_case(rng: &mut Rng) -> Case {
    let big = rng.below(4) == 0;
    let ctxs = 1 + rng.below(if big { 40 } else { 6 }) as u32;
    let prefix = rng.below(2) == 0;
    let lz77 = rng.below(3) == 0;
    let mut keys = format!("ctxs={ctxs}");
    let split = if prefix { rng.below(9) as u32 } else { rng.below(5) as u32 };
    let msb = rng.below(split as u64 + 1) as u32;
    let lsb = rng.below((split - msb) as u64 + 1) as u32;
    keys += &format!(" hybrid=({split},{msb},{lsb})");
    if prefix {
        keys += " prefix";
    }
    let num_dist = ctxs + lz77 as u32;
    let mut lz = None;
    if lz77 {
        let min_symbol = if prefix { 512 } else { 224 };
        let min_length = 3;
        keys += &format!(" lz77=({min_symbol},{min_length},2,1,0)");
        lz = Some((min_symbol, min_length));
    }
    if num_dist > 1 && rng.below(2) == 0 {
        // A random map without holes.
        let nclusters = 1 + rng.below(num_dist.min(12) as u64) as u32;
        let mut map: Vec<u32> = Vec::new();
        for i in 0..num_dist {
            map.push(if i < nclusters { i } else { rng.below(nclusters as u64) as u32 });
        }
        for i in (1..map.len()).rev() {
            let j = rng.below(i as u64 + 1) as usize;
            map.swap(i, j);
        }
        keys += &format!(" map=[{}]", map.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(" "));
        if nclusters <= 8 && rng.below(2) == 0 {
            keys += " map.method=entropy";
        }
        if rng.below(2) == 0 {
            keys += " map.mtf=1";
            if nclusters <= 8 {
                keys += " map.method=entropy";
            }
        }
    }
    let scale = if prefix { 20 } else { 10 };
    // Plain values must not hit LZ77's reserved tokens: keep them small.
    let max_plain = |v: u64| if lz77 { v.min(100) } else { v };
    let nblocks = 1 + rng.below(3) as usize;
    let mut blocks = Vec::new();
    let mut text = format!("%jxlt 1\n$c %code {{ {keys} }}\n");
    for _ in 0..nblocks {
        let n = rng.below(60) as usize;
        let mut els = Vec::new();
        let mut decoded = 0u64;
        for _ in 0..n {
            let ctx = rng.below(ctxs as u64) as u32;
            let r = rng.below(20);
            if lz77 && decoded > 0 && r == 0 {
                let len = 3 + rng.below(10);
                let dist = rng.below(decoded + 3);
                els.push(El::Lz(ctx, len, dist));
                decoded += len;
            } else if r == 1 {
                els.push(El::Raw(1 + rng.below(7) as u32, rng.below(2)));
            } else {
                els.push(El::Sym(ctx, max_plain(rng.value(scale))));
                decoded += 1;
            }
        }
        text += "%symbols $c {";
        for e in &els {
            match e {
                El::Sym(c, v) => text += &format!(" {c}:{v}"),
                El::Lz(c, l, d) => text += &format!(" {c}:lz({l}, {d})"),
                El::Raw(n, v) => text += &format!(" u{n} {v}"),
            }
        }
        text += " }\n";
        blocks.push(els);
    }
    text += "align\n";
    Case { text, ctxs, blocks, lz }
}

fn check(case: &Case) -> Result<(), String> {
    let bytes = jxlt_asm::assemble("case", &case.text, &Default::default()).map_err(|e| e.to_string())?;
    let mut r = Reader::new(&bytes);
    let code = Code::parse(&mut r, case.ctxs).map_err(|e| format!("header: {e:?}"))?;
    for (bi, els) in case.blocks.iter().enumerate() {
        let mut s = Stream::begin(&code, &mut r).map_err(|e| format!("{e:?}"))?;
        let mut window: Vec<u64> = Vec::new();
        for (ei, e) in els.iter().enumerate() {
            let at = format!("block {bi} element {ei} ({e:?})");
            match *e {
                El::Raw(n, v) => {
                    let got = r.bits(n, "raw").map_err(|x| format!("{at}: {x:?}"))?;
                    if got != v {
                        return Err(format!("{at}: raw {got}"));
                    }
                }
                El::Sym(c, v) => {
                    let got = s.read(&mut r, c).map_err(|x| format!("{at}: {x:?}"))? as u64;
                    if got != v {
                        return Err(format!("{at}: got {got}"));
                    }
                    window.push(v);
                }
                El::Lz(c, len, dist) => {
                    let _ = case.lz.unwrap();
                    let d = (dist + 1).min(window.len() as u64) as usize;
                    for _ in 0..len {
                        let want = window[window.len() - d];
                        let got = s.read(&mut r, c).map_err(|x| format!("{at}: {x:?}"))? as u64;
                        if got != want {
                            return Err(format!("{at}: copy got {got}, want {want}"));
                        }
                        window.push(want);
                    }
                }
            }
        }
        s.finish(&mut r).map_err(|e| format!("block {bi}: {e:?}"))?;
    }
    Ok(())
}

#[test]
fn l2_roundtrip() {
    let iters: u64 = std::env::var("JXLT_L2_ITERS").ok().and_then(|s| s.parse().ok()).unwrap_or(500);
    let mut rng = Rng(0x2545_f491_4f6c_dd1d);
    for i in 0..iters {
        let case = make_case(&mut rng);
        if let Err(e) = check(&case) {
            panic!("case {i}: {e}\n--- text ---\n{}", case.text);
        }
    }
}

#[test]
fn l2_hand_written() {
    // A one-leaf tree and a constant image.
    let text = "%jxlt 1\n$tree %code { ctxs=6 hybrid=(4,2,0) }\n%symbols $tree { 1:0 2:0 3:0 4:0 5:0 }\n\
                $img %code { ctxs=1 hybrid=(4,2,0) }\n%symbols $img ctx=0 { 0 0 0 0 0 0 0 0 }\nalign\n";
    let bytes = jxlt_asm::assemble("hand", text, &Default::default()).unwrap();
    let mut r = Reader::new(&bytes);
    let code = Code::parse(&mut r, 6).unwrap();
    let mut s = Stream::begin(&code, &mut r).unwrap();
    for c in 1..6 {
        assert_eq!(s.read(&mut r, c).unwrap(), 0);
    }
    s.finish(&mut r).unwrap();
    let code = Code::parse(&mut r, 1).unwrap();
    let mut s = Stream::begin(&code, &mut r).unwrap();
    for _ in 0..8 {
        assert_eq!(s.read(&mut r, 0).unwrap(), 0);
    }
    s.finish(&mut r).unwrap();
}

fn decode_all(text: &str, ctxs: u32, blocks: &[Vec<(u32, u32)>]) -> Result<(), String> {
    let bytes = jxlt_asm::assemble("pin", text, &Default::default()).map_err(|e| e.to_string())?;
    let mut r = Reader::new(&bytes);
    let code = Code::parse(&mut r, ctxs).map_err(|e| format!("{e:?}"))?;
    for b in blocks {
        let mut s = Stream::begin(&code, &mut r).map_err(|e| format!("{e:?}"))?;
        for &(c, v) in b {
            let got = s.read(&mut r, c).map_err(|e| format!("{e:?}"))?;
            if got != v {
                return Err(format!("got {got}, want {v}"));
            }
        }
        s.finish(&mut r).map_err(|e| format!("{e:?}"))?;
    }
    Ok(())
}

#[test]
fn l2_pinned_keys() {
    let syms = vec![(0, 1), (0, 2), (1, 0), (0, 3), (1, 1), (0, 1)];
    let body = "%symbols $c { 0:1 0:2 1:0 0:3 1:1 0:1 }\nalign\n";
    for keys in [
        "hist[0]=[0 2048 1024 1024] hist[1]=[1 1]",
        "hist[0]=[1 1 1 1] hist[0].method=flat hist[1]=[2048 2048] hist[1].method=general",
        "hist[0]=[512 1536 1024 1024] hist[0].shift=4 log_alpha=7",
        "map=[0 0] hist[0]=[1 2 1 1]",
        "prefix lengths[0]=[0 1 2 2] lengths[1]=[1 1]",
        "prefix alphabet[0]=9 alphabet[1]=2",
        "map=[0 0] prefix lengths[0]=[2 2 2 2 0 0 0 0 0]",
    ] {
        let text = format!("%jxlt 1\n$c %code {{ ctxs=2 hybrid=(4,0,0) {keys} }}\n{body}");
        if let Err(e) = decode_all(&text, 2, std::slice::from_ref(&syms)) {
            panic!("{keys}: {e}");
        }
    }
    // Unrepresentable or inconsistent pins are errors, not silent changes.
    for keys in ["hist[0]=[1 1 1 1] hist[0].method=simple", "hist[0]=[513 1535 1024 1024] hist[0].shift=4", "prefix lengths[0]=[1 1 1]", "hist[0]=[4096]"] {
        let text = format!("%jxlt 1\n$c %code {{ ctxs=2 hybrid=(4,0,0) {keys} }}\n{body}");
        assert!(jxlt_asm::assemble("pin", &text, &Default::default()).is_err(), "{keys} should fail");
    }
}

#[test]
fn l2_frozen_header() {
    // Assemble a live code, then freeze its header bits by hand and check
    // that the symbols still encode against the pinned distribution.
    let live = "%jxlt 1\n$c %code { ctxs=1 hybrid=(4,0,0) hist[0]=[1024 3072] }\n%symbols $c ctx=0 { 1 1 0 1 }\nalign\n";
    let a = jxlt_asm::assemble("live", live, &Default::default()).unwrap();
    // Header: lz77 0, (one distribution: no map), use_prefix 0, log_alpha-5 u2 0,
    // hybrid split u3 4, msb u3 0, lsb u3 0, then simple binary histogram.
    let frozen = "%jxlt 1\n$c %code frozen { ctxs=1 hybrid=(4,0,0) hist[0]=[1024 3072] log_alpha=5 } {\n\
                  u1 0 u1 0 u2 0 u3 4 u3 0 u3 0  u1 1 u1 1 u1 0 u1 1 u3 0 u12 1024\n}\n\
                  %symbols $c ctx=0 { 1 1 0 1 }\nalign\n";
    let b = jxlt_asm::assemble("frozen", frozen, &Default::default()).unwrap();
    assert_eq!(a, b);
    decode_all(frozen, 1, &[vec![(0, 1), (0, 1), (0, 0), (0, 1)]]).unwrap();
}
