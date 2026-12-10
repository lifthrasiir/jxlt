//! IEEE 754 binary16 literals.
//!
//! `0x....` is a raw bit pattern. A decimal literal is read as a correctly
//! rounded double and accepted only if that double is exactly a binary16 value.

pub fn parse(w: &str) -> Result<u16, String> {
    let s = w.replace('_', "");
    if let Some(h) = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
        return u16::from_str_radix(h, 16).map_err(|_| format!("bad F16 bit pattern `{w}`"));
    }
    if !s.bytes().all(|c| c.is_ascii_digit() || b".eE+-".contains(&c)) {
        return Err(format!("bad F16 literal `{w}`"));
    }
    let x: f64 = s.parse().map_err(|_| format!("bad F16 literal `{w}`"))?;
    from_f64_exact(x).ok_or_else(|| format!("`{w}` is not exactly representable as F16; use a 0x bit pattern"))
}

pub fn from_f64_exact(x: f64) -> Option<u16> {
    if !x.is_finite() {
        return None;
    }
    let sign: u16 = if x.is_sign_negative() { 0x8000 } else { 0 };
    let a = x.abs();
    if a == 0.0 {
        return Some(sign);
    }
    if a < 2f64.powi(-14) {
        let m = a * 2f64.powi(24);
        if m.fract() != 0.0 || m >= 1024.0 {
            return None;
        }
        return Some(sign | m as u16);
    }
    let bits = a.to_bits();
    let e = ((bits >> 52) & 0x7ff) as i32 - 1023;
    let mant = bits & ((1u64 << 52) - 1);
    if !(-14..=15).contains(&e) || mant & ((1u64 << 42) - 1) != 0 {
        return None;
    }
    Some(sign | (((e + 15) as u16) << 10) | (mant >> 42) as u16)
}

pub fn to_f64(h: u16) -> f64 {
    let sign = if h & 0x8000 != 0 { -1.0 } else { 1.0 };
    let e = ((h >> 10) & 0x1f) as i32;
    let m = (h & 0x3ff) as f64;
    match e {
        0 => sign * m * 2f64.powi(-24),
        31 => {
            if m == 0.0 {
                sign * f64::INFINITY
            } else {
                f64::NAN
            }
        }
        _ => sign * (1.0 + m / 1024.0) * 2f64.powi(e - 15),
    }
}

/// Text for an F16 bit pattern: a decimal literal when it round-trips,
/// otherwise the raw bit pattern.
pub fn format(h: u16) -> String {
    let x = to_f64(h);
    if x.is_finite() {
        let s = format!("{x:?}");
        if parse(&s) == Ok(h) {
            return s;
        }
    }
    format!("0x{h:04x}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_all() {
        for h in 0..=u16::MAX {
            let s = format(h);
            assert_eq!(parse(&s), Ok(h), "{h:#06x} -> {s}");
        }
    }

    #[test]
    fn rejects_inexact() {
        assert!(parse("0.1").is_err());
        assert!(parse("65520").is_err());
        assert_eq!(parse("1.5"), Ok(0x3e00));
        assert_eq!(parse("-0.0"), Ok(0x8000));
        assert_eq!(parse("65504"), Ok(0x7bff));
        assert!(parse("inf").is_err());
    }
}
