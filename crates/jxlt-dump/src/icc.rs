//! The ICC profile codec's second stage (libjxl `icc_codec.cc`): the bytes
//! of the entropy-coded ICC stream are commands and data that rebuild the
//! profile. Only the decoding and its checks are ported, so that a stream
//! libjxl rejects is flagged; the profile itself is not interpreted.

const HEADER_SIZE: usize = 128;
const PREAMBLE_SIZE: usize = 20;

type Tag = [u8; 4];

const TAG_STRINGS: [&Tag; 17] = [
    b"cprt", b"wtpt", b"bkpt", b"rXYZ", b"gXYZ", b"bXYZ", b"kXYZ", b"rTRC", b"gTRC", b"bTRC", b"kTRC", b"chad",
    b"desc", b"chrm", b"dmnd", b"dmdd", b"lumi",
];
const TYPE_STRINGS: [&Tag; 8] = [b"XYZ ", b"desc", b"text", b"mluc", b"para", b"curv", b"sf32", b"gbd "];

const TAG_UNKNOWN: u8 = 1;
const TAG_TRC: u8 = 2;
const TAG_XYZ: u8 = 3;
const TAG_STRING_FIRST: u8 = 4;
const CMD_INSERT: u8 = 1;
const CMD_SHUFFLE2: u8 = 2;
const CMD_SHUFFLE4: u8 = 3;
const CMD_PREDICT: u8 = 4;
const CMD_XYZ: u8 = 10;
const CMD_TYPE_FIRST: u8 = 16;
const FLAG_OFFSET: u8 = 64;
const FLAG_SIZE: u8 = 128;

type Res<T> = Result<T, String>;

fn varint(data: &[u8], end: usize, pos: &mut usize) -> Res<u64> {
    let mut ret = 0u64;
    for i in 0..9 {
        if *pos >= end {
            return Err("DecodeVarInt: truncated input".into());
        }
        let b = data[*pos];
        *pos += 1;
        ret |= ((b & 0x7f) as u64) << (7 * i);
        if b & 0x80 == 0 {
            return Ok(ret);
        }
    }
    if *pos >= end {
        return Err("DecodeVarInt: truncated input (10th byte)".into());
    }
    let b = data[*pos];
    *pos += 1;
    if b & 0x80 != 0 {
        return Err("DecodeVarInt: varint exceeds 10 bytes".into());
    }
    if b & 0x7e != 0 {
        return Err("DecodeVarInt: value exceeds 2^64 - 1".into());
    }
    Ok(ret | ((b & 1) as u64) << 63)
}

fn is32(v: u64) -> Res<()> {
    if v >> 32 != 0 { Err(format!("32-bit value expected, got {v}")) } else { Ok(()) }
}

fn in_bounds(a: u64, b: u64, size: u64) -> Res<()> {
    match a.checked_add(b) {
        Some(p) if p <= size => Ok(()),
        _ => Err("Out of bounds".into()),
    }
}

/// `CheckPreamble`, run once the first 20 bytes are decoded (only when the
/// stream is longer than that). libjxl checks the commands size against
/// its buffer at that moment, `min(1024, enc_size)` bytes long.
pub fn check_preamble(first: &[u8], enc_size: u64) -> Res<()> {
    let size = enc_size.min(0x400) as usize;
    let mut buf = first.to_vec();
    buf.resize(size.max(first.len()), 0);
    let mut pos = 0;
    let osize = varint(&buf, size, &mut pos)?;
    is32(osize)?;
    let csize = varint(&buf, size, &mut pos)?;
    is32(csize)?;
    in_bounds(pos as u64, csize, size as u64)?;
    if osize + 65536 < enc_size {
        return Err("Malformed ICC (encoded size far above the profile size)".into());
    }
    if osize > 1 << 28 {
        return Err("Decoded ICC is too large".into());
    }
    Ok(())
}

pub fn needs_preamble_check(enc_size: u64) -> bool {
    enc_size > PREAMBLE_SIZE as u64
}

fn shuffle(data: &mut [u8], width: usize) {
    let size = data.len();
    let height = size.div_ceil(width);
    let mut out = vec![0u8; size];
    let (mut s, mut j) = (0, 0);
    for o in out.iter_mut() {
        *o = data[j];
        j += height;
        if j >= size {
            s += 1;
            j = s;
        }
    }
    data.copy_from_slice(&out);
}

fn initial_header(osize: u32) -> [u8; HEADER_SIZE] {
    let mut h = [0u8; HEADER_SIZE];
    h[8] = 4;
    h[12..16].copy_from_slice(b"mntr");
    h[16..20].copy_from_slice(b"RGB ");
    h[20..24].copy_from_slice(b"XYZ ");
    h[36..40].copy_from_slice(b"acsp");
    h[70] = 246;
    h[71] = 214;
    h[73] = 1;
    h[78] = 211;
    h[79] = 45;
    h[..4].copy_from_slice(&osize.to_be_bytes());
    h
}

fn predict_header(icc: &[u8], header: &mut [u8; HEADER_SIZE], pos: usize) {
    let size = icc.len();
    if pos == 8 && size >= 8 {
        header[80..84].copy_from_slice(&icc[4..8]);
    }
    if pos == 41 && size >= 41 {
        if icc[40] == b'A' {
            header[41..44].copy_from_slice(b"PPL");
        }
        if icc[40] == b'M' {
            header[41..44].copy_from_slice(b"SFT");
        }
    }
    if pos == 42 && size >= 42 {
        if icc[40] == b'S' && icc[41] == b'G' {
            header[42..44].copy_from_slice(b"I ");
        }
        if icc[40] == b'S' && icc[41] == b'U' {
            header[42..44].copy_from_slice(b"NW");
        }
    }
}

fn predict_value(p1: u32, p2: u32, p3: u32, order: u32) -> u32 {
    match order {
        0 => p1,
        1 => p1.wrapping_mul(2).wrapping_sub(p2),
        _ => p1.wrapping_mul(3).wrapping_sub(p2.wrapping_mul(3)).wrapping_add(p3),
    }
}

/// `LinearPredictICCValue`; `data` holds the output so far (`start + i` bytes).
fn linear_predict(data: &[u8], start: usize, i: usize, stride: usize, width: usize, order: u32) -> u8 {
    let pos = start + i;
    match width {
        1 => predict_value(data[pos - stride] as u32, data[pos - 2 * stride] as u32, data[pos - 3 * stride] as u32, order)
            as u8,
        2 => {
            let p = start + (i & !1);
            let at = |k: usize| ((data[p - stride * k] as u32) << 8 | data[p - stride * k + 1] as u32) as u16;
            let pred = predict_value(at(1) as u32, at(2) as u32, at(3) as u32, order) as u16;
            if i & 1 != 0 { pred as u8 } else { (pred >> 8) as u8 }
        }
        _ => {
            let p = start + (i & !3);
            // DecodeUint32 with `size = pos`: 0 if the word is not complete.
            let at = |q: usize| if q + 4 > pos { 0 } else { u32::from_be_bytes(data[q..q + 4].try_into().unwrap()) };
            let pred = predict_value(at(p - stride), at(p - 2 * stride), at(p - 3 * stride), order);
            (pred >> ((3 - (i & 3)) * 8)) as u8
        }
    }
}

/// `UnpredictICC`: rebuilds the profile from the decoded stream.
pub fn unpredict(enc: &[u8]) -> Res<Vec<u8>> {
    let size = enc.len();
    let mut out: Vec<u8> = Vec::new();
    let mut pos = 0;
    let osize = varint(enc, size, &mut pos)?;
    is32(osize)?;
    let csize = varint(enc, size, &mut pos)?;
    is32(csize)?;
    in_bounds(pos as u64, csize, size as u64)?;
    let mut cpos = pos;
    let commands_end = cpos + csize as usize;
    pos = commands_end;
    let osize_us = osize as usize;

    let mut header = initial_header(osize as u32);
    for i in 0..=HEADER_SIZE {
        if out.len() == osize_us {
            if cpos != commands_end {
                return Err("Not all commands used".into());
            }
            if pos != size {
                return Err("Not all data used".into());
            }
            return Ok(out);
        }
        if i == HEADER_SIZE {
            break;
        }
        predict_header(&out, &mut header, i);
        if pos >= size {
            return Err("Out of bounds (header)".into());
        }
        out.push(enc[pos].wrapping_add(header[i]));
        pos += 1;
    }
    if cpos >= commands_end {
        return Err("Out of bounds (no tag list)".into());
    }

    let mut numtags = varint(enc, commands_end, &mut cpos)?;
    if numtags != 0 {
        numtags -= 1;
        is32(numtags)?;
        out.extend_from_slice(&(numtags as u32).to_be_bytes());
        let mut prevtagstart = HEADER_SIZE as u64 + numtags * 12;
        let mut prevtagsize = 0u64;
        loop {
            if out.len() > osize_us {
                return Err("Invalid result size".into());
            }
            if cpos > commands_end {
                return Err("Out of bounds".into());
            }
            if cpos == commands_end {
                break;
            }
            let command = enc[cpos];
            cpos += 1;
            let tagcode = command & 63;
            let tag: Tag = if tagcode == 0 {
                break;
            } else if tagcode == TAG_UNKNOWN {
                in_bounds(pos as u64, 4, size as u64)?;
                let t = enc[pos..pos + 4].try_into().unwrap();
                pos += 4;
                t
            } else if tagcode == TAG_TRC {
                *b"rTRC"
            } else if tagcode == TAG_XYZ {
                *b"rXYZ"
            } else {
                match TAG_STRINGS.get((tagcode - TAG_STRING_FIRST) as usize) {
                    Some(t) => **t,
                    None => return Err(format!("Unknown tagcode {tagcode}")),
                }
            };
            out.extend_from_slice(&tag);
            let mut tagsize = prevtagsize;
            if [b"rXYZ", b"gXYZ", b"bXYZ", b"kXYZ", b"wtpt", b"bkpt", b"lumi"].contains(&&tag) {
                tagsize = 20;
            }
            let tagstart = if command & FLAG_OFFSET != 0 {
                varint(enc, commands_end, &mut cpos)?
            } else {
                is32(prevtagstart)?;
                prevtagstart + prevtagsize
            };
            is32(tagstart)?;
            out.extend_from_slice(&(tagstart as u32).to_be_bytes());
            if command & FLAG_SIZE != 0 {
                tagsize = varint(enc, commands_end, &mut cpos)?;
            }
            is32(tagsize)?;
            out.extend_from_slice(&(tagsize as u32).to_be_bytes());
            prevtagstart = tagstart;
            prevtagsize = tagsize;
            if tagcode == TAG_TRC {
                for t in [b"gTRC", b"bTRC"] {
                    out.extend_from_slice(t);
                    out.extend_from_slice(&(tagstart as u32).to_be_bytes());
                    out.extend_from_slice(&(tagsize as u32).to_be_bytes());
                }
            }
            if tagcode == TAG_XYZ {
                is32(tagstart + tagsize * 2)?;
                for (k, t) in [(1, b"gXYZ"), (2, b"bXYZ")] {
                    out.extend_from_slice(t);
                    out.extend_from_slice(&((tagstart + tagsize * k) as u32).to_be_bytes());
                    out.extend_from_slice(&(tagsize as u32).to_be_bytes());
                }
            }
        }
    }

    loop {
        if out.len() > osize_us {
            return Err("Invalid result size".into());
        }
        if cpos > commands_end {
            return Err("Out of bounds".into());
        }
        if cpos == commands_end {
            break;
        }
        let command = enc[cpos];
        cpos += 1;
        match command {
            CMD_INSERT => {
                let num = varint(enc, commands_end, &mut cpos)?;
                in_bounds(pos as u64, num, size as u64)?;
                out.extend_from_slice(&enc[pos..pos + num as usize]);
                pos += num as usize;
            }
            CMD_SHUFFLE2 | CMD_SHUFFLE4 => {
                let num = varint(enc, commands_end, &mut cpos)?;
                in_bounds(pos as u64, num, size as u64)?;
                let mut s = enc[pos..pos + num as usize].to_vec();
                shuffle(&mut s, if command == CMD_SHUFFLE2 { 2 } else { 4 });
                out.extend_from_slice(&s);
                pos += num as usize;
            }
            CMD_PREDICT => {
                in_bounds(cpos as u64, 2, commands_end as u64)?;
                let flags = enc[cpos];
                cpos += 1;
                let width = (flags & 3) as usize + 1;
                if width == 3 {
                    return Err("Invalid width".into());
                }
                let order = ((flags & 12) >> 2) as u32;
                if order == 3 {
                    return Err("Invalid order".into());
                }
                let mut stride = width as u64;
                if flags & 16 != 0 {
                    stride = varint(enc, commands_end, &mut cpos)?;
                    if stride < width as u64 {
                        return Err("Invalid stride".into());
                    }
                }
                if out.is_empty() || (((out.len() - 1) >> 2) as u64) < stride {
                    return Err("Invalid stride (stride * 4 >= size)".into());
                }
                let num = varint(enc, commands_end, &mut cpos)?;
                in_bounds(pos as u64, num, size as u64)?;
                let mut s = enc[pos..pos + num as usize].to_vec();
                if width > 1 {
                    shuffle(&mut s, width);
                }
                let start = out.len();
                for (i, &d) in s.iter().enumerate() {
                    let p = linear_predict(&out, start, i, stride as usize, width, order);
                    out.push(p.wrapping_add(d));
                }
                pos += num as usize;
            }
            CMD_XYZ => {
                out.extend_from_slice(b"XYZ \0\0\0\0");
                in_bounds(pos as u64, 12, size as u64)?;
                out.extend_from_slice(&enc[pos..pos + 12]);
                pos += 12;
            }
            c if (CMD_TYPE_FIRST..CMD_TYPE_FIRST + TYPE_STRINGS.len() as u8).contains(&c) => {
                out.extend_from_slice(TYPE_STRINGS[(c - CMD_TYPE_FIRST) as usize]);
                out.extend_from_slice(&[0; 4]);
            }
            c => return Err(format!("Unknown command {c}")),
        }
    }
    if pos != size {
        return Err("Not all data used".into());
    }
    if out.len() != osize_us {
        return Err(format!("Invalid result size ({} bytes, osize {osize})", out.len()));
    }
    Ok(out)
}
