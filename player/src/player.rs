//! The queue between the network and the DAC: segments arrive from Tonearm, the
//! output's callback pulls them in the device's exact sample format. Samples are
//! only repacked (zero-padded or narrowed to the bits they actually carry), never
//! changed. Gapless: segments in the same format play from one open device stream.

use serde::Deserialize;
use serde_json::json;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Instant;

pub const DSD_IDLE: u8 = 0x69;     // DSD silence pattern: silent, no clicks

#[derive(Deserialize, Clone, Debug, PartialEq)]
pub struct Format {
    pub kind: String,        // pcm | dop | dsd
    pub rate: u32,           // frames per second (for dsd: bytes per second per channel)
    pub channels: u16,
    pub sample_fmt: String,  // s16le | s32le (left-justified) | u8 (DSD bytes, MSB first)
    #[serde(default)]
    pub bits: u16,
}

impl Format {
    pub fn same(&self, o: &Format) -> bool {
        self.kind == o.kind && self.rate == o.rate && self.channels == o.channels && self.sample_fmt == o.sample_fmt
    }
    pub fn wire_width(&self) -> usize {
        match self.sample_fmt.as_str() { "s16le" => 2, "u8" => 1, _ => 4 }
    }
}

/// What the device takes, per sample (interleaved; ASIO de-interleaves itself).
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum DevType {
    I16,       // 16-bit
    I24,       // packed 24-bit
    I32,       // 32-bit, left-justified
    I32R24,    // 32-bit container, 24 bits right-justified (some ASIO drivers)
    F32,       // float (ASIO); exact for up to 24-bit sources
    Dsd8,      // DSD bytes, MSB first
}

impl DevType {
    pub fn width(self) -> usize {
        match self { DevType::I16 => 2, DevType::I24 => 3, DevType::Dsd8 => 1, _ => 4 }
    }
    pub fn name(self) -> &'static str {
        match self { DevType::I16 => "int16", DevType::I24 => "int24", DevType::I32 => "int32",
                     DevType::I32R24 => "int32 (24-bit)", DevType::F32 => "float32", DevType::Dsd8 => "dsd8" }
    }
}

struct Item { seg: Option<i64>, fmt: Format, data: Vec<u8>, off: usize }

struct Inner {
    items: VecDeque<Item>,
    session: i64,
    cur_fmt: Option<Format>,
    dev: Option<DevType>,
    playing_seg: Option<i64>,
    seg_frames: u64,
    played: f64,
    buffered: f64,
    paused: bool,
    state: &'static str,
    eos: bool,
    error: Option<String>,
    dop_phase: u32,
    started: bool,
    idle_since: Option<Instant>,
    failed: Vec<(i64, Option<i64>)>,
}

pub struct Player {
    inner: Mutex<Inner>,
    reopen: (Mutex<bool>, Condvar),
    pub output: Mutex<Box<dyn crate::output::Output>>,
    stopping: AtomicBool,
}

impl Player {
    pub fn new(output: Box<dyn crate::output::Output>) -> Arc<Self> {
        Arc::new(Player {
            inner: Mutex::new(Inner {
                items: VecDeque::new(), session: 0, cur_fmt: None, dev: None, playing_seg: None, seg_frames: 0,
                played: 0.0, buffered: 0.0, paused: false, state: "idle", eos: false, error: None, dop_phase: 0,
                started: false, idle_since: None, failed: vec![],
            }),
            reopen: (Mutex::new(false), Condvar::new()),
            output: Mutex::new(output),
            stopping: AtomicBool::new(false),
        })
    }

    fn poke(&self) {
        *self.reopen.0.lock().unwrap() = true;
        self.reopen.1.notify_one();
    }

    // ---------------- network side ----------------
    pub fn flush(&self, session: i64) {
        {
            let mut s = self.inner.lock().unwrap();
            s.session = session;
            s.failed.clear();
            s.error = None;
            s.items.clear();
            s.playing_seg = None;
            s.seg_frames = 0;
            s.played = 0.0;
            s.buffered = 0.0;
            s.eos = false;
            s.state = "idle";
        }
        self.stop_out();
    }

    pub fn add(&self, session: i64, seg: Option<i64>, fmt: &Format, data: Vec<u8>) {
        let need;
        {
            let mut s = self.inner.lock().unwrap();
            if session != s.session || s.failed.contains(&(session, seg)) {
                return;
            }
            s.buffered += data.len() as f64 / (fmt.rate as f64 * fmt.channels as f64 * fmt.wire_width() as f64);
            let head_same = s.items.front().map(|i| i.fmt.same(fmt)).unwrap_or(true);
            s.items.push_back(Item { seg, fmt: fmt.clone(), data, off: 0 });
            need = match &s.cur_fmt { None => true, Some(c) => !c.same(fmt) && head_same };
        }
        if need { self.poke(); }
    }

    pub fn end_of_stream(&self, session: i64) {
        let mut s = self.inner.lock().unwrap();
        if session == s.session { s.eos = true; }
    }

    pub fn pause(&self) {
        self.inner.lock().unwrap().paused = true;
        self.stop_out();
    }

    pub fn resume(&self) {
        self.inner.lock().unwrap().paused = false;
        self.start_out();
    }

    fn start_out(&self) {
        let go = {
            let mut s = self.inner.lock().unwrap();
            let go = !s.started && !s.paused && s.dev.is_some();
            if go { s.started = true; }
            go
        };
        if go {
            if let Err(e) = self.output.lock().unwrap().start() {
                let mut s = self.inner.lock().unwrap();
                s.started = false;
                s.error = Some(e.clone());
                s.state = "format_error";
                log::error!("{e}");
            }
        }
    }

    fn stop_out(&self) {
        let was = {
            let mut s = self.inner.lock().unwrap();
            std::mem::replace(&mut s.started, false)
        };
        if was { self.output.lock().unwrap().stop(); }
    }

    pub fn close_device(&self) {
        self.stop_out();
        self.output.lock().unwrap().close();
        let mut s = self.inner.lock().unwrap();
        s.cur_fmt = None;
        s.dev = None;
    }

    pub fn replace_output(&self, o: Box<dyn crate::output::Output>) {
        self.close_device();
        *self.output.lock().unwrap() = o;
    }

    pub fn is_open(&self) -> bool {
        self.inner.lock().unwrap().cur_fmt.is_some()
    }

    // ---------------- device side ----------------
    /// Open or reopen the device when the next audio needs a different format.
    pub fn ensure_device(self: &Arc<Self>) {
        let (next, cur, dev, state) = {
            let s = self.inner.lock().unwrap();
            (s.items.front().map(|i| i.fmt.clone()), s.cur_fmt.clone(), s.dev, s.state)
        };
        let Some(next) = next else {
            // release the DAC after 30 s with nothing to play
            let mut close = false;
            {
                let mut s = self.inner.lock().unwrap();
                if cur.is_some() && (state == "ended" || state == "idle") {
                    let t = *s.idle_since.get_or_insert_with(Instant::now);
                    close = t.elapsed().as_secs() > 30;
                }
            }
            if close { self.close_device(); }
            return;
        };
        self.inner.lock().unwrap().idle_since = None;
        if cur.as_ref().map(|c| c.same(&next)).unwrap_or(false) && dev.is_some() {
            self.start_out();
            return;
        }
        self.stop_out();
        let me = Arc::clone(self);
        let pull: crate::output::Pull = Arc::new(move |out: &mut [u8], frames: usize| me.pull(out, frames));
        let res = self.output.lock().unwrap().open(&next, pull);
        match res {
            Ok(dt) => {
                {
                    let mut s = self.inner.lock().unwrap();
                    s.dev = Some(dt);
                    s.cur_fmt = Some(next.clone());
                    s.error = None;
                    s.dop_phase = 0;
                }
                log::info!("device open: {} {} Hz, {} ch, {}", next.kind, next.rate, next.channels, dt.name());
                self.start_out();
            }
            Err(e) => {
                log::error!("{e}");
                let mut s = self.inner.lock().unwrap();
                s.error = Some(e);
                s.state = "format_error";
                s.dev = None;
                s.cur_fmt = None;
                // drop the unplayable segment, and anything more that arrives for it
                let seg = s.items.front().map(|i| i.seg).unwrap_or(None);
                let sess = s.session;
                s.failed.push((sess, seg));
                while s.items.front().map(|i| i.seg == seg).unwrap_or(false) {
                    s.items.pop_front();
                }
            }
        }
    }

    /// Runs ensure_device whenever something changes (its own thread).
    pub fn device_loop(self: Arc<Self>) {
        while !self.stopping.load(Ordering::Relaxed) {
            {
                let (m, c) = &self.reopen;
                let g = m.lock().unwrap();
                let (mut g, _) = c.wait_timeout(g, std::time::Duration::from_millis(50)).unwrap();
                *g = false;
            }
            self.ensure_device();
        }
    }

    fn silence(s: &mut Inner, out: &mut [u8]) {
        let Some(fmt) = s.cur_fmt.clone() else { out.fill(0); return; };
        match fmt.kind.as_str() {
            "dsd" => out.fill(DSD_IDLE),
            "dop" => {
                let dev = s.dev.unwrap_or(DevType::I32);
                let w = dev.width();
                let frame = w * fmt.channels as usize;
                let frames = out.len() / frame;
                for f in 0..frames {
                    let marker: u32 = if (f as u32 + s.dop_phase) % 2 == 0 { 0x05 } else { 0xFA };
                    let v: u32 = ((marker << 16) | ((DSD_IDLE as u32) << 8) | DSD_IDLE as u32) << 8;
                    for c in 0..fmt.channels as usize {
                        let o = f * frame + c * w;
                        let b = v.to_le_bytes();
                        if w == 4 { out[o..o + 4].copy_from_slice(&b); } else { out[o..o + 3].copy_from_slice(&b[1..4]); }
                    }
                }
                s.dop_phase = (s.dop_phase + frames as u32) % 2;
                out[frames * frame..].fill(0);
            }
            _ => out.fill(0),
        }
    }

    /// Repack wire samples into the device's container. Samples unchanged.
    fn convert(src: &[u8], fmt: &Format, dev: DevType, out: &mut [u8]) {
        let n = src.len() / fmt.wire_width();
        let s16 = fmt.sample_fmt == "s16le";
        if dev == DevType::Dsd8 || (s16 && dev == DevType::I16) {
            out[..src.len()].copy_from_slice(src);
            return;
        }
        for i in 0..n {
            let v: i32 = if s16 {
                (i16::from_le_bytes([src[2 * i], src[2 * i + 1]]) as i32) << 16
            } else {
                i32::from_le_bytes([src[4 * i], src[4 * i + 1], src[4 * i + 2], src[4 * i + 3]])
            };
            match dev {
                DevType::I32 => out[4 * i..4 * i + 4].copy_from_slice(&v.to_le_bytes()),
                DevType::I24 => out[3 * i..3 * i + 3].copy_from_slice(&v.to_le_bytes()[1..4]),
                DevType::I32R24 => out[4 * i..4 * i + 4].copy_from_slice(&(v >> 8).to_le_bytes()),
                DevType::F32 => out[4 * i..4 * i + 4].copy_from_slice(&((v >> 8) as f32 / 8_388_608.0).to_le_bytes()),
                DevType::I16 => out[2 * i..2 * i + 2].copy_from_slice(&((v >> 16) as i16).to_le_bytes()),
                DevType::Dsd8 => unreachable!(),
            }
        }
    }

    /// Audio callback: fill `out` (interleaved, device format) from the queue; never blocks for long.
    pub fn pull(&self, out: &mut [u8], _frames: usize) {
        let mut s = self.inner.lock().unwrap();
        let need = out.len();
        let mut written = 0usize;
        let Some(fmt) = s.cur_fmt.clone() else { out.fill(0); return; };
        let dev = s.dev.unwrap_or(DevType::I32);
        let frame_out = dev.width() * fmt.channels as usize;
        while written < need {
            let Some(it) = s.items.front_mut() else { break };
            if !it.fmt.same(&fmt) { break; }       // the next segment needs a device reopen
            let in_frame = it.fmt.channels as usize * it.fmt.wire_width();
            let avail = (it.data.len() - it.off) / in_frame;
            let take = ((need - written) / frame_out).min(avail);
            if take == 0 { break; }
            let src = &it.data[it.off..it.off + take * in_frame];
            Self::convert(src, &it.fmt, dev, &mut out[written..written + take * frame_out]);
            it.off += take * in_frame;
            let seg = it.seg;
            let rate = it.fmt.rate as f64;
            let kind_dop = it.fmt.kind == "dop";
            let done = it.off >= it.data.len();
            written += take * frame_out;
            if s.playing_seg != seg { s.playing_seg = seg; s.seg_frames = 0; }
            s.seg_frames += take as u64;
            s.played += take as f64 / rate;
            s.buffered = (s.buffered - take as f64 / rate).max(0.0);
            if kind_dop { s.dop_phase = (s.dop_phase + take as u32) % 2; }
            if done { s.items.pop_front(); }
        }
        if written < need {
            Self::silence(&mut s, &mut out[written..]);
            if s.items.is_empty() {
                s.state = if s.eos { "ended" } else if s.playing_seg.is_some() { "buffering" } else { "idle" };
            } else {
                drop(s);
                self.poke();
            }
        } else {
            s.state = "playing";
        }
    }

    pub fn status(&self) -> serde_json::Value {
        let s = self.inner.lock().unwrap();
        let mut st = if s.paused && s.playing_seg.is_some() { "paused" } else { s.state };
        if s.error.is_some() && st != "playing" { st = "format_error"; }
        json!({"type": "status", "session": s.session, "seg": s.playing_seg, "frames": s.seg_frames,
               "played": (s.played * 1000.0).round() / 1000.0, "buffered": (s.buffered * 100.0).round() / 100.0,
               "state": st, "message": s.error})
    }
}
