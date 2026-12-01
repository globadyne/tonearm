//! FIR design (Kaiser-windowed sinc, optional minimum phase) and a streaming
//! polyphase rational resampler.

use rustfft::{num_complex::Complex64, FftPlanner};
use std::f64::consts::PI;

fn bessel_i0(x: f64) -> f64 {
    let (mut sum, mut term, mut k) = (1.0, 1.0, 1.0);
    let q = x * x / 4.0;
    loop {
        term *= q / (k * k);
        sum += term;
        if term < sum * 1e-17 {
            return sum;
        }
        k += 1.0;
    }
}

/// Kaiser beta for a stopband attenuation in dB.
pub fn kaiser_beta(atten_db: f64) -> f64 {
    if atten_db > 50.0 {
        0.1102 * (atten_db - 8.7)
    } else if atten_db > 21.0 {
        0.5842 * (atten_db - 21.0).powf(0.4) + 0.07886 * (atten_db - 21.0)
    } else {
        0.0
    }
}

/// Number of taps for a Kaiser design with transition width `dw` (in units of the
/// sample rate, i.e. cycles/sample) and attenuation `atten_db`.
pub fn kaiser_len(atten_db: f64, dw: f64) -> usize {
    (((atten_db - 7.95) / (2.285 * 2.0 * PI * dw)).ceil() as usize + 1) | 1
}

/// Lowpass with cutoff `fc` (cycles/sample, 6 dB point), `n` taps, linear phase.
/// DC gain is `gain`.
pub fn lowpass(n: usize, fc: f64, beta: f64, gain: f64) -> Vec<f64> {
    let m = (n - 1) as f64 / 2.0;
    let i0b = bessel_i0(beta);
    let mut h: Vec<f64> = (0..n)
        .map(|i| {
            let t = i as f64 - m;
            let s = if t == 0.0 { 2.0 * fc } else { (2.0 * PI * fc * t).sin() / (PI * t) };
            let r = t / m;
            let w = bessel_i0(beta * (1.0 - r * r).max(0.0).sqrt()) / i0b;
            s * w
        })
        .collect();
    let sum: f64 = h.iter().sum();
    for v in h.iter_mut() {
        *v *= gain / sum;
    }
    h
}

/// Minimum-phase version of a linear-phase FIR with the same magnitude response
/// (homomorphic method). Removes all pre-ringing; the ringing moves after the
/// transient.
pub fn minimum_phase(h: &[f64]) -> Vec<f64> {
    let n = h.len();
    let size = (n * 16).next_power_of_two();
    let mut planner = FftPlanner::<f64>::new();
    let fwd = planner.plan_fft_forward(size);
    let inv = planner.plan_fft_inverse(size);
    let mut buf: Vec<Complex64> = (0..size).map(|i| Complex64::new(if i < n { h[i] } else { 0.0 }, 0.0)).collect();
    fwd.process(&mut buf);
    // log magnitude (floored far below the stopband), real cepstrum
    for c in buf.iter_mut() {
        *c = Complex64::new(c.norm().max(1e-14).ln(), 0.0);
    }
    inv.process(&mut buf);
    let scale = 1.0 / size as f64;
    for c in buf.iter_mut() {
        *c *= scale;
    }
    // fold the cepstrum: causal part doubled, anti-causal removed
    for i in 1..size / 2 {
        buf[i] *= 2.0;
        buf[size - i] = Complex64::new(0.0, 0.0);
    }
    fwd.process(&mut buf);
    for c in buf.iter_mut() {
        *c = c.exp();
    }
    inv.process(&mut buf);
    // keep the full length: the minimum-phase tail is small but needed for the
    // stopband (cutting it to half length leaves only ~45 dB of rejection)
    let out_len = n;
    let mut out: Vec<f64> = buf[..out_len].iter().map(|c| c.re * scale).collect();
    let g: f64 = h.iter().sum::<f64>() / out.iter().sum::<f64>();
    for v in out.iter_mut() {
        *v *= g;
    }
    out
}

/// Streaming rational resampler by L/M, polyphase. One instance per channel.
pub struct Resampler {
    l: usize,
    m: usize,
    taps: usize,              // taps per phase
    phases: Vec<Vec<f64>>,    // phases[p][k] = h[p + k*L], reversed for a forward dot product
    hist: Vec<f64>,           // input history (ring-free: compacted as it grows)
    base: u64,                // input index of hist[0]
    t: u64,                   // output position in the upsampled (input*L) domain
    n_in: u64,                // input samples received
    pub delay_out: f64,       // group delay, in output samples (linear phase only)
}

impl Resampler {
    pub fn new(h: &[f64], l: usize, m: usize, linear_phase: bool) -> Self {
        let taps = (h.len() + l - 1) / l;
        let mut phases = vec![vec![0.0; taps]; l];
        for (i, &v) in h.iter().enumerate() {
            let (p, k) = (i % l, i / l);
            phases[p][taps - 1 - k] = v;
        }
        let delay = if linear_phase { (h.len() - 1) as f64 / 2.0 / m as f64 } else { 0.0 };
        Resampler { l, m, taps, phases, hist: vec![0.0; taps], base: 0, t: 0, n_in: 0, delay_out: delay }
    }

    /// Feed input samples; append the outputs they complete to `out`.
    pub fn process(&mut self, input: &[f64], out: &mut Vec<f64>) {
        self.hist.extend_from_slice(input);
        self.n_in += input.len() as u64;
        let (l, m, taps) = (self.l as u64, self.m as u64, self.taps);
        // output n uses input index i = t / L and the `taps` samples ending there
        loop {
            let i = self.t / l;
            if i >= self.n_in {
                break;
            }
            let p = (self.t % l) as usize;
            // hist starts with `taps` zeros, so input i sits at hist[i - base + taps]
            let end = (i - self.base) as usize + taps + 1;
            let x = &self.hist[end - taps..end];
            let c = &self.phases[p];
            let mut acc = 0.0;
            for k in 0..taps {
                acc += c[k] * x[k];
            }
            out.push(acc);
            self.t += m;
        }
        // drop history no longer needed
        let drop = (self.t / l - self.base) as usize;
        if drop > 65536 {
            self.hist.drain(..drop);
            self.base += drop as u64;
        }
    }

    pub fn ratio(&self) -> f64 {
        self.l as f64 / self.m as f64
    }
}

pub fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 { a } else { gcd(b, a % b) }
}
