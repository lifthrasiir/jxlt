//! Validation of parametric quantization tables (`ComputeQuantTable` and
//! `EnsureComputed` in libjxl's `quant_weights.cc`).
//!
//! The dumper does not dequantize, but a decoder rejects a frame whose used
//! tables have degenerate weights, so the weights are computed to find out.
//! `FastPowf` is replaced by `powf`: the verdict can differ only for weights
//! within a hair of the limits.

const ALMOST_ZERO: f32 = 1e-8;

/// Quantization table used by each AC strategy (`kAcStrategyToQuantTableMap`).
pub const ACS_TO_TABLE: [usize; 27] = [0, 1, 2, 3, 4, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 10, 10, 11, 12, 12, 13, 14, 14, 15, 16, 16];

/// Size of each quantization table in blocks (`required_size_x/y`).
pub const TABLE_X: [usize; 17] = [1, 1, 1, 1, 2, 4, 1, 1, 2, 1, 1, 8, 4, 16, 8, 32, 16];
pub const TABLE_Y: [usize; 17] = [1, 1, 1, 1, 2, 4, 2, 4, 4, 1, 1, 8, 8, 16, 16, 32, 32];

/// Distance bands as decoded (`distance_bands[c][0]` already scaled by 64).
#[derive(Debug, Clone, Default)]
pub struct DctParams {
    pub bands: [Vec<f32>; 3],
}

#[derive(Debug, Clone)]
pub enum QuantParams {
    Library,
    Id([[f32; 3]; 3]),
    Dct2([[f32; 6]; 3]),
    Dct4 { mult: [[f32; 2]; 3], dct: DctParams },
    Dct4x8 { mult: [f32; 3], dct: DctParams },
    Afv { weights: [[f32; 9]; 3], dct: DctParams, dct4x4: DctParams },
    Dct(DctParams),
    /// `qtable_den` and the table values (all positive), channel-major.
    Raw { den: f32, table: Vec<i32> },
}

fn mult(v: f32) -> f32 {
    if v > 0.0 { 1.0 + v } else { 1.0 / (1.0 - v) }
}

fn interpolate(pos: f32, max: f32, array: &[f32]) -> f32 {
    let scaled = pos * (array.len() - 1) as f32 / max;
    let idx = scaled as usize;
    let (a, b) = (array[idx], array[(idx + 1).min(array.len() - 1)]);
    a * (b / a).powf(scaled - idx as f32)
}

fn bands_of(dist: &[f32]) -> Result<Vec<f32>, &'static str> {
    let mut b = vec![dist[0]];
    if b[0] < ALMOST_ZERO {
        return Err("Invalid distance bands");
    }
    for i in 1..dist.len() {
        let v = b[i - 1] * mult(dist[i]);
        if v < ALMOST_ZERO {
            return Err("Invalid distance bands");
        }
        b.push(v);
    }
    Ok(b)
}

/// `GetQuantWeights`: 3 planes of `rows * cols`.
fn dct_weights(rows: usize, cols: usize, p: &DctParams) -> Result<Vec<f32>, &'static str> {
    let mut out = Vec::with_capacity(3 * rows * cols);
    for dist in &p.bands {
        let bands = bands_of(dist)?;
        let n = bands.len();
        let scale = (n - 1) as f32 / (std::f32::consts::SQRT_2 + 1e-6);
        let rcpcol = scale / (cols - 1) as f32;
        let rcprow = scale / (rows - 1) as f32;
        for y in 0..rows {
            let dy = y as f32 * rcprow;
            for x in 0..cols {
                let dx = x as f32 * rcpcol;
                let d = (dx * dx + dy * dy).sqrt();
                out.push(if n == 1 { bands[0] } else { interpolate(d, (n - 1) as f32, &bands) });
            }
        }
    }
    Ok(out)
}

/// Computes the weights of table `idx` and checks them like
/// `ComputeQuantTable`. Library tables are known to be valid.
pub fn check(p: &QuantParams, idx: usize) -> Result<(), &'static str> {
    let (rows, cols) = (8 * TABLE_X[idx], 8 * TABLE_Y[idx]);
    let num = rows * cols;
    let mut w = vec![0f32; 3 * num];
    match p {
        QuantParams::Library => return Ok(()),
        QuantParams::Id(id) => {
            for c in 0..3 {
                let s = &mut w[64 * c..64 * c + 64];
                s.fill(id[c][0]);
                s[1] = id[c][1];
                s[8] = id[c][1];
                s[9] = id[c][2];
            }
        }
        QuantParams::Dct2(d) => {
            for c in 0..3 {
                let s = &mut w[64 * c..64 * c + 64];
                s[0] = 1.0;
                s[1] = d[c][0];
                s[8] = d[c][0];
                s[9] = d[c][1];
                for y in 0..2 {
                    for x in 0..2 {
                        s[y * 8 + x + 2] = d[c][2];
                        s[(y + 2) * 8 + x] = d[c][2];
                        s[(y + 2) * 8 + x + 2] = d[c][3];
                    }
                }
                for y in 0..4 {
                    for x in 0..4 {
                        s[y * 8 + x + 4] = d[c][4];
                        s[(y + 4) * 8 + x] = d[c][4];
                        s[(y + 4) * 8 + x + 4] = d[c][5];
                    }
                }
            }
        }
        QuantParams::Dct4 { mult, dct } => {
            let w4 = dct_weights(4, 4, dct)?;
            for c in 0..3 {
                for y in 0..8 {
                    for x in 0..8 {
                        w[c * num + y * 8 + x] = w4[c * 16 + (y / 2) * 4 + x / 2];
                    }
                }
                w[c * num + 1] /= mult[c][0];
                w[c * num + 8] /= mult[c][0];
                w[c * num + 9] /= mult[c][1];
            }
        }
        QuantParams::Dct4x8 { mult, dct } => {
            let w48 = dct_weights(4, 8, dct)?;
            for c in 0..3 {
                for y in 0..8 {
                    for x in 0..8 {
                        w[c * num + y * 8 + x] = w48[c * 32 + (y / 2) * 8 + x];
                    }
                }
                w[c * num + 8] /= mult[c];
            }
        }
        QuantParams::Dct(dct) => w = dct_weights(rows, cols, dct)?,
        QuantParams::Raw { den, table } => {
            for (o, &q) in w.iter_mut().zip(table) {
                *o = 1.0 / (den * q as f32);
            }
        }
        QuantParams::Afv { weights, dct, dct4x4 } => {
            const FREQS: [f32; 16] = [
                0.0,
                0.0,
                0.851_777_9,
                5.377_784_4,
                0.0,
                0.0,
                4.734_748,
                5.449_245_5,
                1.659_827,
                4.0,
                7.275_749,
                10.423_228,
                2.662_932_3,
                7.630_658,
                8.962_389,
                12.971_662,
            ];
            let w48 = dct_weights(4, 8, dct)?;
            let w44 = dct_weights(4, 4, dct4x4)?;
            let lo = 0.851_777_9f32;
            let hi = 12.971_662f32 - lo + 1e-6;
            for c in 0..3 {
                let a = &weights[c];
                let mut bands = [a[5], 0.0, 0.0, 0.0];
                if bands[0] < ALMOST_ZERO {
                    return Err("Invalid AFV bands");
                }
                for i in 1..4 {
                    bands[i] = bands[i - 1] * mult(a[i + 5]);
                    if bands[i] < ALMOST_ZERO {
                        return Err("Invalid AFV bands");
                    }
                }
                let s = &mut w[c * 64..c * 64 + 64];
                s[0] = 1.0;
                s[8] = a[0];
                s[1] = a[1];
                s[16] = a[2];
                s[2] = a[3];
                s[18] = a[4];
                for y in 0..4 {
                    for x in 0..4 {
                        if x < 2 && y < 2 {
                            continue;
                        }
                        s[2 * y * 8 + 2 * x] = interpolate(FREQS[y * 4 + x] - lo, hi, &bands);
                    }
                }
                for y in 0..4 {
                    for x in 0..8 {
                        if x == 0 && y == 0 {
                            continue;
                        }
                        s[(2 * y + 1) * 8 + x] = w48[c * 32 + y * 8 + x];
                    }
                }
                for y in 0..4 {
                    for x in 0..4 {
                        if x == 0 && y == 0 {
                            continue;
                        }
                        s[2 * y * 8 + 2 * x + 1] = w44[c * 16 + y * 4 + x];
                    }
                }
            }
        }
    }
    // NaN fails too.
    if w.iter().any(|&v| !(ALMOST_ZERO..1.0 / ALMOST_ZERO).contains(&v)) {
        return Err("Invalid quantization table");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dct(b: &[f32]) -> DctParams {
        DctParams { bands: [b.to_vec(), b.to_vec(), b.to_vec()] }
    }

    #[test]
    fn accepts_and_rejects() {
        assert!(check(&QuantParams::Dct(dct(&[64.0 * 3.15, -0.4, -0.4])), 0).is_ok());
        assert!(check(&QuantParams::Dct(dct(&[64.0 * 3.15, -0.4, -0.4])), 15).is_ok());
        // Negative identity weight: below the lower limit.
        assert!(check(&QuantParams::Id([[-64.0, 64.0, 64.0]; 3]), 1).is_err());
        // Band seed beyond the upper limit.
        assert!(check(&QuantParams::Dct(dct(&[2e8])), 0).is_err());
        // Negative multiplier.
        let p = QuantParams::Dct4x8 { mult: [1.0, -1.0, 1.0], dct: dct(&[64.0, -0.5]) };
        assert!(check(&p, 9).is_err());
        assert!(check(&QuantParams::Raw { den: 1.0 / 64.0, table: vec![1; 192] }, 0).is_ok());
    }
}
