//! Real-time paced sink with no device, for tests. Environment, as the Python player:
//!   TONEARM_TEST_SINK=path        append everything the "DAC" received
//!   TONEARM_TEST_RATES=44100,...  PCM rates to report
//!   TONEARM_TEST_DSD_RATES=...    native DSD rates to report

use super::{Output, Pull};
use crate::player::{DevType, Format};
use std::io::Write;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

pub struct NullOutput {
    running: Arc<AtomicBool>,
    closed: Arc<AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl NullOutput {
    pub fn new() -> Self {
        NullOutput { running: Arc::new(AtomicBool::new(false)), closed: Arc::new(AtomicBool::new(true)), thread: None }
    }
}

fn env_rates(k: &str) -> Option<Vec<u32>> {
    let v = std::env::var(k).ok()?;
    Some(v.split(',').filter_map(|x| x.trim().parse().ok()).collect())
}

impl Output for NullOutput {
    fn supported_rates(&mut self) -> Option<Vec<u32>> { env_rates("TONEARM_TEST_RATES") }
    fn supported_dsd_rates(&mut self) -> Option<Vec<u32>> { env_rates("TONEARM_TEST_DSD_RATES") }

    fn open(&mut self, fmt: &Format, pull: Pull) -> Result<DevType, String> {
        self.close();
        let dev = if fmt.kind == "dsd" { DevType::Dsd8 }
            else if fmt.kind == "pcm" && fmt.sample_fmt == "s16le" { DevType::I16 } else { DevType::I32 };
        let (running, closed) = (self.running.clone(), self.closed.clone());
        closed.store(false, Ordering::SeqCst);
        let rate = fmt.rate as f64;
        let ch = fmt.channels as usize;
        self.thread = Some(std::thread::spawn(move || {
            let period = if dev == DevType::Dsd8 { 8192 } else { 1024 };
            let mut buf = vec![0u8; period * ch * dev.width()];
            let mut sink = std::env::var("TONEARM_TEST_SINK").ok()
                .and_then(|p| std::fs::OpenOptions::new().create(true).append(true).open(p).ok());
            let mut next = Instant::now();
            while !closed.load(Ordering::SeqCst) {
                if running.load(Ordering::SeqCst) {
                    pull(&mut buf, period);
                    if let Some(f) = sink.as_mut() { let _ = f.write_all(&buf); let _ = f.flush(); }
                    next += Duration::from_secs_f64(period as f64 / rate);
                    let now = Instant::now();
                    if next > now { std::thread::sleep(next - now); }
                } else {
                    std::thread::sleep(Duration::from_millis(10));
                    next = Instant::now();
                }
            }
        }));
        Ok(dev)
    }

    fn start(&mut self) -> Result<(), String> { self.running.store(true, Ordering::SeqCst); Ok(()) }
    fn stop(&mut self) { self.running.store(false, Ordering::SeqCst); }
    fn close(&mut self) {
        self.closed.store(true, Ordering::SeqCst);
        self.running.store(false, Ordering::SeqCst);
        if let Some(t) = self.thread.take() { let _ = t.join(); }
    }
}
