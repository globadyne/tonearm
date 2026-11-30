//! tonearm-dsp: PCM in (interleaved f64le on stdin), DSD out (one byte of eight
//! 1-bit samples per channel per frame, MSB first, interleaved, on stdout).
//!
//!   tonearm-dsp --in-rate 44100 --channels 2 --dsd DSD256 \
//!               --filter poly-sinc-mp --modulator sdm7 [--gain-db 0]
//!   tonearm-dsp --list        (filters and modulators as JSON)
//!   ... [--eq eq.json]        parametric EQ / convolution / preamp before upsampling
//!   tonearm-dsp --out pcm --format s24le --in-rate 96000 --channels 2 --eq eq.json
//!                             EQ only: PCM out at the input rate (dithered to 16/24 bit)
//!
//! Pipeline per channel:  input --[long sinc, L/M]--> 705.6 kHz
//!                              --[short sinc, xN]--> DSD rate --> modulator
//! Output is trimmed for the filters' delay and padded at the end, so N seconds in
//! gives exactly N seconds out: consecutive tracks line up sample for sample.

mod eq;
mod filters;
mod modulator;

use filters::{gcd, kaiser_beta, kaiser_len, lowpass, minimum_phase, Resampler};
use modulator::Modulator;
use std::io::{self, BufWriter, Read, Write};

const MID: u64 = 705_600;

struct FilterSpec {
    id: &'static str,
    name: &'static str,
    pass: f64,      // passband edge, fraction of the source's Nyquist
    stop: f64,      // stopband edge, fraction of the source's Nyquist
    atten: f64,     // dB
    min_phase: bool,
    about: &'static str,
}

const FILTERS: &[FilterSpec] = &[
    FilterSpec { id: "poly-sinc-lp", name: "Sinc, linear phase", pass: 0.907, stop: 1.0, atten: 170.0, min_phase: false,
        about: "Flat to 20 kHz, full stop at Nyquist, no aliasing. Symmetric ringing before and after transients." },
    FilterSpec { id: "poly-sinc-mp", name: "Sinc, minimum phase", pass: 0.907, stop: 1.0, atten: 170.0, min_phase: true,
        about: "Same response with no pre-ringing; ringing moves after transients and phase shifts near 20 kHz." },
    FilterSpec { id: "poly-sinc-long-lp", name: "Sinc long, linear phase", pass: 0.975, stop: 1.0, atten: 170.0, min_phase: false,
        about: "Flat to 21.5 kHz with a very steep, long filter. Most extended treble; longest ringing, at Nyquist only." },
    FilterSpec { id: "poly-sinc-short-mp", name: "Sinc short, minimum phase", pass: 0.82, stop: 1.18, atten: 150.0, min_phase: true,
        about: "Gentle and short: rolls off from 18 kHz, allows a little aliasing above 22 kHz, very little ringing." },
];

const MODULATORS: &[(&str, &str, &str)] = &[
    ("sdm5", "5th order", "Most headroom and stability; very low noise to 20 kHz."),
    ("sdm7", "7th order", "Lowest noise in the audio band; noise rises from 40-50 kHz (DSD256/512)."),
    ("sdm7w", "7th order, wide", "Noise kept low far above the audio band (to 80-100 kHz at DSD256/512)."),
];

fn dsd_rate(name: &str) -> Option<u64> {
    Some(match name { "DSD64" => 2_822_400, "DSD128" => 5_644_800, "DSD256" => 11_289_600, "DSD512" => 22_579_200, _ => return None })
}

struct Chain {
    eq: Option<eq::ChannelEq>,
    e: Vec<f64>,
    s1: Option<Resampler>,
    s2: Resampler,
    m: Modulator,
    trim: u64,        // DSD samples still to drop (filter delay)
    a: Vec<f64>,
    b: Vec<f64>,
    bits: Vec<u8>,
}

impl Chain {
    fn run(&mut self, input: &[f64]) {
        self.a.clear();
        self.b.clear();
        let input: &[f64] = match &mut self.eq {
            Some(q) => { self.e.clear(); q.process(input, &mut self.e); &self.e }
            None => input,
        };
        let mid: &[f64] = match &mut self.s1 {
            Some(s1) => { s1.process(input, &mut self.a); &self.a }
            None => input,
        };
        self.s2.process(mid, &mut self.b);
        let mut start = 0usize;
        if self.trim > 0 {
            start = (self.trim as usize).min(self.b.len());
            self.trim -= start as u64;
        }
        self.m.run(&self.b[start..], &mut self.bits);
    }
}

fn arg(args: &[String], k: &str) -> Option<String> {
    args.iter().position(|a| a == k).and_then(|i| args.get(i + 1).cloned())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--list") {
        let f: Vec<_> = FILTERS.iter().map(|f| serde_json::json!({"id": f.id, "name": f.name, "about": f.about,
            "min_phase": f.min_phase, "passband": f.pass, "atten_db": f.atten})).collect();
        let designs = modulator::designs();
        let m: Vec<_> = MODULATORS.iter().map(|(id, name, about)| serde_json::json!({"id": id, "name": name, "about": about,
            "noise_20k_db": designs[id].as_object().map(|o| o.iter().map(|(k, v)| (k.clone(), v["noise_20k_db"].clone())).collect::<serde_json::Map<_, _>>())})).collect();
        println!("{}", serde_json::json!({"filters": f, "modulators": m, "dsd": ["DSD64", "DSD128", "DSD256", "DSD512"],
            "features": ["eq", "convolution", "pcm"]}));
        return;
    }
    let in_rate: u64 = arg(&args, "--in-rate").and_then(|v| v.parse().ok()).unwrap_or(44_100);
    let ch: usize = arg(&args, "--channels").and_then(|v| v.parse().ok()).unwrap_or(2);
    let eq_cfg: Option<eq::EqConfig> = arg(&args, "--eq").map(|p| {
        let t = std::fs::read_to_string(&p).unwrap_or_else(|e| die(&format!("{p}: {e}")));
        serde_json::from_str(&t).unwrap_or_else(|e| die(&format!("{p}: {e}")))
    });
    let make_eq = || -> Option<eq::Eq> {
        let cfg = eq_cfg.as_ref()?;
        let q = eq::Eq::new(cfg, in_rate, ch).unwrap_or_else(|e| die(&format!("EQ: {e}")));
        if q.active() { Some(q) } else { None }
    };
    if arg(&args, "--out").as_deref() == Some("pcm") {
        let fmt = arg(&args, "--format").unwrap_or_else(|| "s24le".into());
        return pcm_only(in_rate, ch, make_eq(), &fmt);
    }
    let dsd_name = arg(&args, "--dsd").unwrap_or_else(|| "DSD256".into());
    let fid = arg(&args, "--filter").unwrap_or_else(|| "poly-sinc-mp".into());
    let mid_name = arg(&args, "--modulator").unwrap_or_else(|| "sdm7".into());
    let gain_db: f64 = arg(&args, "--gain-db").and_then(|v| v.parse().ok()).unwrap_or(0.0);
    let dsd = dsd_rate(&dsd_name).unwrap_or_else(|| die(&format!("unknown DSD rate {dsd_name}")));
    let spec = FILTERS.iter().find(|f| f.id == fid).unwrap_or_else(|| die(&format!("unknown filter {fid}")));
    let design = modulator::design(&mid_name, &dsd_name).unwrap_or_else(|| die(&format!("unknown modulator {mid_name}")));
    if in_rate > MID {
        die("input above 705.6 kHz is not supported");
    }

    // stage 1: source rate -> 705.6 kHz, the filter that shapes the sound
    let g = gcd(MID, in_rate);
    let (l1, m1) = ((MID / g) as usize, (in_rate / g) as usize);
    let s1_proto = if l1 == 1 && m1 == 1 { None } else {
        let fs_up = in_rate as f64 * l1 as f64;
        let nyq = in_rate as f64 / 2.0;
        let (fp, fstop) = (spec.pass * nyq, spec.stop * nyq);
        let n = kaiser_len(spec.atten, (fstop - fp) / fs_up);
        let mut h = lowpass(n, (fp + fstop) / 2.0 / fs_up, kaiser_beta(spec.atten), l1 as f64);
        if spec.min_phase { h = minimum_phase(&h); }
        Some((h, l1, m1))
    };
    // stage 2: 705.6 kHz -> DSD rate; keeps up to ~140 kHz, removes images from 565 kHz
    let l2 = (dsd / MID) as usize;
    let fs2 = dsd as f64;
    let n2 = kaiser_len(150.0, (565_000.0 - 141_000.0) / fs2);
    let h2 = lowpass(n2, 353_000.0 / fs2, kaiser_beta(150.0), l2 as f64);

    let scale = 0.5 * 10f64.powf(gain_db / 20.0);   // PCM full scale -> SACD 0 dB (50% modulation)
    let eqs = make_eq();
    let eq_tail = eqs.as_ref().map(|q| q.tail as u64).unwrap_or(0);
    let eq_summary = eqs.as_ref().map(|q| format!(", EQ: {}", q.summary)).unwrap_or_default();
    let mut eq_chans: Vec<Option<eq::ChannelEq>> = match eqs { Some(q) => q.chans.into_iter().map(Some).collect(), None => (0..ch).map(|_| None).collect() };
    let mut chains: Vec<Chain> = (0..ch).map(|c| {
        let s1 = s1_proto.as_ref().map(|(h, l, m)| Resampler::new(h, *l, *m, !spec.min_phase));
        let s2 = Resampler::new(&h2, l2, 1, true);
        let delay = s1.as_ref().map(|s| s.delay_out * l2 as f64).unwrap_or(0.0) + s2.delay_out;
        Chain { eq: eq_chans[c].take(), e: vec![], s1, s2, m: Modulator::new(&design), trim: delay.round() as u64, a: vec![], b: vec![], bits: vec![] }
    }).collect();
    let taps1 = s1_proto.as_ref().map(|(h, _, _)| h.len()).unwrap_or(0);
    eprintln!("tonearm-dsp: {in_rate} Hz x{ch} -> {dsd_name}, {} ({} taps) + {} taps, {} ({} order), in-band noise {:.0} dB{eq_summary}",
        spec.name, taps1, h2.len(), mid_name, design.order, design.noise_20k_db);

    let stdin = io::stdin();
    let mut rd = stdin.lock();
    let mut wr = BufWriter::with_capacity(1 << 20, io::stdout().lock());
    const BLOCK: usize = 8192;
    let mut raw = vec![0u8; BLOCK * ch * 8];
    let mut pending = 0usize;
    let mut frames_in: u64 = 0;
    let mut bytes_out: u64 = 0;
    let mut planar: Vec<Vec<f64>> = vec![Vec::with_capacity(BLOCK); ch];
    let mut eof = false;
    let mut flush_left: Option<u64> = None;

    loop {
        // read a block of whole frames
        if !eof {
            while pending < raw.len() {
                match rd.read(&mut raw[pending..]) {
                    Ok(0) => { eof = true; break; }
                    Ok(n) => pending += n,
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(e) => die(&format!("read: {e}")),
                }
            }
        }
        let frame = ch * 8;
        let nframes = pending / frame;
        for p in planar.iter_mut() { p.clear(); }
        for f in 0..nframes {
            for c in 0..ch {
                let o = (f * ch + c) * 8;
                let v = f64::from_le_bytes(raw[o..o + 8].try_into().unwrap());
                planar[c].push(v * scale);
            }
        }
        raw.copy_within(nframes * frame..pending, 0);
        pending -= nframes * frame;
        frames_in += nframes as u64;

        if eof && nframes == 0 {
            // push silence through until the filters have emptied
            let left = *flush_left.get_or_insert(in_rate + eq_tail);    // up to 1 s of padding, plus the EQ's delay
            if left == 0 { break; }
            let n = left.min(BLOCK as u64) as usize;
            for p in planar.iter_mut() { p.resize(n, 0.0); }
            flush_left = Some(left - n as u64);
        }

        std::thread::scope(|s| {
            for (c, chain) in chains.iter_mut().enumerate() {
                let input = &planar[c];
                s.spawn(move || chain.run(input));
            }
        });

        // interleave whole bytes available on every channel, but never more than the input's length
        let expected = ((frames_in as u128 * dsd as u128) / (in_rate as u128 * 8)) as u64;
        let avail = chains.iter().map(|c| c.bits.len()).min().unwrap_or(0) as u64;
        let n = avail.min(expected.saturating_sub(bytes_out)) as usize;
        if n > 0 {
            let mut out = vec![0u8; n * ch];
            for (c, chain) in chains.iter_mut().enumerate() {
                for (i, b) in chain.bits.drain(..n).enumerate() {
                    out[i * ch + c] = b;
                }
            }
            if wr.write_all(&out).is_err() { return; }   // reader went away: stop quietly
            bytes_out += n as u64;
        }
        if eof && bytes_out >= expected { break; }
    }
    let _ = wr.flush();
    let resets: u64 = chains.iter().map(|c| c.m.resets).sum();
    let clips: u64 = chains.iter().map(|c| c.m.clips).sum();
    if clips > 0 {
        eprintln!("tonearm-dsp: clipped {clips} samples above 0 dBFS (inter-sample peaks); --gain-db -3 avoids it");
    }
    if resets > 0 {
        eprintln!("tonearm-dsp: modulator overloaded {resets} times (reduce the level with --gain-db)");
    }
}

/// EQ only: PCM in, PCM out at the same rate, dithered (TPDF) to 16 or 24 bit.
fn pcm_only(rate: u64, ch: usize, eqs: Option<eq::Eq>, fmt: &str) -> () {
    let (width, int_bits): (usize, u32) = match fmt {
        "s16le" => (2, 16), "s24le" => (3, 24), "s32le" => (4, 32), "f32le" => (4, 0), "f64le" => (8, 0),
        _ => die(&format!("unknown format {fmt}")),
    };
    let tail = eqs.as_ref().map(|q| q.tail).unwrap_or(0) as u64;
    if let Some(q) = &eqs { eprintln!("tonearm-dsp: {rate} Hz x{ch} PCM {fmt}, EQ: {}", q.summary); }
    let mut chans: Vec<Option<eq::ChannelEq>> = match eqs { Some(q) => q.chans.into_iter().map(Some).collect(), None => (0..ch).map(|_| None).collect() };
    let stdin = io::stdin();
    let mut rd = stdin.lock();
    let mut wr = BufWriter::with_capacity(1 << 20, io::stdout().lock());
    const BLOCK: usize = 8192;
    let frame = ch * 8;
    let mut raw = vec![0u8; BLOCK * frame];
    let mut pending = 0usize;
    let (mut frames_in, mut frames_out) = (0u64, 0u64);
    let mut planar: Vec<Vec<f64>> = vec![vec![]; ch];
    let mut outs: Vec<std::collections::VecDeque<f64>> = vec![Default::default(); ch];
    let mut tmp = vec![];
    let (mut eof, mut flush_left) = (false, None::<u64>);
    let mut rng: u64 = 0x9E37_79B9_7F4A_7C15;
    let mut clips = 0u64;
    let mut peak = 0f64;
    let full = if int_bits > 0 { (1u64 << (int_bits - 1)) as f64 } else { 1.0 };
    let mut rand = move || { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; (rng >> 11) as f64 / (1u64 << 53) as f64 };
    loop {
        if !eof {
            while pending < raw.len() {
                match rd.read(&mut raw[pending..]) {
                    Ok(0) => { eof = true; break; }
                    Ok(n) => pending += n,
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(e) => die(&format!("read: {e}")),
                }
            }
        }
        let n = pending / frame;
        for p in planar.iter_mut() { p.clear(); }
        for f in 0..n {
            for c in 0..ch {
                let o = (f * ch + c) * 8;
                planar[c].push(f64::from_le_bytes(raw[o..o + 8].try_into().unwrap()));
            }
        }
        raw.copy_within(n * frame..pending, 0);
        pending -= n * frame;
        frames_in += n as u64;
        if eof && n == 0 {
            let left = *flush_left.get_or_insert(tail + 1);
            if left == 0 { break; }
            let k = left.min(BLOCK as u64) as usize;
            for p in planar.iter_mut() { p.resize(k, 0.0); }
            flush_left = Some(left - k as u64);
        }
        for c in 0..ch {
            match &mut chans[c] {
                Some(q) => { tmp.clear(); q.process(&planar[c], &mut tmp); outs[c].extend(tmp.iter()); }
                None => outs[c].extend(planar[c].iter()),
            }
        }
        let avail = outs.iter().map(|o| o.len()).min().unwrap_or(0) as u64;
        let k = avail.min(frames_in - frames_out) as usize;
        if k > 0 {
            let mut buf = Vec::with_capacity(k * ch * width);
            for _ in 0..k {
                for o in outs.iter_mut() {
                    let x = o.pop_front().unwrap();
                    peak = peak.max(x.abs());
                    match int_bits {
                        0 if width == 4 => buf.extend_from_slice(&(x as f32).to_le_bytes()),
                        0 => buf.extend_from_slice(&x.to_le_bytes()),
                        bits => {
                            let d = if bits < 32 { rand() - rand() } else { 0.0 };    // TPDF, 1 LSB
                            let mut v = (x * full + d).round();
                            if v > full - 1.0 || v < -full { clips += 1; v = v.clamp(-full, full - 1.0); }
                            let v = v as i64;
                            buf.extend_from_slice(&v.to_le_bytes()[..width]);
                        }
                    }
                }
            }
            if wr.write_all(&buf).is_err() { return; }
            frames_out += k as u64;
        }
        if eof && frames_out >= frames_in { break; }
    }
    let _ = wr.flush();
    if clips > 0 {
        eprintln!("tonearm-dsp: clipped {clips} samples (peak {:+.1} dBFS); lower the preamp", 20.0 * peak.log10());
    }
}

fn die(msg: &str) -> ! {
    eprintln!("tonearm-dsp: {msg}");
    std::process::exit(2);
}
