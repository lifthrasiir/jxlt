//! The failure conditions of libjxl's ICC synthesis (`MaybeCreateProfile`
//! in `cms/jxl_cms_internal.h`), which runs while a ColorEncoding without
//! ICC is read: a header can be well-formed and still be rejected here.
//! Only the checks are ported; no profile is built.

type M3 = [[f32; 3]; 3];
type V3 = [f32; 3];

const BRADFORD: M3 = [[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]];
const BRADFORD_INV: M3 =
    [[0.9869929, -0.1470543, 0.1599627], [0.4323053, 0.5183603, 0.0492912], [-0.0085287, 0.0400428, 0.9684867]];

fn mul_v(m: &M3, v: &V3) -> V3 {
    let mut o = [0.0; 3];
    for (i, oi) in o.iter_mut().enumerate() {
        *oi = m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2];
    }
    o
}

fn mul_m(a: &M3, b: &M3) -> M3 {
    let mut o = [[0.0; 3]; 3];
    for i in 0..3 {
        for j in 0..3 {
            o[i][j] = (0..3).map(|k| a[i][k] * b[k][j]).sum();
        }
    }
    o
}

/// `Inv3x3Matrix` (intermediates in double precision).
fn inv(m: &M3) -> Result<M3, String> {
    let d = |i: usize, j: usize| m[i][j] as f64;
    let t = [
        [d(1, 1) * d(2, 2) - d(1, 2) * d(2, 1), d(0, 2) * d(2, 1) - d(0, 1) * d(2, 2), d(0, 1) * d(1, 2) - d(0, 2) * d(1, 1)],
        [d(1, 2) * d(2, 0) - d(1, 0) * d(2, 2), d(0, 0) * d(2, 2) - d(0, 2) * d(2, 0), d(0, 2) * d(1, 0) - d(0, 0) * d(1, 2)],
        [d(1, 0) * d(2, 1) - d(1, 1) * d(2, 0), d(0, 1) * d(2, 0) - d(0, 0) * d(2, 1), d(0, 0) * d(1, 1) - d(0, 1) * d(1, 0)],
    ];
    let det = d(0, 0) * t[0][0] + d(0, 1) * t[1][0] + d(0, 2) * t[2][0];
    if det.abs() < 1e-10 {
        return Err("primaries matrix determinant is too close to 0".into());
    }
    let mut o = [[0.0; 3]; 3];
    for i in 0..3 {
        for j in 0..3 {
            o[i][j] = (t[i][j] / det) as f32;
        }
    }
    Ok(o)
}

fn white_ok(wx: f32, wy: f32) -> Result<V3, String> {
    if !((0.0..=1.0).contains(&wx) && wy > 0.0 && wy <= 1.0) {
        return Err(format!("invalid white point ({wx}, {wy}): needs 0 <= x <= 1, 0 < y <= 1"));
    }
    let w = [wx / wy, 1.0, (1.0 - wx - wy) / wy];
    if !w[0].is_finite() || !w[2].is_finite() {
        return Err("invalid white point (overflow)".into());
    }
    Ok(w)
}

fn primaries_to_xyz(p: &[(f32, f32); 3], wx: f32, wy: f32) -> Result<M3, String> {
    let w = white_ok(wx, wy)?;
    let pm: M3 = [
        [p[0].0, p[1].0, p[2].0],
        [p[0].1, p[1].1, p[2].1],
        [1.0 - p[0].0 - p[0].1, 1.0 - p[1].0 - p[1].1, 1.0 - p[2].0 - p[2].1],
    ];
    let xyz = mul_v(&inv(&pm)?, &w);
    let a = [[xyz[0], 0.0, 0.0], [0.0, xyz[1], 0.0], [0.0, 0.0, xyz[2]]];
    Ok(mul_m(&pm, &a))
}

fn adapt_to_d50(wx: f32, wy: f32) -> Result<M3, String> {
    let w = white_ok(wx, wy)?;
    let lms = mul_v(&BRADFORD, &w);
    let lms50 = mul_v(&BRADFORD, &[0.96422, 1.0, 0.82521]);
    if lms.contains(&0.0) {
        return Err("invalid white point (degenerate adaptation)".into());
    }
    let a = [[lms50[0] / lms[0], 0.0, 0.0], [0.0, lms50[1] / lms[1], 0.0], [0.0, 0.0, lms50[2] / lms[2]]];
    if !(a[0][0].is_finite() && a[1][1].is_finite() && a[2][2].is_finite()) {
        return Err("invalid white point (adaptation overflow)".into());
    }
    Ok(mul_m(&BRADFORD_INV, &mul_m(&a, &BRADFORD)))
}

/// `WriteICCS15Fixed16`'s range.
fn s15(vals: impl IntoIterator<Item = f32>, what: &str) -> Result<(), String> {
    for v in vals {
        if !(-32767.995..=32767.995).contains(&v) {
            return Err(format!("{what}: ICC value {v} is out of range / NaN"));
        }
    }
    Ok(())
}

/// Color space 0 RGB, 1 Gray, 2 XYB; rendering intent 0 is perceptual.
/// `white`/`primaries` are the xy coordinates in use.
pub fn check(cs: u32, white: (f64, f64), primaries: [(f64, f64); 3], intent: u32) -> Result<(), String> {
    if cs == 2 && intent != 0 {
        return Err("only the perceptual rendering intent is implemented for XYB".into());
    }
    let (wx, wy) = (white.0 as f32, white.1 as f32);
    if cs == 1 {
        // CIEXYZFromWhiteCIExy, then the wtpt tag.
        if white.1.abs() < 1e-12 {
            return Err("white point y is too small".into());
        }
        let f = (1.0 / white.1) as f32;
        return s15([wx * f, 1.0, (1.0 - wx - wy) * f], "white point tag");
    }
    if wy == 0.0 {
        return Err("invalid white point (y = 0)".into());
    }
    let chad = adapt_to_d50(wx, wy)?;
    s15(chad.iter().flatten().copied(), "chromatic adaptation")?;
    if cs == 0 {
        let p = primaries.map(|(x, y)| (x as f32, y as f32));
        let m = mul_m(&chad, &primaries_to_xyz(&p, wx, wy)?);
        s15(m.iter().flatten().copied(), "primaries")?;
    }
    Ok(())
}
