//! tonearm-player: bit-perfect endpoint for Tonearm (Windows: WASAPI exclusive and
//! ASIO, including native DSD). A drop-in for the Python player: same protocol,
//! same settings file and zone id, so Tonearm sees the same zone.
//!
//!   tonearm-player --server 192.168.1.20:8686 --device "Gustard"
//!   tonearm-player --list            output devices
//!   tonearm-player --null            test mode: no device (TONEARM_TEST_* as the Python player)

mod output;
mod player;

use player::{Format, Player};
use serde_json::{json, Value};
use std::net::{TcpStream, ToSocketAddrs, UdpSocket};
use std::path::PathBuf;
use std::time::{Duration, Instant};
use tungstenite::{Message, WebSocket};

const VERSION: &str = concat!(env!("CARGO_PKG_VERSION"), "-rust");
const DISCOVERY_PORT: u16 = 8687;
const MEMORY: u64 = 512 << 20;      // audio the server may load ahead: a whole CD or hi-res track

struct Args {
    server: Option<String>,
    discover: bool,
    follow_server: bool,
    device: Option<String>,
    name: Option<String>,
    list: bool,
    null: bool,
}

fn parse_args() -> Args {
    let a: Vec<String> = std::env::args().collect();
    let val = |k: &str| a.iter().position(|x| x == k).and_then(|i| a.get(i + 1).cloned());
    let has = |k: &str| a.iter().any(|x| x == k);
    if has("--help") || has("-h") {
        println!("tonearm-player [--server HOST:PORT] [--device NAME] [--name ZONE] [--list] [--discover] [--follow-server] [--null] [-v]");
        std::process::exit(0);
    }
    Args { server: val("--server"), discover: has("--discover"), follow_server: has("--follow-server"),
           device: val("--device"), name: val("--name"), list: has("--list"), null: has("--null") }
}

fn config_path() -> PathBuf {
    let base = std::env::var_os("APPDATA").map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".config"))
        .join("TonearmAgent");
    let _ = std::fs::create_dir_all(&base);
    base.join("agent.json")
}

fn load_config() -> serde_json::Map<String, Value> {
    std::fs::read_to_string(config_path()).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_default()
}

fn save_config(c: &serde_json::Map<String, Value>) {
    let _ = std::fs::write(config_path(), serde_json::to_string_pretty(c).unwrap_or_default());
}

fn hostname() -> String {
    std::env::var("COMPUTERNAME").or_else(|_| std::env::var("HOSTNAME")).ok()
        .or_else(|| std::fs::read_to_string("/etc/hostname").ok().map(|s| s.trim().to_string()))
        .unwrap_or_else(|| "Tonearm player".into())
}

fn new_id() -> String {
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos();
    format!("{:012x}", (t ^ (std::process::id() as u128) << 20) & 0xffff_ffff_ffff)
}

/// Find a Tonearm server: this computer first, then a broadcast on the LAN.
fn discover() -> Option<String> {
    let s = UdpSocket::bind("0.0.0.0:0").ok()?;
    s.set_broadcast(true).ok()?;
    s.set_read_timeout(Some(Duration::from_millis(1500))).ok()?;
    for t in ["127.0.0.1", "255.255.255.255"] {
        let _ = s.send_to(b"TONEARM?", (t, DISCOVERY_PORT));
    }
    let mut buf = [0u8; 2048];
    loop {
        let (n, addr) = s.recv_from(&mut buf).ok()?;
        let Ok(info) = serde_json::from_slice::<Value>(&buf[..n]) else { continue };
        if info.get("tonearm").and_then(|v| v.as_bool()).unwrap_or(false) {
            let host = if addr.ip().is_loopback() { "127.0.0.1".to_string() } else { addr.ip().to_string() };
            let port = info.get("port").and_then(|v| v.as_u64()).unwrap_or(8686);
            log::info!("found Tonearm on {} ({host})", info.get("name").and_then(|v| v.as_str()).unwrap_or("?"));
            return Some(format!("{host}:{port}"));
        }
    }
}

fn caps(player: &Player, device: &str) -> Value {
    let mut o = player.output.lock().unwrap();
    let rates = o.supported_rates();
    // DSD probing switches an ASIO driver's mode briefly: only while the device is closed
    let dsd = if player.is_open() { None } else { o.supported_dsd_rates() };
    json!({"type": "caps", "device": device, "rates": rates, "dsd_rates": dsd})
}

fn connect(server: &str) -> Result<WebSocket<TcpStream>, String> {
    let addr = server.to_socket_addrs().map_err(|e| e.to_string())?.next().ok_or("no address")?;
    let tcp = TcpStream::connect_timeout(&addr, Duration::from_secs(5)).map_err(|e| e.to_string())?;
    tcp.set_nodelay(true).ok();
    let (ws, _) = tungstenite::client(format!("ws://{server}/ws/agent"), tcp).map_err(|e| e.to_string())?;
    ws.get_ref().set_read_timeout(Some(Duration::from_millis(250))).ok();
    Ok(ws)
}

fn main() {
    let args = parse_args();
    let verbose = std::env::args().any(|a| a == "-v" || a == "--verbose");
    env_logger::Builder::new()
        .filter_level(if verbose { log::LevelFilter::Debug } else { log::LevelFilter::Info })
        .format_timestamp_millis()
        .init();

    let devices = output::list_devices(args.null);
    if args.list {
        for d in &devices { println!("  [{}] {}", d.id, d.name); }
        return;
    }
    let mut cfg = load_config();
    let agent_id = cfg.get("agent_id").and_then(|v| v.as_str()).map(String::from).unwrap_or_else(new_id);
    cfg.insert("agent_id".into(), json!(agent_id));
    if let Some(s) = &args.server { cfg.insert("server".into(), json!(s)); }

    // the device: what was asked for, else the saved choice (by name: ids change), else Windows' default
    let mut device = args.device.clone().or_else(|| cfg.get("device").and_then(|v| v.as_str()).map(String::from));
    if args.device.is_none() {
        if let Some(n) = cfg.get("device_name").and_then(|v| v.as_str()) {
            device = devices.iter().find(|d| d.name == n).map(|d| d.id.clone());
        }
    }
    if let Some(d) = device.clone() {
        if !devices.iter().any(|x| x.id == d) {
            let low = d.to_lowercase();
            device = devices.iter().find(|x| x.name.to_lowercase().contains(&low)).map(|x| x.id.clone());
        }
    }
    let mut device = device.or_else(|| output::default_device(args.null))
        .or_else(|| devices.first().map(|d| d.id.clone())).unwrap_or_else(|| "null".into());
    cfg.insert("device".into(), json!(device));
    cfg.insert("device_name".into(), json!(devices.iter().find(|d| d.id == device).map(|d| d.name.clone())));
    save_config(&cfg);
    let name = args.name.clone().or_else(|| cfg.get("name").and_then(|v| v.as_str()).map(String::from)).unwrap_or_else(hostname);

    let player = Player::new(output::make(args.null, &device));
    { let p = player.clone(); std::thread::spawn(move || p.device_loop()); }

    let mut last_caps = Value::Null;
    let mut lost_since: Option<Instant> = None;
    let mut connected_once = false;
    loop {
        if args.follow_server && connected_once && lost_since.map(|t| t.elapsed().as_secs() > 15).unwrap_or(false) {
            log::info!("Tonearm server stopped; exiting");
            return;
        }
        let saved = if args.discover { None } else { args.server.clone().or_else(|| cfg.get("server").and_then(|v| v.as_str()).map(String::from)) };
        let Some(server) = saved.or_else(discover) else {
            log::info!("looking for a Tonearm server on the network...");
            std::thread::sleep(Duration::from_secs(3));
            continue;
        };
        cfg.insert("server".into(), json!(server));
        let mut ws = match connect(&server) {
            Ok(ws) => ws,
            Err(e) => {
                log::warn!("can't reach Tonearm at {server} ({e}); retrying");
                lost_since.get_or_insert_with(Instant::now);
                if args.server.is_none() { cfg.remove("server"); }
                std::thread::sleep(Duration::from_secs(3));
                continue;
            }
        };
        save_config(&cfg);
        connected_once = true;
        lost_since = None;
        log::info!("connected to {server} as '{name}' (player {VERSION})");
        let hello = json!({"type": "hello", "agent_id": agent_id, "name": name, "version": VERSION,
                           "devices": devices, "device": device, "memory": MEMORY});
        // reconnected mid-track: don't disturb the driver, the last answer still holds
        let now = if player.is_open() && last_caps.get("device") == Some(&json!(device)) { last_caps.clone() } else { caps(&player, &device) };
        last_caps = now.clone();
        let sent = ws.send(Message::Text(hello.to_string()))
            .and_then(|_| ws.send(Message::Text(now.to_string())));
        if sent.is_err() { continue; }

        let (mut session, mut seg, mut fmt): (i64, Option<i64>, Option<Format>) = (0, None, None);
        let mut last_status = Instant::now();
        let err = loop {
            if last_status.elapsed() >= Duration::from_millis(250) {
                last_status = Instant::now();
                if let Err(e) = ws.send(Message::Text(player.status().to_string())) { break e.to_string(); }
            }
            let msg = match ws.read() {
                Ok(m) => m,
                Err(tungstenite::Error::Io(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => continue,
                Err(e) => break e.to_string(),
            };
            match msg {
                Message::Binary(b) => {
                    if let Some(f) = &fmt { player.add(session, seg, f, b); }
                }
                Message::Text(t) => {
                    let Ok(m) = serde_json::from_str::<Value>(&t) else { continue };
                    match m.get("type").and_then(|v| v.as_str()).unwrap_or("") {
                        "flush" => {
                            session = m["session"].as_i64().unwrap_or(0);
                            seg = None;
                            fmt = None;
                            player.flush(session);
                        }
                        "format" => {
                            session = m["session"].as_i64().unwrap_or(session);
                            seg = m["seg"].as_i64();
                            fmt = serde_json::from_value(m["fmt"].clone()).ok();
                        }
                        "eos" => player.end_of_stream(m["session"].as_i64().unwrap_or(-1)),
                        "pause" => player.pause(),
                        "resume" => player.resume(),
                        "select_device" => {
                            if let Some(d) = m["device"].as_str() {
                                device = d.to_string();
                                cfg.insert("device".into(), json!(device));
                                cfg.insert("device_name".into(), json!(devices.iter().find(|x| x.id == device).map(|x| x.name.clone())));
                                save_config(&cfg);
                                player.replace_output(output::make(args.null, &device));
                                let _ = ws.send(Message::Text(json!({"type": "devices", "devices": devices, "device": device}).to_string()));
                                last_caps = caps(&player, &device);
                                let _ = ws.send(Message::Text(last_caps.to_string()));
                            }
                        }
                        _ => {}
                    }
                }
                Message::Close(_) => break "server closed the connection".into(),
                _ => {}
            }
        };
        log::warn!("lost Tonearm at {server} ({err}); reconnecting");
        lost_since.get_or_insert_with(Instant::now);
        // not flushed: what's in memory plays on, and Tonearm picks up from there when it's back
        if args.server.is_none() { cfg.remove("server"); }
        std::thread::sleep(Duration::from_secs(3));
    }
}
