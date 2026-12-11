//! The JPEG reconstruction box `jbrd`: libjxl's `JPEGData::VisitFields`
//! (jpeg_data.cc) followed by a brotli stream with the marker contents
//! (dec_jpeg_data.cc).
//!
//! The dumper reads the bit-coded header into fields and keeps the brotli
//! stream as bytes with a `%view brotli` of its content. Everything libjxl
//! rejects is flagged: while reading (the problem aborts the header and the
//! rest of the box is dumped raw), after the header (marker order versus
//! tables, brotli stream), and once the codestream and the other boxes are
//! known ([`finish`]: the Exif/XMP boxes, the ICC profile, and what
//! the codestream must look like to be written as JPEG).
//!
//! Not checked: everything that depends on the coefficients themselves
//! (the Huffman codes lacking a symbol the blocks need, how many padding
//! bits the scans consume, coefficient range).

use jxlt_asm::ast::Dist;

use crate::print::quote;
use crate::trace::{Error, R, Reader, Tok, c, d};

/// Tables of libjxl's `JPEGData` that the later checks need.
#[derive(Debug, Clone, Default)]
pub struct Header {
    pub markers: Vec<u8>,
    /// (type, size) of each APP marker; size is the length field plus one.
    pub apps: Vec<(u32, usize)>,
    /// Size of each COM marker.
    pub coms: Vec<usize>,
    /// `is_last` of each quant table.
    pub quant_last: Vec<bool>,
    pub num_components: usize,
    pub scans: usize,
    pub inter: Vec<usize>,
    pub tail_len: usize,
    pub padding_bits: Option<u32>,
    pub restart_interval: Option<u32>,
    /// What the JPEG writer does with each scan.
    pub sims: Vec<ScanSim>,
}

/// A scan as the JPEG writer sees it.
#[derive(Debug, Clone, Default)]
pub struct ScanSim {
    /// (component, AC table, DC table) of the scan's components.
    pub comps: Vec<(usize, usize, usize)>,
    /// Blocks that get extra zero runs; each needs the AC code of its
    /// component to have the symbol 0xf0 (otherwise the writer fails).
    pub extra_zero_blocks: Vec<u32>,
    /// Whether the AC code of each component has 0xf0 when the scan comes.
    pub ac_f0: Vec<bool>,
    /// The scan writes extra zero runs at all (not a DC-only or refinement scan).
    pub zero_runs_used: bool,
    /// A DRI marker came before the scan.
    pub restarts: bool,
}

/// A parsed `HuffmanCode`.
struct Code {
    /// `is_ac << 4 | id`
    slot: u32,
    last: bool,
    /// Number of symbols, including the EOI pseudo-symbol.
    n: u32,
    /// Which of the 256 real symbols it has.
    has: [bool; 256],
}

/// A parsed `Scan` and its `ScanData`.
struct ScanDesc {
    ss: u32,
    se: u32,
    ah: u32,
    al: u32,
    comps: Vec<(usize, usize, usize)>,
    extra: Vec<u32>,
}

/// What `dump_container` leaves for [`finish`].
#[derive(Debug, Clone)]
pub struct Info {
    /// Label of the box block.
    pub label: String,
    /// The header, if it could be read.
    pub header: Option<Header>,
    /// Codestream bytes in the boxes before this one: the decoder attaches
    /// the JPEG data to the frame only if it reads this box before it has
    /// finished the frame header and TOC.
    pub cs_before: u64,
    /// Content size of the first `Exif` box (`u64::MAX` if unknown).
    pub exif: Option<u64>,
    /// Content size of the first `xml ` box.
    pub xml: Option<u64>,
}

/// What the first frame of the codestream says about JPEG output.
#[derive(Debug, Clone, Default)]
pub struct FrameFacts {
    pub xyb: bool,
    pub modular: bool,
    pub xsize: u64,
    pub ysize: u64,
    pub cfl_ok: bool,
    pub quant_ok: bool,
    pub quant_range_ok: bool,
    pub non_dct: bool,
    /// An AC coefficient of the Y channel is beyond the JPEG range.
    pub coeff_overflow: bool,
    /// Sampling factors (h, v) of each channel (X, Y, B order).
    pub samp: [(u64, u64); 3],
    /// The color transform is YCbCr (else none).
    pub ycbcr: bool,
}

pub fn frame_facts(
    info: &crate::headers::ImageInfo,
    f: &crate::frame::FrameInfo,
    st: &crate::sections::FrameState,
) -> FrameFacts {
    FrameFacts {
        xyb: info.xyb_encoded,
        modular: f.modular,
        xsize: f.xsize,
        ysize: f.ysize,
        cfl_ok: st.cfl_jpeg_ok,
        quant_ok: st.vardct.quant_jpeg_ok,
        quant_range_ok: st.vardct.quant_jpeg_range_ok,
        non_dct: st.vardct.used_acs & !1 != 0,
        coeff_overflow: st.jpeg_coeff_overflow,
        samp: std::array::from_fn(|c| {
            const H: [u64; 4] = [0, 1, 1, 0];
            const V: [u64; 4] = [0, 1, 0, 1];
            (1 << H[f.chroma_modes[c] as usize], 1 << V[f.chroma_modes[c] as usize])
        }),
        ycbcr: f.do_ycbcr,
    }
}

const APP_TAG_ICC: usize = 17;
const APP_TAG_EXIF: usize = 3 + 6;
const APP_TAG_XMP: usize = 3 + 29;
const TYPE_NAMES: [&str; 4] = ["unknown", "icc", "exif", "xmp"];
const MAX_BLOCK_ID: u32 = 3 << 26;

/// Runs `f`; if it runs out of data, the bits it consumed are given back.
fn rd<T>(r: &mut Reader, f: impl FnOnce(&mut Reader) -> R<T>) -> R<T> {
    let cp = r.checkpoint();
    let v = f(r);
    if matches!(v, Err(Error::Eof { .. })) {
        r.rollback(cp);
    }
    v
}

fn bits(r: &mut Reader, n: u32, name: &str) -> R<u32> {
    rd(r, |r| r.bits_dec(n, name)).map(|v| v as u32)
}

fn flag(r: &mut Reader, name: &str) -> R<bool> {
    rd(r, |r| r.bool(name))
}

fn u32f(r: &mut Reader, dists: [Dist; 4], name: &str) -> R<u32> {
    rd(r, |r| r.u32(dists, name))
}

fn fail<T>(r: &Reader, msg: String) -> R<T> {
    r.invalid(msg)
}

/// Reads the `JPEGData` bundle.
fn header(r: &mut Reader, e: &mut Vec<String>) -> R<Header> {
    let mut h = Header::default();
    flag(r, "is_gray")?;
    let (mut num_app, mut num_com, mut num_inter, mut has_dri) = (0, 0, 0, false);
    let mut progressive = false;
    loop {
        let m = bits(r, 6, "marker")? as u8 + 0xc0;
        r.note(marker_name(m));
        h.markers.push(m);
        if m & 0xf0 == 0xe0 {
            num_app += 1;
        }
        match m {
            0xfe => num_com += 1,
            0xda => h.scans += 1,
            0xff => num_inter += 1,
            0xdd => has_dri = true,
            _ => {}
        }
        if h.markers.len() > 16384 {
            return fail(r, format!("Too many markers: {}", h.markers.len()));
        }
        if m == 0xd9 {
            break;
        }
    }
    if h.scans == 0 {
        return fail(r, "JPEG: no scans".into());
    }
    for _ in 0..num_app {
        let t = u32f(r, [c(0), c(1), d(1, 2), d(2, 4)], "app_marker_type")?;
        r.note(TYPE_NAMES.get(t as usize).copied().unwrap_or("invalid"));
        if t > 3 {
            return fail(r, format!("Unknown app marker type {t}"));
        }
        let len = bits(r, 16, "len")? as usize + 1;
        if len < 3 {
            return fail(r, format!("Invalid marker size: {len}"));
        }
        h.apps.push((t, len));
    }
    for _ in 0..num_com {
        let len = bits(r, 16, "len")? as usize + 1;
        if len < 3 {
            return fail(r, format!("Invalid marker size: {len}"));
        }
        h.coms.push(len);
    }
    let nq = u32f(r, [c(1), c(2), c(3), c(4)], "num_quant_tables")? as usize;
    if nq == 4 {
        return fail(r, "Invalid number of quant tables".into());
    }
    for _ in 0..nq {
        r.begin("QuantTable");
        bits(r, 1, "precision")?;
        bits(r, 2, "index")?;
        let last = flag(r, "is_last")?;
        h.quant_last.push(last);
        r.end();
    }
    let ctype = bits(r, 2, "component_type")?;
    r.note(["gray", "ycbcr", "rgb", "custom"][ctype as usize]);
    h.num_components = match ctype {
        0 => 1,
        1 | 2 => 3,
        _ => {
            let n = u32f(r, [c(1), c(2), c(3), c(4)], "num_components")? as usize;
            if n != 1 && n != 3 {
                return fail(r, format!("Invalid number of components: {n}"));
            }
            for _ in 0..n {
                bits(r, 8, "id")?;
            }
            n
        }
    };
    let mut used = 0u32;
    for i in 0..h.num_components {
        let q = bits(r, 2, "quant_idx")?;
        if q as usize >= nq {
            return fail(r, format!("Invalid quant table for component {i}: {q}"));
        }
        used |= 1 << q;
    }
    if nq > 0 && used & 1 == 0 {
        return fail(r, "First quant table unused.".into());
    }
    // The quant table values are not part of the stream: a table that no
    // component uses is a copy of the previous one by construction.

    let nh = u32f(r, [c(4), d(3, 2), d(4, 10), d(6, 26)], "num_huffman_codes")?;
    let mut codes: Vec<Code> = Vec::new();
    for _ in 0..nh {
        r.begin("HuffmanCode");
        let is_ac = flag(r, "is_ac")?;
        let id = bits(r, 2, "id")?;
        let last = flag(r, "is_last")?;
        let mut counts = [0u32; 17];
        let mut n = 0u32;
        for cnt in &mut counts {
            *cnt = u32f(r, [c(0), c(1), d(3, 2), d(8, 0)], "count")?;
            n += *cnt;
        }
        let mut has = [false; 256];
        if n > 0 {
            if n > 257 {
                return fail(r, format!("Huffman code too large ({n})"));
            }
            let mut distinct = 0;
            let mut out_of_dc = false;
            let mut last_v = 0;
            for _ in 0..n {
                last_v = u32f(r, [d(2, 0), d(2, 4), d(4, 8), d(8, 1)], "value")?;
                if last_v < 256 {
                    if !has[last_v as usize] {
                        distinct += 1;
                    }
                    has[last_v as usize] = true;
                    out_of_dc |= last_v >= 12;
                }
            }
            if last_v != 256 {
                return fail(r, "Missing EOI symbol".into());
            }
            if distinct + 1 != n {
                return fail(r, "Duplicate Huffman symbols".into());
            }
            if !is_ac && out_of_dc {
                return fail(r, "Huffman symbols out of DC range".into());
            }
        }
        codes.push(Code { slot: (is_ac as u32) << 4 | id, last, n, has });
        r.end();
    }
    let mut scans: Vec<ScanDesc> = Vec::new();
    for _ in 0..h.scans {
        r.begin("Scan");
        let nc = u32f(r, [c(1), c(2), c(3), c(4)], "num_components")? as usize;
        if nc >= 4 {
            return fail(r, "Invalid number of components in SOS marker".into());
        }
        let ss = bits(r, 6, "Ss")?;
        let se = bits(r, 6, "Se")?;
        let al = bits(r, 4, "Al")?;
        let ah = bits(r, 4, "Ah")?;
        let mut comps = Vec::new();
        for _ in 0..nc {
            let idx = bits(r, 2, "comp_idx")? as usize;
            if idx >= h.num_components {
                return fail(r, "Invalid component idx in SOS marker".into());
            }
            let ac = bits(r, 2, "ac_tbl_idx")? as usize;
            let dc = bits(r, 2, "dc_tbl_idx")? as usize;
            comps.push((idx, ac, dc));
        }
        u32f(r, [c(0), c(1), c(2), d(3, 3)], "last_needed_pass")?;
        r.end();
        scans.push(ScanDesc { ss, se, ah, al, comps, extra: Vec::new() });
    }
    if has_dri {
        h.restart_interval = Some(bits(r, 16, "restart_interval")?);
    }
    let block_delta = [c(0), d(3, 1), d(5, 9), d(28, 41)];
    let count_dists = [c(0), d(2, 1), d(4, 4), d(16, 20)];
    for scan in &mut scans {
        r.begin("ScanData");
        let n = u32f(r, count_dists, "num_reset_points")?;
        let mut last = -1i64;
        for _ in 0..n {
            let idx = u32f(r, block_delta, "reset_point")? as i64 + last + 1;
            if idx >= MAX_BLOCK_ID as i64 {
                return fail(r, format!("Invalid block ID: {idx}"));
            }
            last = idx;
        }
        let n = u32f(r, count_dists, "num_extra_zero_runs")?;
        last = -1;
        for _ in 0..n {
            r.begin("ExtraZeroRun");
            let runs = u32f(r, [c(1), d(2, 2), d(4, 5), d(8, 20)], "num_extra_zero_runs")?;
            let idx = u32f(r, block_delta, "block_idx")? as i64 + last + 1;
            if runs > 4 {
                return fail(r, format!("Invalid number of extra zero runs: {runs}"));
            }
            if idx > MAX_BLOCK_ID as i64 {
                return fail(r, format!("Invalid block ID: {idx}"));
            }
            last = idx;
            scan.extra.push(idx as u32);
            r.end();
        }
        r.end();
    }
    for _ in 0..num_inter {
        h.inter.push(bits(r, 16, "len")? as usize);
    }
    h.tail_len = u32f(r, [c(0), d(8, 1), d(16, 257), d(22, 65793)], "tail_data_len")? as usize;
    if flag(r, "has_zero_padding_bit")? {
        let nbit = bits(r, 24, "nbit")?;
        h.padding_bits = Some(nbit);
        // CheckHasEnoughBits
        if nbit as u64 > r.remaining() {
            return fail(r, "Not enough bytes for header".into());
        }
        if nbit <= 4096 {
            for _ in 0..nbit {
                flag(r, "padding_bit")?;
            }
        } else {
            r.raw(nbit as u64)?;
        }
    }
    rd(r, |r| r.align())?;

    // Marker order versus the tables.
    let (mut dc_ok, mut ac_ok) = ([false; 4], [false; 4]);
    let (mut next_code, mut next_scan) = (0, 0);
    for &m in &h.markers {
        match m {
            0xc2 => progressive = true,
            0xc4 => {
                while next_code < codes.len() {
                    let code = &codes[next_code];
                    next_code += 1;
                    if code.slot & 0x10 != 0 {
                        ac_ok[(code.slot & 3) as usize] = true;
                    } else {
                        dc_ok[(code.slot & 3) as usize] = true;
                    }
                    if code.last {
                        break;
                    }
                }
            }
            0xda => {
                let sc = &scans[next_scan];
                next_scan += 1;
                for &(_, ac, dc) in &sc.comps {
                    if (!progressive || sc.ss == 0) && !dc_ok[dc] {
                        e.push("DC Huffman table used before defined".into());
                    }
                    if (!progressive || sc.ss != 0 || sc.se != 0) && !ac_ok[ac] {
                        e.push("AC Huffman table used before defined".into());
                    }
                }
            }
            _ => {}
        }
    }
    writer_checks(&mut h, &codes, &scans, e);
    Ok(h)
}

fn marker_name(m: u8) -> String {
    let n = match m {
        0xc0 => "SOF0",
        0xc1 => "SOF1",
        0xc2 => "SOF2",
        0xc4 => "DHT",
        0xd0..=0xd7 => "RST",
        0xd8 => "SOI",
        0xd9 => "EOI",
        0xda => "SOS",
        0xdb => "DQT",
        0xdd => "DRI",
        0xe0..=0xef => "APP",
        0xfe => "COM",
        0xff => "inter-marker data",
        _ => "",
    };
    if n.is_empty() { format!("0x{m:02x}") } else { format!("0x{m:02x} {n}") }
}

/// What the JPEG writer (dec_jpeg_data_writer.cc) refuses without looking
/// at coefficients: markers it does not know, DHT/DQT markers without
/// codes/tables left, scans using Huffman tables never filled.
fn writer_checks(h: &mut Header, codes: &[Code], scans: &[ScanDesc], e: &mut Vec<String>) {
    let (mut dht, mut dqt, mut scan) = (0, 0, 0);
    // The symbols of the Huffman tables as the writer filled them.
    let mut dc_tab: [Option<&[bool; 256]>; 4] = [None; 4];
    let mut ac_tab: [Option<&[bool; 256]>; 4] = [None; 4];
    let (mut progressive, mut dri) = (false, false);
    let markers = h.markers.clone();
    for m in markers {
        match m {
            0xc0..=0xc2 => progressive = m == 0xc2,
            0xc9 | 0xca => {}
            0xc4 => loop {
                if dht >= codes.len() {
                    e.push("JPEG writer: more DHT markers than Huffman codes (EncodeDHT)".into());
                    return;
                }
                let code = &codes[dht];
                dht += 1;
                if code.n == 0 {
                    break;
                }
                let tab = if code.slot & 0x10 != 0 { &mut ac_tab } else { &mut dc_tab };
                tab[(code.slot & 3) as usize] = Some(&code.has);
                if code.last {
                    break;
                }
            },
            0xdd => dri = true,
            0xd0..=0xd7 | 0xd9 | 0xe0..=0xef | 0xfe | 0xff => {}
            0xda => {
                let sc = &scans[scan];
                scan += 1;
                let (ss, se, ah, al) = if progressive { (sc.ss, sc.se, sc.ah, sc.al) } else { (0, 63, 0, 0) };
                let mut sim = ScanSim { comps: sc.comps.clone(), extra_zero_blocks: sc.extra.clone(), restarts: dri, ..Default::default() };
                for &(_, ac, dc) in &sc.comps {
                    if ss == 0 && dc_tab[dc].is_none() {
                        e.push("JPEG writer: DC Huffman table was never filled (empty or missing DHT code)".into());
                        return;
                    }
                    if (ss != 0 || se != 0) && ac_tab[ac].is_none() {
                        e.push("JPEG writer: AC Huffman table was never filled (empty or missing DHT code)".into());
                        return;
                    }
                    sim.ac_f0.push(ac_tab[ac].is_some_and(|t| t[0xf0]));
                }
                // EncodeDCTBlockSequential / EncodeDCTBlockProgressive write the
                // extra zero runs; the DC-only and refinement scans do not.
                let sequential = !progressive || (ah == 0 && al == 0 && ss == 0 && se == 63);
                sim.zero_runs_used = sequential || (ah == 0 && ss.max(1) <= se);
                h.sims.push(sim);
            }
            0xdb => loop {
                if dqt >= h.quant_last.len() {
                    e.push("JPEG writer: more DQT markers than quant tables (EncodeDQT)".into());
                    return;
                }
                dqt += 1;
                if h.quant_last[dqt - 1] {
                    break;
                }
            },
            _ => {
                e.push(format!("JPEG writer: unknown marker 0x{m:02x} (SerializeSection)"));
                return;
            }
        }
    }
}

const VIEW_LIMIT: usize = 64 << 20;

/// The brotli stream of the box, read the way `DecodeJPEGData` does.
/// Returns the decompressed bytes if the stream itself is sound.
fn tail(comp: &[u8], h: &Header, e: &mut Vec<String>) -> Option<Vec<u8>> {
    use brotli_decompressor::{BrotliDecompressStream, BrotliResult, BrotliState, StandardAlloc};
    let mut st = BrotliState::new(StandardAlloc::default(), StandardAlloc::default(), StandardAlloc::default());
    let (mut avail_in, mut in_off) = (comp.len(), 0usize);
    let mut all: Vec<u8> = Vec::new();
    let mut total_out = 0usize;
    let mut buf = vec![0u8; 1 << 16];
    // Reads `n` bytes; returns the first three.
    let mut read = |n: usize, e: &mut Vec<String>| -> Result<[u8; 3], ()> {
        let mut first = [0u8; 3];
        let mut done = 0;
        while done < n {
            let want = (n - done).min(buf.len());
            let (mut avail_out, mut out_off) = (want, 0usize);
            while avail_out != 0 {
                if brotli_decompressor::BrotliDecoderIsFinished(&st) {
                    e.push("Not enough decompressed output".into());
                    return Err(());
                }
                let res = BrotliDecompressStream(
                    &mut avail_in,
                    &mut in_off,
                    comp,
                    &mut avail_out,
                    &mut out_off,
                    &mut buf,
                    &mut total_out,
                    &mut st,
                );
                if !matches!(res, BrotliResult::NeedsMoreOutput | BrotliResult::ResultSuccess) {
                    let why = match res {
                        BrotliResult::NeedsMoreInput => "the stream ends early".to_string(),
                        _ => format!("{:?}", st.error_code),
                    };
                    e.push(format!("Brotli decoding error: {why}"));
                    return Err(());
                }
            }
            for (i, &b) in buf[..want].iter().enumerate() {
                if done + i < 3 {
                    first[done + i] = b;
                }
            }
            if all.len() + want <= VIEW_LIMIT {
                all.extend_from_slice(&buf[..want]);
            }
            done += want;
        }
        Ok(first)
    };
    let marker_ok = |first: [u8; 3], size: usize, e: &mut Vec<String>| {
        if first[1] as usize * 256 + first[2] as usize + 1 != size {
            e.push("Incorrect marker size".into());
        }
    };
    for &(t, size) in &h.apps {
        match t {
            0 => match read(size, e) {
                Ok(f) => marker_ok(f, size, e),
                Err(()) => return None,
            },
            1 if size < APP_TAG_ICC => e.push("ICC markers must be at least 17 bytes".into()),
            _ => {}
        }
    }
    for &(t, size) in &h.apps {
        if t == 2 && size < APP_TAG_EXIF {
            e.push("Incorrect Exif marker size".into());
        }
        if t == 3 && size < APP_TAG_XMP {
            e.push("Incorrect XMP marker size".into());
        }
    }
    for &size in &h.coms {
        match read(size, e) {
            Ok(f) => marker_ok(f, size, e),
            Err(()) => return None,
        }
    }
    for &n in h.inter.iter().chain(std::iter::once(&h.tail_len)) {
        if read(n, e).is_err() {
            return None;
        }
    }
    // Is there more decompressed output?
    let mut sink = [0u8; 8];
    let (mut avail_out, mut out_off) = (1usize, 0usize);
    let res = BrotliDecompressStream(&mut avail_in, &mut in_off, comp, &mut avail_out, &mut out_off, &mut sink, &mut total_out, &mut st);
    if avail_out == 0 || matches!(res, BrotliResult::NeedsMoreOutput) {
        e.push("Excess data in compressed stream".into());
        return None;
    }
    if matches!(res, BrotliResult::NeedsMoreInput) {
        e.push("Incomplete brotli-stream".into());
        return None;
    }
    if !brotli_decompressor::BrotliDecoderIsFinished(&st) || !matches!(res, BrotliResult::ResultSuccess) {
        e.push("Corrupted brotli-stream".into());
        return None;
    }
    if avail_in != 0 {
        e.push("Unused data after brotli stream".into());
        return None;
    }
    Some(all)
}

fn annot_error(r: &mut Reader, m: &str) {
    r.annot(format!("!error {}", quote(m.as_bytes())));
}

/// Dumps the payload of a `jbrd` box: `len` bytes at the reader's position.
pub fn dump(r: &mut Reader, len: u64, label: String, cs_before: u64) -> Info {
    let end = r.pos() + 8 * len;
    let old = r.set_limit(end);
    let data = r.data();
    let mut info = Info { label, header: None, cs_before, exif: None, xml: None };
    let mut errs = Vec::new();
    let first = r.toks.len();
    r.begin("JPEGData");
    match header(r, &mut errs) {
        Ok(h) => {
            r.end();
            let comp = &data[(r.pos() / 8) as usize..(end / 8) as usize];
            let view = tail(comp, &h, &mut errs);
            r.raw_to_limit();
            for m in errs.drain(..) {
                annot_error(r, &m);
            }
            if let Some(v) = view
                && v.len() <= VIEW_LIMIT
            {
                r.annot(format!("brotli decompressed={}", v.len()));
                r.push(Tok::View { name: "brotli".into(), bytes: v });
            }
            info.header = Some(h);
        }
        Err(err) => {
            // The block stays open: it ends where the header was cut.
            let msg = match &err {
                Error::Eof { .. } => format!("Not enough bytes for header ({})", err.describe()),
                _ => err.describe(),
            };
            annot_error(r, &msg);
            r.raw_to_limit();
            // Close the blocks the error left open.
            let depth: i32 = r.toks[first..]
                .iter()
                .map(|t| match t {
                    Tok::Begin { .. } => 1,
                    Tok::End => -1,
                    _ => 0,
                })
                .sum();
            for _ in 0..depth {
                r.end();
            }
        }
    }
    r.set_limit(old);
    info
}

/// The first non-numeric `Tok` of the box header: where notes about the
/// whole box go.
fn after_box_header(toks: &[Tok], label: &str) -> Option<usize> {
    let b = toks.iter().position(|t| matches!(t, Tok::Begin { label: Some(l), .. } if l == label))?;
    let mut i = b + 1;
    while matches!(toks.get(i), Some(Tok::Field { name, .. }) if matches!(name.as_str(), "size" | "type" | "largesize")) {
        i += 1;
    }
    Some(i)
}

/// Length of the ICC profile the codestream decodes to (from the first
/// varint of its encoded stream), 0 if it has none.
fn icc_len(cs_toks: &[Tok]) -> u64 {
    for t in cs_toks {
        if let Tok::View { name, bytes } = t
            && name == "icc_stream"
        {
            let (mut v, mut shift) = (0u64, 0);
            for &b in bytes.iter().take(10) {
                v |= ((b & 0x7f) as u64) << shift;
                if b & 0x80 == 0 {
                    break;
                }
                shift += 7;
            }
            return v;
        }
    }
    0
}

/// Checks that need the rest of the file; annotates the box in `toks`.
pub fn finish(toks: &mut Vec<Tok>, info: &Info, frame: Option<&FrameFacts>, cs_toks: &[Tok]) {
    let Some(h) = &info.header else { return };
    let mut errs: Vec<String> = Vec::new();
    // JxlToJpegDecoder / decode.cc.
    let exif: Vec<usize> = h.apps.iter().filter(|a| a.0 == 2).map(|a| a.1).collect();
    let xmp: Vec<usize> = h.apps.iter().filter(|a| a.0 == 3).map(|a| a.1).collect();
    if exif.len() > 1 {
        errs.push("multiple exif markers for JPEG reconstruction not supported".into());
    }
    if xmp.len() > 1 {
        errs.push("multiple XMP markers for JPEG reconstruction not supported".into());
    }
    let mut metadata = |what: &str, markers: &[usize], have: Option<u64>, tag: usize, skip: usize| {
        let Some(&size) = markers.first() else { return };
        if size < tag {
            return;
        }
        match have {
            None => errs.push(format!("missing metadata boxes for jpeg reconstruction: the {what} box")),
            Some(u64::MAX) => {}
            Some(n) if n as usize + tag != size + skip => errs.push(format!(
                "the {what} box has {n} bytes, but the marker (size {size}) needs {}",
                size + skip - tag
            )),
            _ => {}
        }
    };
    metadata("Exif", &exif, info.exif, APP_TAG_EXIF, 4);
    metadata("xml ", &xmp, info.xml, APP_TAG_XMP, 0);
    let attached = cs_toks
        .iter()
        .find_map(|t| match t {
            Tok::Begin { label: Some(l), pos, .. } if l == "f0s0" => Some(*pos),
            _ => None,
        })
        .is_none_or(|first_section| info.cs_before * 8 < first_section);
    if attached {
        // SetJPEGDataFromICC
        let icc = icc_len(cs_toks);
        let mut pos = 0u64;
        let mut short = false;
        for &(_, size) in h.apps.iter().filter(|a| a.0 == 1 && a.1 >= APP_TAG_ICC) {
            let n = (size - APP_TAG_ICC) as u64;
            if pos + n > icc {
                errs.push(format!(
                    "ICC length is less than APP markers: requested {n} more bytes, {} available",
                    icc - pos
                ));
                short = true;
                break;
            }
            pos += n;
        }
        if !short && pos != icc && pos != 0 {
            errs.push("ICC length is more than APP markers".into());
        }
        if let Some(f) = frame {
            if f.modular {
                errs.push("Cannot output JPEG from Modular".into());
            } else if f.xyb {
                errs.push("Cannot decode to JPEG an XYB image".into());
            } else if f.xsize > 65535 || f.ysize > 65535 {
                errs.push("Frame dimensions too large for JPEG reconstruction".into());
            } else {
                if !f.cfl_ok {
                    errs.push("The CfL map is not JPEG-compatible".into());
                }
                if !f.quant_ok {
                    errs.push("Quantization table is not a JPEG quantization table.".into());
                } else if !f.quant_range_ok {
                    errs.push("Invalid JPEG quantization table".into());
                }
                if f.non_dct {
                    errs.push("Can only decode to JPEG if only DCT-8 is used.".into());
                }
                if f.coeff_overflow {
                    errs.push("JPEG DCT coefficients out of range".into());
                }
                writer_with_frame(h, f, &mut errs);
            }
        }
    }
    if errs.is_empty() {
        return;
    }
    let Some(at) = after_box_header(toks, &info.label) else { return };
    for (k, m) in errs.iter().enumerate() {
        toks.insert(at + k, Tok::Annot(format!("!error {}", quote(m.as_bytes()))));
    }
}

/// Sampling factors of the JPEG components (`JpegOrder`).
fn component_sampling(f: &FrameFacts, n: usize) -> Vec<(u64, u64)> {
    if n == 1 {
        return vec![f.samp[1]];
    }
    let order = if f.ycbcr { [1, 0, 2] } else { [0, 1, 2] };
    let mut v = vec![(1, 1); 3];
    for (c, &comp) in order.iter().enumerate() {
        v[comp] = f.samp[c];
    }
    v
}

/// The writer's checks that need the image size: extra zero runs write
/// the symbol 0xf0, and the padding bits are used up at most 7 per scan end
/// and restart marker (`JumpToByteBoundary`).
fn writer_with_frame(h: &Header, f: &FrameFacts, errs: &mut Vec<String>) {
    let samp = component_sampling(f, h.num_components);
    let (maxh, maxv) = samp.iter().fold((1, 1), |(a, b), &(x, y)| (a.max(x), b.max(y)));
    let mut events = 0u64;
    for sim in &h.sims {
        let first = sim.comps[0].0;
        let interleaved = sim.comps.len() > 1;
        let (hg, vg) = if interleaved { (1, 1) } else { samp[first] };
        let per_row = (f.xsize * hg).div_ceil(8 * maxh);
        let rows = (f.ysize * vg).div_ceil(8 * maxv);
        let mcus = per_row * rows;
        events += 1;
        if let Some(n) = h.restart_interval.filter(|&n| n > 0 && sim.restarts) {
            events += mcus.saturating_sub(1) / n as u64;
        }
        if !sim.zero_runs_used {
            continue;
        }
        let per_mcu: u64 = if interleaved { sim.comps.iter().map(|&(i, ..)| samp[i].0 * samp[i].1).sum() } else { 1 };
        for &b in &sim.extra_zero_blocks {
            let b = b as u64;
            if b >= mcus * per_mcu {
                continue;
            }
            // The component this block belongs to.
            let mut k = b % per_mcu;
            let mut owner = 0;
            if interleaved {
                for (j, &(i, ..)) in sim.comps.iter().enumerate() {
                    let n = samp[i].0 * samp[i].1;
                    if k < n {
                        owner = j;
                        break;
                    }
                    k -= n;
                }
            }
            if !sim.ac_f0[owner] {
                errs.push(format!(
                    "JPEG writer: extra zero runs at block {b} need the symbol 0xf0, which the AC Huffman table lacks"
                ));
                break;
            }
        }
    }
    if let Some(n) = h.padding_bits
        && n as u64 > 7 * events
    {
        errs.push(format!(
            "Invalid number of padding bits: {n}, but the {events} byte boundaries of the scans use at most {}",
            7 * events
        ));
    }
}
