//! Equalisation before the upsampler (or on its own, for PCM output):
//!   - parametric EQ: RBJ biquads (peaking, shelves, high/low pass, notch), f64
//!   - convolution: an impulse response from a WAV file (room correction from REW,
//!     Acourate, DRC...), one per channel or one for all, resampled to the source
//!     rate if needed, by uniformly partitioned FFT convolution
//!   - preamp
//! The convolution filter's own delay (taken as the position of its largest
//! sample, the usual centre of a linear-phase correction filter) is reported so
//! the engine can trim it: output stays aligned with input, track after track.

use crate::filters::{gcd, kaiser_beta, kaiser_len, lowpass, Resampler};
use rustfft::{num_complex::Complex, Fft, FftPlanner};
use serde::Deserialize;
use std::sync::Arc;

#[derive(Deserialize, Clone, Debug)]
pub struct Band {
    #[serde(rename = "type")]
    pub kind: String,           // peak | lowshelf | highshelf | lowpass | highpass | notch
    pub freq: f64,
    #[serde(default)]
    pub gain: f64,              // dB
    #[serde(default = "default_q")]
    pub q: f64,
    #[serde(default = "yes")]
    pub on: bool,
    #[serde(default)]
    pub channel: Option<usize>, // None = every channel
}
fn default_q() -> f64 { 0.707 }
fn yes() -> bool { true }

#[derive(Deserialize, Clone, Debug, Default)]
pub struct EqConfig {
    #[serde(default)]
    pub preamp: f64,            // dB
    #[serde(default)]
    pub bands: Vec<Band>,
    #[serde(default)]
    pub convolution: Option<String>,   // path to a WAV impulse response
}

#[derive(Clone)]
struct Biquad { b0: f64, b1: f64, b2: f64, a1: f64, a2: f64, z1: f64, z2: f64 }

impl Biquad {
    /// RBJ Audio EQ Cookbook coefficients.
    fn new(b: &Band, fs: f64) -> Option<Self> {
        if !b.on || b.freq <= 0.0 || b.freq >= fs / 2.0 { return None; }
        let w0 = 2.0 * std::f64::consts::PI * b.freq / fs;
        let (s, c) = (w0.sin(), w0.cos());
        let q = b.q.max(0.05);
        let alpha = s / (2.0 * q);
        let a = 10f64.powf(b.gain / 40.0);
        let (b0, b1, b2, a0, a1, a2) = match b.kind.as_str() {
            "peak" => (1.0 + alpha * a, -2.0 * c, 1.0 - alpha * a, 1.0 + alpha / a, -2.0 * c, 1.0 - alpha / a),
            "lowshelf" => {
                let k = 2.0 * a.sqrt() * alpha;
                (a * ((a + 1.0) - (a - 1.0) * c + k), 2.0 * a * ((a - 1.0) - (a + 1.0) * c), a * ((a + 1.0) - (a - 1.0) * c - k),
                 (a + 1.0) + (a - 1.0) * c + k, -2.0 * ((a - 1.0) + (a + 1.0) * c), (a + 1.0) + (a - 1.0) * c - k)
            }
            "highshelf" => {
                let k = 2.0 * a.sqrt() * alpha;
                (a * ((a + 1.0) + (a - 1.0) * c + k), -2.0 * a * ((a - 1.0) + (a + 1.0) * c), a * ((a + 1.0) + (a - 1.0) * c - k),
                 (a + 1.0) - (a - 1.0) * c + k, 2.0 * ((a - 1.0) - (a + 1.0) * c), (a + 1.0) - (a - 1.0) * c - k)
            }
            "lowpass" => ((1.0 - c) / 2.0, 1.0 - c, (1.0 - c) / 2.0, 1.0 + alpha, -2.0 * c, 1.0 - alpha),
            "highpass" => ((1.0 + c) / 2.0, -(1.0 + c), (1.0 + c) / 2.0, 1.0 + alpha, -2.0 * c, 1.0 - alpha),
            "notch" => (1.0, -2.0 * c, 1.0, 1.0 + alpha, -2.0 * c, 1.0 - alpha),
            _ => return None,
        };
        Some(Biquad { b0: b0 / a0, b1: b1 / a0, b2: b2 / a0, a1: a1 / a0, a2: a2 / a0, z1: 0.0, z2: 0.0 })
    }

    #[inline]
    fn run(&mut self, x: f64) -> f64 {
        // transposed direct form II
        let y = self.b0 * x + self.z1;
        self.z1 = self.b1 * x - self.a1 * y + self.z2;
        self.z2 = self.b2 * x - self.a2 * y;
        y
    }
}

/// Uniformly partitioned overlap-save convolution.
struct Convolver {
    p: usize,                              // partition (block) length
    parts: Vec<Vec<Complex<f64>>>,         // IR spectrum per partition (size 2p)
    fdl: Vec<Vec<Complex<f64>>>,           // frequency-domain delay line
    head: usize,
    prev: Vec<f64>,                        // last p input samples
    inbuf: Vec<f64>,                       // samples waiting for a full block
    outq: std::collections::VecDeque<f64>,
    fwd: Arc<dyn Fft<f64>>,
    inv: Arc<dyn Fft<f64>>,
    scratch: Vec<Complex<f64>>,
    acc: Vec<Complex<f64>>,
}

impl Convolver {
    fn new(ir: &[f64], p: usize, planner: &mut FftPlanner<f64>) -> Self {
        let n = 2 * p;
        let fwd = planner.plan_fft_forward(n);
        let inv = planner.plan_fft_inverse(n);
        let k = ir.len().div_ceil(p).max(1);
        let parts = (0..k).map(|i| {
            let mut v = vec![Complex::new(0.0, 0.0); n];
            for (j, x) in ir.iter().skip(i * p).take(p).enumerate() { v[j] = Complex::new(*x, 0.0); }
            fwd.process(&mut v);
            v
        }).collect();
        Convolver {
            p, parts, fdl: vec![vec![Complex::new(0.0, 0.0); n]; k], head: 0, prev: vec![0.0; p],
            inbuf: Vec::with_capacity(p), outq: Default::default(), fwd, inv,
            scratch: vec![Complex::new(0.0, 0.0); n], acc: vec![Complex::new(0.0, 0.0); n],
        }
    }

    fn block(&mut self) {
        let (p, n) = (self.p, 2 * self.p);
        // spectrum of [previous block, this block]
        let x = &mut self.scratch;
        for i in 0..p { x[i] = Complex::new(self.prev[i], 0.0); x[p + i] = Complex::new(self.inbuf[i], 0.0); }
        self.fwd.process(x);
        let k = self.parts.len();
        self.head = (self.head + k - 1) % k;
        self.fdl[self.head].copy_from_slice(x);
        for a in self.acc.iter_mut() { *a = Complex::new(0.0, 0.0); }
        for (i, h) in self.parts.iter().enumerate() {
            let xi = &self.fdl[(self.head + i) % k];
            for j in 0..n { self.acc[j] += xi[j] * h[j]; }
        }
        self.inv.process(&mut self.acc);
        let norm = 1.0 / n as f64;
        for i in 0..p { self.outq.push_back(self.acc[p + i].re * norm); }
        self.prev.copy_from_slice(&self.inbuf);
        self.inbuf.clear();
    }

    /// Feed samples; output comes in whole blocks, so it lags the input by up to p
    /// samples in count (not in time: output sample i is input sample i filtered).
    fn process(&mut self, input: &[f64], out: &mut Vec<f64>) {
        for &x in input {
            self.inbuf.push(x);
            if self.inbuf.len() == self.p { self.block(); }
        }
        out.extend(self.outq.drain(..));
    }
}

pub struct ChannelEq {
    gain: f64,
    biquads: Vec<Biquad>,
    conv: Option<Convolver>,
    trim: usize,           // output samples still to drop: the filter's own delay
    tmp: Vec<f64>,
}

impl ChannelEq {
    /// Processes in place-ish: input -> out (same length over time, delay removed).
    pub fn process(&mut self, input: &[f64], out: &mut Vec<f64>) {
        self.tmp.clear();
        self.tmp.extend(input.iter().map(|x| x * self.gain));
        for bq in self.biquads.iter_mut() {
            for x in self.tmp.iter_mut() { *x = bq.run(*x); }
        }
        match &mut self.conv {
            None => out.extend_from_slice(&self.tmp),
            Some(c) => {
                let mut y = Vec::with_capacity(self.tmp.len() + c.p);
                c.process(&self.tmp, &mut y);
                let skip = self.trim.min(y.len());
                self.trim -= skip;
                out.extend_from_slice(&y[skip..]);
            }
        }
    }

}

pub struct Eq {
    pub chans: Vec<ChannelEq>,
    pub summary: String,
    pub tail: usize,       // samples of silence to push at the end (convolution latency)
}

/// Read a WAV impulse response: (rate, channels of samples). PCM 16/24/32 and float 32/64.
pub fn read_wav(path: &str) -> Result<(u64, Vec<Vec<f64>>), String> {
    let d = std::fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    if d.len() < 12 || &d[0..4] != b"RIFF" || &d[8..12] != b"WAVE" { return Err("not a WAV file".into()); }
    let (mut fmt, mut data) = (None, None);
    let mut i = 12;
    while i + 8 <= d.len() {
        let id = &d[i..i + 4];
        let n = u32::from_le_bytes(d[i + 4..i + 8].try_into().unwrap()) as usize;
        let body = &d[i + 8..(i + 8 + n).min(d.len())];
        if id == b"fmt " { fmt = Some(body); }
        if id == b"data" { data = Some(body); }
        i += 8 + n + (n & 1);
    }
    let (fmt, data) = (fmt.ok_or("WAV has no fmt chunk")?, data.ok_or("WAV has no data")?);
    let mut tag = u16::from_le_bytes([fmt[0], fmt[1]]);
    let ch = u16::from_le_bytes([fmt[2], fmt[3]]) as usize;
    let rate = u32::from_le_bytes(fmt[4..8].try_into().unwrap()) as u64;
    let bits = u16::from_le_bytes([fmt[14], fmt[15]]) as usize;
    if tag == 0xFFFE && fmt.len() >= 26 { tag = u16::from_le_bytes([fmt[24], fmt[25]]); }  // extensible
    if ch == 0 || bits == 0 { return Err("bad WAV header".into()); }
    let bps = bits / 8;
    let frames = data.len() / (bps * ch);
    let mut out = vec![Vec::with_capacity(frames); ch];
    for f in 0..frames {
        for (c, o) in out.iter_mut().enumerate() {
            let s = &data[(f * ch + c) * bps..(f * ch + c + 1) * bps];
            let v = match (tag, bits) {
                (1, 16) => i16::from_le_bytes([s[0], s[1]]) as f64 / 32768.0,
                (1, 24) => (i32::from_le_bytes([0, s[0], s[1], s[2]]) >> 8) as f64 / 8_388_608.0,
                (1, 32) => i32::from_le_bytes(s.try_into().unwrap()) as f64 / 2_147_483_648.0,
                (3, 32) => f32::from_le_bytes(s.try_into().unwrap()) as f64,
                (3, 64) => f64::from_le_bytes(s.try_into().unwrap()),
                _ => return Err(format!("unsupported WAV format ({tag}, {bits} bit)")),
            };
            o.push(v);
        }
    }
    Ok((rate, out))
}

fn resample_ir(ir: &[f64], from: u64, to: u64) -> Vec<f64> {
    if from == to { return ir.to_vec(); }
    let g = gcd(from, to);
    let (l, m) = ((to / g) as usize, (from / g) as usize);
    let fs_up = from as f64 * l as f64;
    let nyq = from.min(to) as f64 / 2.0;
    let (fp, fstop) = (0.95 * nyq, nyq);
    let n = kaiser_len(150.0, (fstop - fp) / fs_up);
    // interpolate (gain l makes up for the zero-stuffing), then scale by from/to so
    // the filter's frequency response keeps its level at the new rate
    let h = lowpass(n, (fp + fstop) / 2.0 / fs_up, kaiser_beta(150.0), l as f64);
    let mut r = Resampler::new(&h, l, m, true);
    let mut out = Vec::new();
    let mut padded = ir.to_vec();
    padded.extend(std::iter::repeat(0.0).take(n / l + 16));
    r.process(&padded, &mut out);
    let d = r.delay_out.round() as usize;
    let want = (ir.len() as u128 * to as u128 / from as u128) as usize;
    let scale = from as f64 / to as f64;
    out.iter().skip(d).take(want).map(|x| x * scale).collect()
}

impl Eq {
    pub fn new(cfg: &EqConfig, rate: u64, ch: usize) -> Result<Self, String> {
        let fs = rate as f64;
        let mut planner = FftPlanner::new();
        let irs = match &cfg.convolution {
            None => None,
            Some(p) => {
                let (r, chans) = read_wav(p)?;
                let chans: Vec<Vec<f64>> = chans.iter().map(|c| resample_ir(c, r, rate)).collect();
                Some((r, chans))
            }
        };
        let gain = 10f64.powf(cfg.preamp / 20.0);
        let mut summary = vec![];
        let nb = cfg.bands.iter().filter(|b| b.on).count();
        if cfg.preamp != 0.0 { summary.push(format!("preamp {:+.1} dB", cfg.preamp)); }
        if nb > 0 { summary.push(format!("{nb} EQ band{}", if nb == 1 { "" } else { "s" })); }
        let mut tail = 0;
        let mut chans_eq = vec![];
        for c in 0..ch {
            let biquads = cfg.bands.iter().filter(|b| b.channel.map_or(true, |x| x == c))
                .filter_map(|b| Biquad::new(b, fs)).collect();
            let (conv, delay) = match &irs {
                None => (None, 0),
                Some((_, v)) => {
                    let ir = &v[c.min(v.len() - 1)];
                    // delay of the filter: where its peak is
                    let delay = ir.iter().enumerate().fold((0, 0.0), |m, (i, x)| if x.abs() > m.1 { (i, x.abs()) } else { m }).0;
                    let p = if rate > 200_000 { 8192 } else if rate > 100_000 { 4096 } else { 2048 };
                    (Some(Convolver::new(ir, p, &mut planner)), delay)
                }
            };
            let block = conv.as_ref().map(|c| c.p).unwrap_or(0);
            tail = tail.max(block + delay);
            chans_eq.push(ChannelEq { gain, biquads, conv, trim: delay, tmp: vec![] });
        }
        if let Some((r, v)) = &irs {
            summary.push(format!("convolution {} taps x{}{}", v[0].len(), v.len(),
                if *r != rate { format!(" (from {} kHz)", *r as f64 / 1000.0) } else { String::new() }));
        }
        Ok(Eq { chans: chans_eq, summary: summary.join(", "), tail })
    }

    pub fn active(&self) -> bool {
        self.chans.iter().any(|c| c.gain != 1.0 || !c.biquads.is_empty() || c.conv.is_some())
    }
}
