//! ASIO, talking to the DAC maker's driver directly (no PortAudio): PCM at the
//! file's own rate and format, and native DSD (kAsioSetIoFormat), as the Python
//! player's asio_dsd.py does, which is proven on the Gustard X16.
//!
//! An ASIO driver is a COM object that must be created and called from one
//! thread, whose window messages are pumped: every driver call here runs on the
//! "asio" host thread. The driver calls bufferSwitch from its own thread; that
//! callback fills the buffers from the player.

use super::{Device, Output, Pull, PROBE_RATES};
use crate::player::{DevType, Format, DSD_IDLE};
use std::ffi::c_void;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

// ---------------- Win32 / COM, declared directly ----------------
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Guid { d1: u32, d2: u16, d3: u16, d4: [u8; 8] }

#[repr(C)]
struct Msg { hwnd: *mut c_void, message: u32, wparam: usize, lparam: isize, time: u32, pt: [i32; 2], private: u32 }

#[link(name = "ole32")]
extern "system" {
    fn CoInitializeEx(pv: *mut c_void, coinit: u32) -> i32;
    fn CLSIDFromString(lpsz: *const u16, pclsid: *mut Guid) -> i32;
    fn CoCreateInstance(clsid: *const Guid, outer: *mut c_void, ctx: u32, iid: *const Guid, ppv: *mut *mut c_void) -> i32;
}
#[link(name = "user32")]
extern "system" {
    fn PeekMessageW(msg: *mut Msg, hwnd: *mut c_void, min: u32, max: u32, remove: u32) -> i32;
    fn TranslateMessage(msg: *const Msg) -> i32;
    fn DispatchMessageW(msg: *const Msg) -> isize;
    fn GetDesktopWindow() -> *mut c_void;
}

fn pump() {
    unsafe {
        let mut m: Msg = std::mem::zeroed();
        while PeekMessageW(&mut m, std::ptr::null_mut(), 0, 0, 1) != 0 {
            TranslateMessage(&m);
            DispatchMessageW(&m);
        }
    }
}

// ---------------- ASIO SDK definitions ----------------
const ASE_OK: i32 = 0;
const ASE_SUCCESS: i32 = 0x3F4847A0;
const ASIO_TRUE: i32 = 1;
const K_SELECTOR_SUPPORTED: i32 = 1;
const K_ENGINE_VERSION: i32 = 2;
const K_RESET_REQUEST: i32 = 3;
const K_RESYNC_REQUEST: i32 = 5;
const K_LATENCIES_CHANGED: i32 = 6;
const K_SET_IO_FORMAT: i32 = 0x23111961;
const K_CAN_DO_IO_FORMAT: i32 = 0x23112004;
const K_PCM_FORMAT: i32 = 0;
const K_DSD_FORMAT: i32 = 1;
// sample types
const ST_INT16_LSB: i32 = 16;
const ST_INT24_LSB: i32 = 17;
const ST_INT32_LSB: i32 = 18;
const ST_FLOAT32_LSB: i32 = 19;
const ST_INT32_LSB24: i32 = 27;
const ST_DSD_LSB1: i32 = 32;
const ST_DSD_MSB1: i32 = 33;

pub const DSD_RATES: [u32; 4] = [2_822_400, 5_644_800, 11_289_600, 22_579_200];

#[repr(C)]
struct BufferInfo { is_input: i32, channel: i32, buffers: [*mut c_void; 2] }
#[repr(C)]
struct ChannelInfo { channel: i32, is_input: i32, is_active: i32, group: i32, typ: i32, name: [u8; 32] }
#[repr(C)]
struct IoFormat { format: i32, future: [u8; 508] }
#[repr(C)]
struct Callbacks {
    buffer_switch: extern "C" fn(i32, i32),
    rate_changed: extern "C" fn(f64),
    message: extern "C" fn(i32, i32, *mut c_void, *mut f64) -> i32,
    buffer_switch_ti: extern "C" fn(*mut c_void, i32, i32) -> *mut c_void,
}

/// IASIO, by vtable slot (after IUnknown's three).
struct Driver(*mut c_void);
unsafe impl Send for Driver {}

impl Driver {
    unsafe fn slot(&self, i: usize) -> *const c_void {
        let vtbl = *(self.0 as *const *const *const c_void);
        *vtbl.add(i)
    }
    fn create(clsid: &str) -> Result<Driver, String> {
        let mut g = Guid::default();
        let w: Vec<u16> = clsid.encode_utf16().chain(std::iter::once(0)).collect();
        unsafe {
            if CLSIDFromString(w.as_ptr(), &mut g) != 0 { return Err(format!("bad driver CLSID {clsid}")); }
            let mut p: *mut c_void = std::ptr::null_mut();
            let hr = CoCreateInstance(&g, std::ptr::null_mut(), 1, &g, &mut p);   // ASIO drivers use the CLSID as the IID
            if hr != 0 || p.is_null() { return Err(format!("Failed to load the ASIO driver (0x{:08x})", hr as u32)); }
            Ok(Driver(p))
        }
    }
    fn release(&self) { unsafe { let f: extern "system" fn(*mut c_void) -> u32 = std::mem::transmute(self.slot(2)); f(self.0); } }
    fn init(&self) -> i32 { unsafe { let f: extern "system" fn(*mut c_void, *mut c_void) -> i32 = std::mem::transmute(self.slot(3)); f(self.0, GetDesktopWindow()) } }
    fn start(&self) -> i32 { unsafe { let f: extern "system" fn(*mut c_void) -> i32 = std::mem::transmute(self.slot(7)); f(self.0) } }
    fn stop(&self) -> i32 { unsafe { let f: extern "system" fn(*mut c_void) -> i32 = std::mem::transmute(self.slot(8)); f(self.0) } }
    fn channels(&self) -> (i32, i32) {
        let (mut i, mut o) = (0i32, 0i32);
        unsafe { let f: extern "system" fn(*mut c_void, *mut i32, *mut i32) -> i32 = std::mem::transmute(self.slot(9)); f(self.0, &mut i, &mut o); }
        (i, o)
    }
    fn buffer_sizes(&self) -> (i32, i32, i32, i32) {
        let (mut a, mut b, mut c, mut d) = (0, 0, 0, 0);
        unsafe { let f: extern "system" fn(*mut c_void, *mut i32, *mut i32, *mut i32, *mut i32) -> i32 = std::mem::transmute(self.slot(11)); f(self.0, &mut a, &mut b, &mut c, &mut d); }
        (a, b, c, d)
    }
    fn can_rate(&self, r: f64) -> bool { unsafe { let f: extern "system" fn(*mut c_void, f64) -> i32 = std::mem::transmute(self.slot(12)); f(self.0, r) == ASE_OK } }
    fn set_rate(&self, r: f64) -> i32 { unsafe { let f: extern "system" fn(*mut c_void, f64) -> i32 = std::mem::transmute(self.slot(14)); f(self.0, r) } }
    fn channel_type(&self, ch: i32) -> i32 {
        let mut ci = ChannelInfo { channel: ch, is_input: 0, is_active: 0, group: 0, typ: -1, name: [0; 32] };
        unsafe { let f: extern "system" fn(*mut c_void, *mut ChannelInfo) -> i32 = std::mem::transmute(self.slot(18)); f(self.0, &mut ci); }
        ci.typ
    }
    fn create_buffers(&self, infos: &mut [BufferInfo], size: i32, cb: *const Callbacks) -> i32 {
        unsafe {
            let f: extern "system" fn(*mut c_void, *mut BufferInfo, i32, i32, *const Callbacks) -> i32 = std::mem::transmute(self.slot(19));
            f(self.0, infos.as_mut_ptr(), infos.len() as i32, size, cb)
        }
    }
    fn dispose_buffers(&self) -> i32 { unsafe { let f: extern "system" fn(*mut c_void) -> i32 = std::mem::transmute(self.slot(20)); f(self.0) } }
    fn future(&self, sel: i32, opt: *mut c_void) -> i32 { unsafe { let f: extern "system" fn(*mut c_void, i32, *mut c_void) -> i32 = std::mem::transmute(self.slot(22)); f(self.0, sel, opt) } }
    fn output_ready(&self) -> i32 { unsafe { let f: extern "system" fn(*mut c_void) -> i32 = std::mem::transmute(self.slot(23)); f(self.0) } }
    fn set_dsd(&self, on: bool) -> bool {
        let mut fmt = IoFormat { format: if on { K_DSD_FORMAT } else { K_PCM_FORMAT }, future: [0; 508] };
        let p = &mut fmt as *mut IoFormat as *mut c_void;
        if on && self.future(K_CAN_DO_IO_FORMAT, p) != ASE_SUCCESS { return false; }
        self.future(K_SET_IO_FORMAT, p) == ASE_SUCCESS
    }
}

// ---------------- driver registry ----------------
fn drivers() -> Vec<(String, String)> {
    use winreg::enums::*;
    let mut out: Vec<(String, String)> = vec![];
    for flag in [KEY_WOW64_64KEY, 0] {
        let Ok(root) = winreg::RegKey::predef(HKEY_LOCAL_MACHINE).open_subkey_with_flags("SOFTWARE\\ASIO", KEY_READ | flag) else { continue };
        for name in root.enum_keys().flatten() {
            if out.iter().any(|(n, _)| *n == name) { continue; }
            if let Ok(k) = root.open_subkey(&name) {
                if let Ok(clsid) = k.get_value::<String, _>("CLSID") { out.push((name, clsid)); }
            }
        }
    }
    out
}

pub fn list_devices() -> Vec<Device> {
    let mut v: Vec<Device> = drivers().into_iter().map(|(n, _)| Device {
        id: format!("asio:{n}"), name: format!("{n} (ASIO)"), api: "ASIO".into(), channels: 2, default_rate: 0.0 }).collect();
    v.sort_by_key(|d| d.name.to_lowercase());
    v
}

// ---------------- the callback side ----------------
struct Cb {
    pull: Pull,
    drv: *mut c_void,
    bufs: Vec<[*mut c_void; 2]>,
    frames: usize,             // per half-buffer, in device frames (DSD: bytes)
    dev: DevType,
    lsb_dsd: bool,
    output_ready: bool,
    tmp: Vec<u8>,
}
unsafe impl Send for Cb {}

static CB: Mutex<Option<Cb>> = Mutex::new(None);
static CALLBACKS: AtomicU64 = AtomicU64::new(0);
static RESET: AtomicU64 = AtomicU64::new(0);

fn rev(b: u8) -> u8 { b.reverse_bits() }

fn fill(cb: &mut Cb, index: usize) {
    let ch = cb.bufs.len();
    let w = cb.dev.width();
    let need = cb.frames * ch * w;
    cb.tmp.resize(need, 0);
    (cb.pull)(&mut cb.tmp, cb.frames);
    for (c, b) in cb.bufs.iter().enumerate() {
        let dst = b[index] as *mut u8;
        if dst.is_null() { continue; }
        unsafe {
            for f in 0..cb.frames {
                let s = (f * ch + c) * w;
                for k in 0..w {
                    let mut v = cb.tmp[s + k];
                    if cb.lsb_dsd { v = rev(v); }
                    *dst.add(f * w + k) = v;
                }
            }
        }
    }
}

extern "C" fn buffer_switch(index: i32, _direct: i32) {
    CALLBACKS.fetch_add(1, Ordering::Relaxed);
    if let Ok(mut g) = CB.lock() {
        if let Some(cb) = g.as_mut() {
            fill(cb, (index & 1) as usize);
            if cb.output_ready { Driver(cb.drv).output_ready(); }
        }
    }
}
extern "C" fn buffer_switch_ti(params: *mut c_void, index: i32, direct: i32) -> *mut c_void {
    buffer_switch(index, direct);
    params
}
extern "C" fn rate_changed(_r: f64) {}
extern "C" fn message(sel: i32, value: i32, _m: *mut c_void, _o: *mut f64) -> i32 {
    match sel {
        K_SELECTOR_SUPPORTED => matches!(value, K_ENGINE_VERSION | K_RESET_REQUEST | K_RESYNC_REQUEST | K_LATENCIES_CHANGED) as i32,
        K_ENGINE_VERSION => 2,
        K_RESET_REQUEST => { RESET.fetch_add(1, Ordering::Relaxed); 1 }
        K_RESYNC_REQUEST | K_LATENCIES_CHANGED => 1,
        _ => 0,
    }
}
static CALLBACKS_STRUCT: Callbacks = Callbacks { buffer_switch, rate_changed, message, buffer_switch_ti };

// ---------------- the host thread ----------------
enum Cmd {
    Probe(String, Sender<Result<(Vec<u32>, Vec<u32>), String>>),
    Open(String, Format, Pull, Sender<Result<DevType, String>>),
    Start(Sender<Result<(), String>>),
    Stop(Sender<()>),
    Close(Sender<()>),
}

struct Open { drv: Driver, dsd: bool, running: bool }

fn host() -> &'static Mutex<Sender<Cmd>> {
    static H: OnceLock<Mutex<Sender<Cmd>>> = OnceLock::new();
    H.get_or_init(|| {
        let (tx, rx) = channel::<Cmd>();
        std::thread::Builder::new().name("asio".into()).spawn(move || host_loop(rx)).expect("asio thread");
        Mutex::new(tx)
    })
}

fn host_loop(rx: Receiver<Cmd>) {
    unsafe { CoInitializeEx(std::ptr::null_mut(), 0x2); }   // apartment-threaded, as the drivers expect
    let mut cur: Option<Open> = None;
    loop {
        let cmd = match rx.recv_timeout(Duration::from_millis(10)) {
            Ok(c) => c,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => { pump(); continue; }
            Err(_) => return,
        };
        match cmd {
            Cmd::Probe(clsid, reply) => { let _ = reply.send(probe(&clsid)); }
            Cmd::Open(clsid, fmt, pull, reply) => {
                close(&mut cur);
                let r = open(&clsid, &fmt, pull);
                let _ = reply.send(r.as_ref().map(|(_, d)| *d).map_err(|e| e.clone()));
                if let Ok((o, _)) = r { cur = Some(o); }
            }
            Cmd::Start(reply) => {
                let r = match cur.as_mut() {
                    None => Err("ASIO device isn't open".to_string()),
                    Some(o) if o.running => Ok(()),
                    Some(o) => start(o),
                };
                let _ = reply.send(r);
            }
            Cmd::Stop(reply) => {
                if let Some(o) = cur.as_mut() { if o.running { o.drv.stop(); o.running = false; } }
                let _ = reply.send(());
            }
            Cmd::Close(reply) => { close(&mut cur); let _ = reply.send(()); }
        }
    }
}

fn probe(clsid: &str) -> Result<(Vec<u32>, Vec<u32>), String> {
    let drv = Driver::create(clsid)?;
    let res = (|| {
        if drv.init() != ASIO_TRUE { return Err("the ASIO driver failed to initialise".to_string()); }
        let pcm: Vec<u32> = PROBE_RATES.iter().copied().filter(|r| drv.can_rate(*r as f64)).collect();
        let mut dsd = vec![];
        if drv.set_dsd(true) {
            dsd = DSD_RATES.iter().copied().filter(|r| drv.can_rate(*r as f64)).collect();
            drv.set_dsd(false);
        }
        Ok((pcm, dsd))
    })();
    drv.release();
    res
}

fn dev_type(st: i32, fmt: &Format) -> Result<DevType, String> {
    let dop = fmt.kind == "dop";
    match st {
        ST_INT32_LSB => Ok(DevType::I32),
        ST_INT24_LSB => Ok(DevType::I24),
        ST_INT32_LSB24 => Ok(DevType::I32R24),
        ST_FLOAT32_LSB if !dop => Ok(DevType::F32),
        ST_INT16_LSB if fmt.sample_fmt == "s16le" && !dop => Ok(DevType::I16),
        ST_INT16_LSB => Err("the ASIO driver only takes 16-bit samples, so this track can't play bit-perfect".into()),
        ST_FLOAT32_LSB => Err("the ASIO driver takes float samples, which can't carry DoP; choose native DSD".into()),
        t => Err(format!("unsupported ASIO sample type {t}")),
    }
}

fn open(clsid: &str, fmt: &Format, pull: Pull) -> Result<(Open, DevType), String> {
    let drv = Driver::create(clsid)?;
    let res: Result<DevType, String> = (|| {
        if drv.init() != ASIO_TRUE { return Err("the ASIO driver failed to initialise".into()); }
        let dsd = fmt.kind == "dsd";
        let rate = if dsd { fmt.rate as f64 * 8.0 } else { fmt.rate as f64 };
        if dsd {
            if !drv.set_dsd(true) { return Err("this ASIO driver has no native DSD mode".into()); }
        } else {
            drv.set_dsd(false);          // harmless when the driver has no DSD mode
        }
        if drv.set_rate(rate) != ASE_OK {
            return Err(if dsd { format!("the driver refused native DSD at {} MHz", rate / 1e6) }
                       else { format!("the driver refused {} Hz", rate) });
        }
        let (_, outs) = drv.channels();
        let ch = fmt.channels as i32;
        if outs < ch { return Err(format!("the driver has {outs} output channels, {ch} needed")); }
        let st = drv.channel_type(0);
        let (dev, lsb) = if dsd {
            match st {
                ST_DSD_MSB1 => (DevType::Dsd8, false),
                ST_DSD_LSB1 => (DevType::Dsd8, true),
                t => return Err(format!("unsupported DSD sample type {t}")),
            }
        } else { (dev_type(st, fmt)?, false) };
        let (mn, mx, pref, gran) = drv.buffer_sizes();
        // the driver's preferred size, as Roon uses; only if very short (< 5 ms), go larger
        let mut size = pref;
        if (size as f64) < rate * 0.005 {
            size = (rate * 0.010) as i32;
            if gran == -1 { size = (size as u32).next_power_of_two() as i32; }
            else if gran > 0 { size -= (size - mn) % gran; }
            size = size.clamp(mn, mx);
        }
        if dsd { size -= size % 8; }
        let mut infos: Vec<BufferInfo> = (0..ch).map(|c| BufferInfo { is_input: 0, channel: c, buffers: [std::ptr::null_mut(); 2] }).collect();
        // the callback state must exist before createBuffers: some drivers call back at once
        *CB.lock().unwrap() = Some(Cb { pull: pull.clone(), drv: drv.0, bufs: vec![], frames: 0, dev, lsb_dsd: lsb, output_ready: false, tmp: vec![] });
        if drv.create_buffers(&mut infos, size, &CALLBACKS_STRUCT) != ASE_OK {
            *CB.lock().unwrap() = None;
            return Err("the ASIO driver couldn't create its buffers".into());
        }
        let frames = if dsd { size as usize / 8 } else { size as usize };
        let ready = drv.output_ready() == ASE_OK;
        {
            let mut g = CB.lock().unwrap();
            let cb = g.as_mut().unwrap();
            cb.bufs = infos.iter().map(|i| i.buffers).collect();
            cb.frames = frames;
            cb.output_ready = ready;
            fill(cb, 0);
            fill(cb, 1);
        }
        log::info!("ASIO open: {} {}, {} ch, buffer {} (min {}, max {}, preferred {}, granularity {}), sample type {} ({}), outputReady {}",
            if dsd { "native DSD at" } else { "PCM at" }, if dsd { format!("{:.4} MHz", rate / 1e6) } else { format!("{} Hz", rate) },
            ch, size, mn, mx, pref, gran, st, dev.name(), if ready { "yes" } else { "no" });
        Ok(dev)
    })();
    match res {
        Ok(dev) => Ok((Open { drv, dsd: fmt.kind == "dsd", running: false }, dev)),
        Err(e) => {
            *CB.lock().unwrap() = None;
            if fmt.kind == "dsd" { drv.set_dsd(false); }
            drv.release();
            Err(e)
        }
    }
}

fn start(o: &mut Open) -> Result<(), String> {
    let before = CALLBACKS.load(Ordering::Relaxed);
    let err = o.drv.start();
    if err != ASE_OK { return Err(format!("the ASIO driver wouldn't start (ASIOStart error {err})")); }
    o.running = true;
    // audio must really flow: the driver has to start asking for buffers
    let t0 = Instant::now();
    while CALLBACKS.load(Ordering::Relaxed) == before && t0.elapsed() < Duration::from_millis(2500) {
        pump();
        std::thread::sleep(Duration::from_millis(5));
    }
    if CALLBACKS.load(Ordering::Relaxed) == before {
        o.drv.stop();
        o.running = false;
        return Err("the ASIO driver started but never asked for audio (no buffer callbacks)".into());
    }
    Ok(())
}

fn close(cur: &mut Option<Open>) {
    let Some(o) = cur.take() else { return };
    if o.running { o.drv.stop(); }
    *CB.lock().unwrap() = None;            // late callbacks become no-ops
    o.drv.dispose_buffers();
    if o.dsd {
        o.drv.set_dsd(false);              // leave the driver in PCM mode for other apps
        o.drv.set_rate(44100.0);           // some drivers only leave DSD on a PCM rate change
    }
    o.drv.release();
}

fn call<T>(make: impl FnOnce(Sender<T>) -> Cmd) -> T {
    let (tx, rx) = channel();
    host().lock().unwrap().send(make(tx)).expect("asio host");
    rx.recv().expect("asio host reply")
}

// ---------------- the Output ----------------
pub struct AsioOutput {
    name: String,
    clsid: Option<String>,
    rates: Option<(Vec<u32>, Vec<u32>)>,
    open: bool,
}

impl AsioOutput {
    pub fn new(name: &str) -> Self {
        let clsid = drivers().into_iter().find(|(n, _)| n == name).map(|(_, c)| c);
        AsioOutput { name: name.to_string(), clsid, rates: None, open: false }
    }
    fn probe(&mut self) -> Option<&(Vec<u32>, Vec<u32>)> {
        if self.rates.is_none() && !self.open {
            let clsid = self.clsid.clone()?;
            match call(|tx| Cmd::Probe(clsid, tx)) {
                Ok(r) => {
                    log::info!("{}: PCM {:?}, native DSD {}", self.name, r.0,
                        if r.1.is_empty() { "none".into() } else { r.1.iter().map(|x| format!("DSD{}", x / 44100)).collect::<Vec<_>>().join(", ") });
                    self.rates = Some(r);
                }
                Err(e) => log::warn!("{}: {e}", self.name),
            }
        }
        self.rates.as_ref()
    }
}

impl Output for AsioOutput {
    fn supported_rates(&mut self) -> Option<Vec<u32>> {
        self.probe().map(|r| r.0.clone()).filter(|v| !v.is_empty())
    }
    fn supported_dsd_rates(&mut self) -> Option<Vec<u32>> {
        if std::env::var("TONEARM_NO_NATIVE_DSD").is_ok() { return None; }
        self.probe().map(|r| r.1.clone()).filter(|v| !v.is_empty())
    }
    fn open(&mut self, fmt: &Format, pull: Pull) -> Result<DevType, String> {
        let clsid = self.clsid.clone().ok_or_else(|| format!("ASIO driver '{}' not found", self.name))?;
        let r = call(|tx| Cmd::Open(clsid, fmt.clone(), pull, tx));
        self.open = r.is_ok();
        r
    }
    fn start(&mut self) -> Result<(), String> { call(Cmd::Start) }
    fn stop(&mut self) { call(Cmd::Stop) }
    fn close(&mut self) {
        if self.open { call(Cmd::Close); }
        self.open = false;
    }
}

#[allow(dead_code)]
const _IDLE: u8 = DSD_IDLE;
