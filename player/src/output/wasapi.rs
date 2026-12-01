//! WASAPI in exclusive mode: the DAC gets the track's own rate and samples, with
//! the Windows mixer, resampler and effects out of the path. Event-driven.
//!
//! COM objects stay on the thread that made them: each open device has its own
//! render thread that creates, runs and releases everything.

use super::{Device, Output, Pull, PROBE_RATES};
use crate::player::{DevType, Format};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::Arc;
use windows::core::{GUID, PCWSTR};
use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
use windows::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
use windows::Win32::Media::Audio::*;
use windows::Win32::Media::KernelStreaming::{KSDATAFORMAT_SUBTYPE_PCM, WAVE_FORMAT_EXTENSIBLE};
use windows::Win32::System::Com::*;
use windows::Win32::System::Threading::{CreateEventW, WaitForSingleObject};

fn com() {
    unsafe { let _ = CoInitializeEx(None, COINIT_MULTITHREADED); }
}

fn enumerator() -> windows::core::Result<IMMDeviceEnumerator> {
    unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }
}

fn device_id(d: &IMMDevice) -> Option<String> {
    unsafe {
        let p = d.GetId().ok()?;
        let s = p.to_string().ok();
        CoTaskMemFree(Some(p.0 as *const _));
        s
    }
}

fn friendly_name(d: &IMMDevice) -> String {
    unsafe {
        d.OpenPropertyStore(STGM_READ).ok()
            .and_then(|st| st.GetValue(&PKEY_Device_FriendlyName).ok())
            .map(|v| v.to_string())
            .unwrap_or_else(|| "Output".into())
    }
}

pub fn list_devices() -> Vec<Device> {
    com();
    let mut out = vec![];
    let Ok(en) = enumerator() else { return out };
    unsafe {
        let Ok(col) = en.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE) else { return out };
        let n = col.GetCount().unwrap_or(0);
        for i in 0..n {
            let Ok(d) = col.Item(i) else { continue };
            let Some(id) = device_id(&d) else { continue };
            out.push(Device { id: format!("wasapi:{id}"), name: format!("{} (WASAPI exclusive)", friendly_name(&d)),
                              api: "Windows WASAPI".into(), channels: 2, default_rate: 0.0 });
        }
    }
    out.sort_by_key(|d| d.name.to_lowercase());
    out
}

pub fn default_device() -> Option<String> {
    com();
    unsafe {
        let d = enumerator().ok()?.GetDefaultAudioEndpoint(eRender, eConsole).ok()?;
        device_id(&d).map(|id| format!("wasapi:{id}"))
    }
}

fn find(id: &str) -> windows::core::Result<IMMDevice> {
    let w: Vec<u16> = id.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe { enumerator()?.GetDevice(PCWSTR(w.as_ptr())) }
}

fn wfx(rate: u32, ch: u16, container: u16, valid: u16) -> WAVEFORMATEXTENSIBLE {
    let block = ch * container / 8;
    WAVEFORMATEXTENSIBLE {
        Format: WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_EXTENSIBLE as u16, nChannels: ch, nSamplesPerSec: rate,
            nAvgBytesPerSec: rate * block as u32, nBlockAlign: block, wBitsPerSample: container,
            cbSize: (std::mem::size_of::<WAVEFORMATEXTENSIBLE>() - std::mem::size_of::<WAVEFORMATEX>()) as u16,
        },
        Samples: WAVEFORMATEXTENSIBLE_0 { wValidBitsPerSample: valid },
        dwChannelMask: if ch == 2 { 3 } else if ch == 1 { 4 } else { (1u32 << ch) - 1 },
        SubFormat: KSDATAFORMAT_SUBTYPE_PCM,
    }
}

/// Containers that carry the samples unchanged, best first.
fn candidates(fmt: &Format) -> Vec<(u16, u16, DevType)> {
    let bits = if fmt.bits > 0 { fmt.bits } else if fmt.sample_fmt == "s16le" { 16 } else { 24 };
    if fmt.sample_fmt == "s16le" && fmt.kind == "pcm" {
        vec![(16, 16, DevType::I16), (32, 32, DevType::I32), (32, 24, DevType::I32), (24, 24, DevType::I24)]
    } else if bits > 24 {
        vec![(32, 32, DevType::I32)]
    } else {
        vec![(32, 32, DevType::I32), (32, 24, DevType::I32), (24, 24, DevType::I24)]
    }
}

fn supported(client: &IAudioClient, f: &WAVEFORMATEXTENSIBLE) -> bool {
    unsafe { client.IsFormatSupported(AUDCLNT_SHAREMODE_EXCLUSIVE, &f.Format as *const WAVEFORMATEX, None) }.is_ok()
}

pub struct WasapiOutput {
    id: String,
    running: Arc<AtomicBool>,
    stop: Arc<AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
    rates: Option<Vec<u32>>,
}

impl WasapiOutput {
    pub fn new(id: &str) -> Self {
        WasapiOutput { id: id.to_string(), running: Arc::new(AtomicBool::new(false)), stop: Arc::new(AtomicBool::new(false)), thread: None, rates: None }
    }
}

struct Ev(HANDLE);
unsafe impl Send for Ev {}
impl Drop for Ev { fn drop(&mut self) { unsafe { let _ = CloseHandle(self.0); } } }

fn render(id: String, fmt: Format, pull: Pull, running: Arc<AtomicBool>, stop: Arc<AtomicBool>, ready: Sender<Result<DevType, String>>) {
    com();
    let setup = (|| -> Result<(IAudioClient, IAudioRenderClient, Ev, u32, usize, DevType), String> {
        let dev = find(&id).map_err(|e| format!("output device not found ({e})"))?;
        let ch = fmt.channels;
        let mut chosen = None;
        let probe: IAudioClient = unsafe { dev.Activate(CLSCTX_ALL, None) }.map_err(|e| e.to_string())?;
        for (container, valid, dt) in candidates(&fmt) {
            let f = wfx(fmt.rate, ch, container, valid);
            if supported(&probe, &f) { chosen = Some((f, dt)); break; }
        }
        drop(probe);
        let (f, dt) = chosen.ok_or_else(|| format!("the device refused {} Hz / {} ch in exclusive mode", fmt.rate, ch))?;
        let mut period: i64 = 0;
        let mut client: IAudioClient = unsafe { dev.Activate(CLSCTX_ALL, None) }.map_err(|e| e.to_string())?;
        unsafe { client.GetDevicePeriod(Some(&mut period), None) }.map_err(|e| e.to_string())?;
        period = period.max(100_000);       // at least 10 ms: smooth even on busy PCs
        let init = |c: &IAudioClient, p: i64| unsafe {
            c.Initialize(AUDCLNT_SHAREMODE_EXCLUSIVE, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, p, p, &f.Format as *const WAVEFORMATEX, None)
        };
        if let Err(e) = init(&client, period) {
            if e.code() != AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED { return Err(format!("exclusive mode refused: {e}")); }
            // align the period to the size the driver asked for, and start again
            let frames = unsafe { client.GetBufferSize() }.map_err(|e| e.to_string())?;
            period = (10_000_000.0 * frames as f64 / fmt.rate as f64 + 0.5) as i64;
            client = unsafe { dev.Activate(CLSCTX_ALL, None) }.map_err(|e| e.to_string())?;
            init(&client, period).map_err(|e| format!("exclusive mode refused: {e}"))?;
        }
        let ev = Ev(unsafe { CreateEventW(None, false, false, None) }.map_err(|e| e.to_string())?);
        unsafe { client.SetEventHandle(ev.0) }.map_err(|e| e.to_string())?;
        let rc: IAudioRenderClient = unsafe { client.GetService() }.map_err(|e| e.to_string())?;
        let frames = unsafe { client.GetBufferSize() }.map_err(|e| e.to_string())?;
        let block = f.Format.nBlockAlign as usize;
        let (container, valid) = (f.Format.wBitsPerSample, unsafe { f.Samples.wValidBitsPerSample });
        log::info!("WASAPI exclusive: {} Hz, {} ch, {}-bit container ({} valid), buffer {} frames", fmt.rate, ch,
            container, valid, frames);
        Ok((client, rc, ev, frames, block, dt))
    })();
    let (client, rc, ev, frames, block, dt) = match setup {
        Ok(x) => x,
        Err(e) => { let _ = ready.send(Err(e)); return; }
    };
    // 24-bit packed devices take DevType::I24; others take the player's interleaved bytes as they are
    let mut tmp = vec![0u8; frames as usize * block];
    let write = |tmp: &mut Vec<u8>| -> windows::core::Result<()> {
        unsafe {
            let p = rc.GetBuffer(frames)?;
            pull(tmp, frames as usize);
            std::ptr::copy_nonoverlapping(tmp.as_ptr(), p, tmp.len());
            rc.ReleaseBuffer(frames, 0)
        }
    };
    if let Err(e) = write(&mut tmp) { let _ = ready.send(Err(format!("first buffer failed: {e}"))); return; }
    let _ = ready.send(Ok(dt));
    let mut started = false;
    while !stop.load(Ordering::SeqCst) {
        let go = running.load(Ordering::SeqCst);
        if go && !started {
            if let Err(e) = unsafe { client.Start() } { log::error!("WASAPI start failed: {e}"); break; }
            started = true;
        } else if !go && started {
            unsafe { let _ = client.Stop(); }
            started = false;
        }
        if !started { std::thread::sleep(std::time::Duration::from_millis(5)); continue; }
        let w = unsafe { WaitForSingleObject(ev.0, 500) };
        if w != WAIT_OBJECT_0 { continue; }
        if let Err(e) = write(&mut tmp) { log::error!("WASAPI buffer failed: {e}"); break; }
    }
    unsafe { let _ = client.Stop(); }
}

impl Output for WasapiOutput {
    fn supported_rates(&mut self) -> Option<Vec<u32>> {
        if self.rates.is_none() {
            let id = self.id.clone();
            let r = std::thread::spawn(move || {
                com();
                let dev = find(&id).ok()?;
                let client: IAudioClient = unsafe { dev.Activate(CLSCTX_ALL, None) }.ok()?;
                let v: Vec<u32> = PROBE_RATES.iter().copied().filter(|&r| {
                    [(32u16, 32u16), (32, 24), (24, 24)].iter().any(|&(c, b)| supported(&client, &wfx(r, 2, c, b)))
                }).collect();
                Some(v)
            }).join().ok().flatten();
            self.rates = r.filter(|v| !v.is_empty());
        }
        self.rates.clone()
    }

    fn open(&mut self, fmt: &Format, pull: Pull) -> Result<DevType, String> {
        self.close();
        if fmt.kind == "dsd" { return Err("native DSD needs the DAC's ASIO driver; WASAPI plays DSD as DoP".into()); }
        self.stop.store(false, Ordering::SeqCst);
        self.running.store(false, Ordering::SeqCst);
        let (tx, rx) = channel();
        let (id, f, r, s) = (self.id.clone(), fmt.clone(), self.running.clone(), self.stop.clone());
        self.thread = Some(std::thread::Builder::new().name("wasapi".into())
            .spawn(move || render(id, f, pull, r, s, tx)).map_err(|e| e.to_string())?);
        match rx.recv() {
            Ok(Ok(dt)) => Ok(dt),
            Ok(Err(e)) => { self.close(); Err(e) }
            Err(_) => { self.close(); Err("the WASAPI thread stopped".into()) }
        }
    }

    fn start(&mut self) -> Result<(), String> { self.running.store(true, Ordering::SeqCst); Ok(()) }
    fn stop(&mut self) { self.running.store(false, Ordering::SeqCst); }
    fn close(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        if let Some(t) = self.thread.take() { let _ = t.join(); }
    }
}

#[allow(dead_code)]
const _G: GUID = GUID::zeroed();
