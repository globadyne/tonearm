//! 1-bit delta-sigma modulators in error-feedback form.
//!
//! The noise transfer function H(z) (designed in design/ntf.py) is realised as a
//! cascade of monic second-order sections. With quantiser error e = y - v:
//!     v[n] = u[n] + (H - 1) e      =>      y = u + H e
//! Because every section is monic, the cascade's response to the current error is
//! exactly e[n] plus terms from the past, so the loop needs no algebraic solving.

use serde::Deserialize;

#[derive(Deserialize, Clone)]
pub struct Design {
    pub order: usize,
    pub hinf: f64,
    pub band: f64,
    pub sos: Vec<[f64; 4]>, // b1 b2 a1 a2 (b0 = a0 = 1)
    pub noise_20k_db: f64,
}

pub fn designs() -> serde_json::Value {
    serde_json::from_str(include_str!("ntf.json")).expect("ntf.json")
}

pub fn design(name: &str, dsd: &str) -> Option<Design> {
    let all = designs();
    serde_json::from_value(all.get(name)?.get(dsd)?.clone()).ok()
}

/// Clip level: 0.5 dB above SACD 0 dB, so full-scale material passes untouched.
const CLIP: f64 = 0.53;

pub struct Modulator {
    sos: Vec<[f64; 4]>,
    z1: Vec<f64>,
    z2: Vec<f64>,
    pub resets: u64,
    pub clips: u64,
    limit: f64,
}

impl Modulator {
    pub fn new(d: &Design) -> Self {
        let n = d.sos.len();
        Modulator { sos: d.sos.clone(), z1: vec![0.0; n], z2: vec![0.0; n], resets: 0, clips: 0, limit: 8.0 }
    }

    /// Modulate `u` (|u| <= ~0.5 is the SACD 0 dB level) into bits, packed MSB-first
    /// into `out`, one byte per 8 input samples.
    #[inline(never)]
    pub fn run(&mut self, u: &[f64], out: &mut Vec<u8>) {
        let n = self.sos.len();
        let mut byte = 0u8;
        for (i, &x0) in u.iter().enumerate() {
            // Peaks between samples can exceed 0 dBFS once upsampled (loud masters).
            // A 1-bit loop can't follow them; clip at SACD 0 dB (50%) instead of
            // letting the loop overload.
            let x = if x0.abs() > CLIP { self.clips += 1; CLIP.copysign(x0) } else { x0 };
            // past-only contribution of the cascade (transposed DF-II: out = in + z1)
            let mut past = 0.0;
            for s in 0..n {
                past += self.z1[s];
            }
            let v = x + past;
            let y = if v >= 0.0 { 1.0 } else { -1.0 };
            let e = y - v;
            // advance the cascade with the actual error
            let mut inp = e;
            for s in 0..n {
                let [b1, b2, a1, a2] = self.sos[s];
                let o = inp + self.z1[s];
                self.z1[s] = b1 * inp - a1 * o + self.z2[s];
                self.z2[s] = b2 * inp - a2 * o;
                inp = o;
            }
            // a 1-bit loop pushed past its stable range runs away: start it over
            if past.abs() > self.limit {
                self.z1.iter_mut().for_each(|z| *z = 0.0);
                self.z2.iter_mut().for_each(|z| *z = 0.0);
                self.resets += 1;
            }
            byte = (byte << 1) | (y > 0.0) as u8;
            if i % 8 == 7 {
                out.push(byte);
                byte = 0;
            }
        }
    }
}
