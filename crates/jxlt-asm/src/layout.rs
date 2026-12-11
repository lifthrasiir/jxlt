//! Layout (fixed-point iteration over sizes and label positions) and emission.

use crate::ast::*;
use crate::bits::BitWriter;
use crate::error::{Error, Loc};

const MAX_ITERS: usize = 100;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
struct Env {
    /// (start, end) of every label, in bits.
    labels: Vec<(u64, u64)>,
    len: u64,
}

pub struct Options {
    pub check_pos: bool,
}

impl Default for Options {
    fn default() -> Self {
        Options { check_pos: true }
    }
}

fn eval(e: &Expr, env: &Env) -> Result<i64, String> {
    let ovf = || "arithmetic overflow".to_string();
    Ok(match e {
        Expr::Lit(v) => i64::try_from(*v).map_err(|_| "literal does not fit a signed 64-bit expression".to_string())?,
        Expr::Neg(a) => eval(a, env)?.checked_neg().ok_or_else(ovf)?,
        Expr::Bin(op, a, b) => {
            let (a, b) = (eval(a, env)?, eval(b, env)?);
            match op {
                '+' => a.checked_add(b).ok_or_else(ovf)?,
                '-' => a.checked_sub(b).ok_or_else(ovf)?,
                '*' => a.checked_mul(b).ok_or_else(ovf)?,
                '/' => {
                    if b == 0 {
                        return Err("division by zero".into());
                    }
                    if a % b != 0 {
                        return Err(format!("inexact division {a} / {b}"));
                    }
                    a / b
                }
                _ => unreachable!(),
            }
        }
        Expr::Label(f, id) => {
            let (s, e) = env.labels[*id];
            let v = match f {
                Func::Start => s,
                Func::End => e,
                Func::Bits => e - s,
                Func::Bytes => {
                    if (e - s) % 8 != 0 {
                        return Err(format!(
                            "span of {} bits is not a whole number of bytes (is an `align` missing, e.g. after a field whose size depends on this label?)",
                            e - s
                        ));
                    }
                    (e - s) / 8
                }
            };
            i64::try_from(v).map_err(|_| ovf())?
        }
        Expr::Zz(a) => {
            let v = eval(a, env)?;
            if v >= 0 { v.checked_mul(2).ok_or_else(ovf)? } else { v.checked_mul(-2).and_then(|x| x.checked_sub(1)).ok_or_else(ovf)? }
        }
    })
}

fn value(v: &Value, env: &Env) -> Result<i128, String> {
    match v {
        Value::Lit(x) => Ok(*x),
        Value::Expr(e) => Ok(eval(e, env)? as i128),
    }
}

fn u32_sel(dists: &[Dist; 4], sel: Option<u8>, v: i128) -> Result<usize, String> {
    match sel {
        Some(s) => {
            let d = dists[s as usize];
            if !d.fits(v) {
                return Err(format!("value {v} does not fit U32 selector {s} ({})", dist_text(&d)));
            }
            Ok(s as usize)
        }
        None => dists.iter().position(|d| d.fits(v)).ok_or_else(|| format!("value {v} fits no U32 distribution")),
    }
}

fn dist_text(d: &Dist) -> String {
    if d.bits == 0 { format!("{}", d.offset) } else { format!("u{}+{}", d.bits, d.offset) }
}

/// Number of continuation chunks needed for `v` with selector 3.
fn u64_min_chunks(v: u64) -> u8 {
    let mut rem = v >> 12;
    let mut k = 0;
    while rem != 0 {
        rem >>= if k == 6 { 4 } else { 8 };
        k += 1;
    }
    k
}

fn u64_layout(v: i128, sel: Option<u8>, extra: Option<u8>) -> Result<(u8, u8), String> {
    if !(0..=u64::MAX as i128).contains(&v) {
        return Err(format!("value {v} out of U64 range"));
    }
    let v = v as u64;
    let canon_sel = match v {
        0 => 0,
        1..=16 => 1,
        17..=272 => 2,
        _ => 3,
    };
    let sel = sel.unwrap_or(canon_sel);
    let ok = match sel {
        0 => v == 0,
        1 => (1..=16).contains(&v),
        2 => (17..=272).contains(&v),
        _ => true,
    };
    if !ok {
        return Err(format!("value {v} does not fit U64 selector {sel}"));
    }
    let k = if sel == 3 {
        let min = u64_min_chunks(v);
        let k = extra.unwrap_or(min);
        if k < min {
            return Err(format!("value {v} needs at least {min} U64 continuation chunks"));
        }
        k
    } else {
        0
    };
    Ok((sel, k))
}

fn u64_size(sel: u8, k: u8) -> u64 {
    match sel {
        0 => 2,
        1 => 6,
        2 => 10,
        _ => 14 + (0..k).map(|i| if i == 6 { 5 } else { 9 }).sum::<u64>() + if k < 7 { 1 } else { 0 },
    }
}

fn check_range(v: i128, n: u32) -> Result<u64, String> {
    if v < 0 || (n < 64 && v >= 1i128 << n) || v > u64::MAX as i128 {
        return Err(format!("value {v} does not fit in {n} bits"));
    }
    Ok(v as u64)
}

/// Size of an emitter given a tentative environment. Errors are deferred
/// to emission: here we fall back to a minimal guess.
fn emit_size(e: &Emit, pos: u64, env: &Env) -> u64 {
    match e {
        Emit::U { n, .. } => *n as u64,
        Emit::Bits(b) => b.len() as u64,
        Emit::Bytes(b) => 8 * b.len() as u64,
        Emit::Be { nbytes, .. } => 8 * *nbytes as u64,
        Emit::Align => (8 - pos % 8) % 8,
        Emit::F16(_) => 16,
        Emit::U32 { dists, sel, v } => {
            let s = value(v, env).ok().and_then(|v| u32_sel(dists, *sel, v).ok()).unwrap_or(sel.unwrap_or(0) as usize);
            2 + dists[s].bits as u64
        }
        Emit::U64 { sel, extra, v } => {
            let (s, k) = value(v, env).ok().and_then(|v| u64_layout(v, *sel, *extra).ok()).unwrap_or((0, 0));
            u64_size(s, k)
        }
    }
}

fn emit(e: &Emit, w: &mut BitWriter, env: &Env) -> Result<(), String> {
    match e {
        Emit::U { n, v } => w.write(*n, check_range(value(v, env)?, *n)?),
        Emit::Bits(b) => b.iter().for_each(|&b| w.push_bit(b)),
        Emit::Bytes(b) => w.write_bytes(b),
        Emit::Be { nbytes, v } => {
            let x = check_range(value(v, env)?, 8 * nbytes)?;
            for i in (0..*nbytes).rev() {
                w.write(8, (x >> (8 * i)) & 0xff);
            }
        }
        Emit::Align => {
            while !w.len_bits().is_multiple_of(8) {
                w.push_bit(false);
            }
        }
        Emit::F16(h) => w.write(16, *h as u64),
        Emit::U32 { dists, sel, v } => {
            let v = value(v, env)?;
            let s = u32_sel(dists, *sel, v)?;
            let d = dists[s];
            w.write(2, s as u64);
            if d.bits > 0 {
                w.write(d.bits, (v as u64) - d.offset);
            }
        }
        Emit::U64 { sel, extra, v } => {
            let v = value(v, env)?;
            let (s, k) = u64_layout(v, *sel, *extra)?;
            let v = v as u64;
            w.write(2, s as u64);
            match s {
                0 => {}
                1 => w.write(4, v - 1),
                2 => w.write(8, v - 17),
                _ => {
                    w.write(12, v & 0xfff);
                    let mut shift = 12;
                    for i in 0..k {
                        w.push_bit(true);
                        if i == 6 {
                            w.write(4, v >> 60);
                        } else {
                            w.write(8, (v >> shift) & 0xff);
                        }
                        shift += 8;
                    }
                    if k < 7 {
                        w.push_bit(false);
                    }
                }
            }
        }
    }
    Ok(())
}

fn bound_byte(b: &Bound, env: &Env) -> u64 {
    match b {
        Bound::Byte(x) => *x,
        Bound::Label(id) => env.labels[*id].0 / 8,
        Bound::End => env.len / 8,
    }
}

/// Orders streams so that every spliced stream comes before its user.
fn topo_order(p: &Program) -> Result<Vec<StreamId>, Error> {
    let n = p.streams.len();
    let mut state = vec![0u8; n]; // 0 = new, 1 = visiting, 2 = done
    let mut order = Vec::new();
    fn visit(p: &Program, s: StreamId, state: &mut [u8], order: &mut Vec<StreamId>) -> Result<(), Error> {
        match state[s] {
            2 => return Ok(()),
            1 => return Err(Error::bare(format!("splice cycle involving stream `{}`", p.streams[s].name))),
            _ => {}
        }
        state[s] = 1;
        for ir in &p.streams[s].items {
            if let Ir::Splice { stream, .. } = ir {
                visit(p, *stream, state, order)?;
            }
        }
        state[s] = 2;
        order.push(s);
        Ok(())
    }
    for s in 0..n {
        visit(p, s, &mut state, &mut order)?;
    }
    Ok(order)
}

fn layout_stream(s: &Stream, envs: &[Env]) -> Env {
    let mut env = Env { labels: vec![(0, 0); s.labels.len()], len: 0 };
    let mut pos = 0u64;
    let prev = &envs[0];
    for ir in &s.items {
        match ir {
            Ir::Emit(e, _) => pos += emit_size(e, pos, prev),
            Ir::Start(id) => env.labels[*id].0 = pos,
            Ir::End(id) => env.labels[*id].1 = pos,
            Ir::Pos(..) => {}
            Ir::Splice { stream, from, to, .. } => {
                let t = &envs[1 + *stream];
                let (a, b) = (bound_byte(from, t), bound_byte(to, t));
                pos += 8 * b.saturating_sub(a);
            }
            Ir::Code(_) | Ir::Symbols(_) => unreachable!("L2 items must be lowered before layout"),
        }
    }
    env.len = pos;
    env
}

/// Assembles every stream; returns their bytes indexed by stream id.
/// A position assertion with its actual position, for `jxlt fmt`.
#[derive(Debug, Clone)]
pub struct PosReport {
    pub loc: Loc,
    pub asserted: u64,
    pub actual: u64,
}

pub fn assemble(p: &Program, opts: &Options, report: &mut Vec<PosReport>) -> Result<Vec<Vec<u8>>, Error> {
    let order = topo_order(p)?;
    let mut envs: Vec<Env> =
        p.streams.iter().map(|s| Env { labels: vec![(0, 0); s.labels.len()], len: 0 }).collect();
    let mut converged = false;
    for _ in 0..MAX_ITERS {
        let mut next = envs.clone();
        for &sid in &order {
            // envs view: [prev env of this stream, current envs of all streams...]
            let mut view = Vec::with_capacity(envs.len() + 1);
            view.push(envs[sid].clone());
            view.extend(next.iter().cloned());
            next[sid] = layout_stream(&p.streams[sid], &view);
        }
        if next == envs {
            converged = true;
            break;
        }
        envs = next;
    }
    if !converged {
        return Err(Error::bare(format!(
            "layout did not converge after {MAX_ITERS} iterations; give explicit U32/U64 selectors"
        )));
    }

    let mut outs: Vec<Option<BitWriter>> = vec![None; p.streams.len()];
    for &sid in &order {
        let s = &p.streams[sid];
        let env = &envs[sid];
        let mut w = BitWriter::new();
        let err = |loc: &Loc, m: String| Error::new(loc.clone(), m);
        for ir in &s.items {
            match ir {
                Ir::Emit(e, loc) => emit(e, &mut w, env).map_err(|m| err(loc, m))?,
                Ir::Start(_) | Ir::End(_) => {}
                Ir::Pos(bits, loc) => {
                    report.push(PosReport { loc: loc.clone(), asserted: *bits, actual: w.len_bits() });
                    if opts.check_pos && w.len_bits() != *bits {
                        return Err(err(
                            loc,
                            format!("position mismatch: asserted {}, actual {}", fmt_pos(*bits), fmt_pos(w.len_bits())),
                        ));
                    }
                }
                Ir::Splice { stream, from, to, loc } => {
                    let t = &envs[*stream];
                    for (b, what) in [(from, "start"), (to, "end")] {
                        if let Bound::Label(id) = b {
                            let at = t.labels[*id].0;
                            if !at.is_multiple_of(8) {
                                return Err(err(
                                    loc,
                                    format!(
                                        "splice {what} label `${}` is not byte aligned ({})",
                                        p.streams[*stream].labels[*id].name,
                                        fmt_pos(at)
                                    ),
                                ));
                            }
                        }
                    }
                    let (a, b) = (bound_byte(from, t), bound_byte(to, t));
                    let src = outs[*stream].as_ref().unwrap().as_bytes();
                    if a > b || b as usize > src.len() {
                        return Err(err(
                            loc,
                            format!(
                                "splice range [{a}, {b}) is invalid for stream `{}` of {} bytes",
                                p.streams[*stream].name,
                                src.len()
                            ),
                        ));
                    }
                    let chunk = src[a as usize..b as usize].to_vec();
                    w.write_bytes(&chunk);
                }
                Ir::Code(_) | Ir::Symbols(_) => unreachable!(),
            }
        }
        debug_assert_eq!(w.len_bits(), env.len);
        if !w.len_bits().is_multiple_of(8) {
            return Err(Error::bare(format!(
                "stream `{}` ends at {}, which is not a byte boundary",
                s.name,
                fmt_pos(w.len_bits())
            )));
        }
        outs[sid] = Some(w);
    }
    Ok(outs.into_iter().map(|w| w.unwrap().into_bytes()).collect())
}

pub fn fmt_pos(bits: u64) -> String {
    if bits.is_multiple_of(8) { format!("@{}", bits / 8) } else { format!("@{}.{}", bits / 8, bits % 8) }
}
