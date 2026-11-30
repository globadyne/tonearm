//! Output backends. Each opens a device for one exact format and pulls audio
//! from the player in its own callback or thread.
//!   - null:   paced, no device (tests; also records what a "DAC" would get)
//!   - wasapi: Windows, exclusive mode (no mixer, no resampling)
//!   - asio:   Windows, the DAC maker's driver, PCM and native DSD

use crate::player::{DevType, Format};
use serde::Serialize;
use std::sync::Arc;

pub type Pull = Arc<dyn Fn(&mut [u8], usize) + Send + Sync>;

#[derive(Serialize, Clone, Debug)]
pub struct Device {
    pub id: String,
    pub name: String,
    pub api: String,
    pub channels: u32,
    pub default_rate: f64,
}

pub trait Output: Send {
    fn supported_rates(&mut self) -> Option<Vec<u32>> { None }
    /// DSD rates (Hz) played natively; None when the device has no DSD mode.
    fn supported_dsd_rates(&mut self) -> Option<Vec<u32>> { None }
    fn open(&mut self, fmt: &Format, pull: Pull) -> Result<DevType, String>;
    fn start(&mut self) -> Result<(), String> { Ok(()) }
    fn stop(&mut self) {}
    fn close(&mut self) {}
}

pub const PROBE_RATES: [u32; 10] = [44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000];

pub mod null;
#[cfg(windows)]
pub mod asio;
#[cfg(windows)]
pub mod wasapi;

/// Every output device on this computer: ASIO drivers first (the most direct path).
pub fn list_devices(null: bool) -> Vec<Device> {
    if null {
        return vec![Device { id: "null".into(), name: "Null output (test)".into(), api: "null".into(), channels: 8, default_rate: 44100.0 }];
    }
    #[allow(unused_mut)]
    let mut out: Vec<Device> = vec![];
    #[cfg(windows)]
    {
        out.extend(asio::list_devices());
        out.extend(wasapi::list_devices());
    }
    out
}

pub fn default_device(null: bool) -> Option<String> {
    if null { return Some("null".into()); }
    #[cfg(windows)]
    { return wasapi::default_device(); }
    #[allow(unreachable_code)]
    None
}

pub fn make(null: bool, device: &str) -> Box<dyn Output> {
    if null || device == "null" {
        return Box::new(null::NullOutput::new());
    }
    #[cfg(windows)]
    {
        if let Some(name) = device.strip_prefix("asio:") {
            return Box::new(asio::AsioOutput::new(name));
        }
        if let Some(id) = device.strip_prefix("wasapi:") {
            return Box::new(wasapi::WasapiOutput::new(id));
        }
    }
    Box::new(null::NullOutput::new())
}
