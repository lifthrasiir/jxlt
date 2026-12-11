//! LSB-first bit writer, matching the JPEG XL bit reader.

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct BitWriter {
    bytes: Vec<u8>,
    nbits: u64,
}

impl BitWriter {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn len_bits(&self) -> u64 {
        self.nbits
    }

    pub fn push_bit(&mut self, b: bool) {
        let i = (self.nbits % 8) as u8;
        if i == 0 {
            self.bytes.push(0);
        }
        if b {
            *self.bytes.last_mut().unwrap() |= 1 << i;
        }
        self.nbits += 1;
    }

    /// Writes the low `n` bits of `v`, least significant first.
    pub fn write(&mut self, n: u32, v: u64) {
        debug_assert!(n <= 64);
        debug_assert!(n == 64 || v >> n == 0);
        if self.nbits.is_multiple_of(8) && n.is_multiple_of(8) {
            for i in 0..n / 8 {
                self.bytes.push((v >> (8 * i)) as u8);
            }
            self.nbits += n as u64;
            return;
        }
        for i in 0..n {
            self.push_bit((v >> i) & 1 != 0);
        }
    }

    pub fn write_bytes(&mut self, b: &[u8]) {
        if self.nbits.is_multiple_of(8) {
            self.bytes.extend_from_slice(b);
            self.nbits += 8 * b.len() as u64;
        } else {
            for &x in b {
                self.write(8, x as u64);
            }
        }
    }

    pub fn append(&mut self, other: &BitWriter) {
        if self.nbits.is_multiple_of(8) {
            self.bytes.extend_from_slice(&other.bytes);
            self.nbits += other.nbits;
        } else {
            for i in 0..other.nbits {
                self.push_bit(other.bytes[(i / 8) as usize] >> (i % 8) & 1 != 0);
            }
        }
    }

    pub fn as_bytes(&self) -> &[u8] {
        &self.bytes
    }

    pub fn into_bytes(self) -> Vec<u8> {
        self.bytes
    }
}
