// This phone as a Tonearm zone: plays through its own headphones, Bluetooth or
// speaker. The server sends the queue as file URLs; the phone's native player
// (ExoPlayer / AVQueuePlayer, via react-native-track-player) plays them and
// pre-loads the next track, and the lock screen and headset buttons control it.
//
// Remote mode: when another zone is selected (the Eversolo, a PC...), the lock
// screen, Control Centre, notification and headset buttons control THAT zone, and
// the phone's volume buttons step its volume. The phone plays near-silent audio
// to hold a media session (iOS and Android only show controls for an app that
// plays), with the remote zone's track, artwork and progress shown on it.
import { Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { currentZone, getState, setState } from "./store";

let TP: any = null;            // react-native-track-player, native builds only
let ws: WebSocket | null = null;
let retry: ReturnType<typeof setTimeout> | null = null;
let report: ReturnType<typeof setInterval> | null = null;
let ready: Promise<void> | null = null;
let lastIndex = -1;

// "phone": this phone is playing its own zone; "remote": controls show another zone
let mode: "phone" | "remote" | null = null;
let remote: { zoneId: string; trackId: number | null; state: string } | null = null;
let volSub: { remove(): void } | null = null;
let volBase = 0.5;
let volIgnoreUntil = 0;

const KEY_ID = "tonearm.deviceId";
const KEY_ON = "tonearm.phonePlayer";
const KEY_REMOTE = "tonearm.lockScreen";

export const phonePlayerSupported = Platform.OS === "ios" || Platform.OS === "android";

export async function phonePlayerEnabled() {
  return (await AsyncStorage.getItem(KEY_ON).catch(() => null)) !== "0";
}
export async function setPhonePlayerEnabled(on: boolean) {
  await AsyncStorage.setItem(KEY_ON, on ? "1" : "0").catch(() => {});
  if (on) startPhonePlayer(); else stopPhonePlayer();
}

/** Lock-screen controls and volume buttons for other zones (on unless turned off). */
export async function lockScreenEnabled() {
  return (await AsyncStorage.getItem(KEY_REMOTE).catch(() => null)) !== "0";
}
export async function setLockScreenEnabled(on: boolean) {
  await AsyncStorage.setItem(KEY_REMOTE, on ? "1" : "0").catch(() => {});
  if (!on && mode === "remote") await leaveRemote(true);
  if (on) syncRemote(currentZone());
}

async function deviceId() {
  let id = await AsyncStorage.getItem(KEY_ID).catch(() => null);
  if (!id) {
    id = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
    await AsyncStorage.setItem(KEY_ID, id).catch(() => {});
  }
  return id;
}

function deviceName() {
  try {
    const Device = require("expo-device");
    return Device.deviceName || Device.modelName || (Platform.OS === "ios" ? "iPhone" : "Android phone");
  } catch {
    return Platform.OS === "ios" ? "iPhone" : "Android phone";
  }
}

/** Set up the native player once. Called from index.ts at launch. */
export function registerPlaybackService() {
  if (!phonePlayerSupported) return;
  try {
    TP = require("react-native-track-player");
  } catch {
    TP = null;
    return;
  }
  TP.default.registerPlaybackService(() => async () => {
    const T = TP.default, E = TP.Event;
    // lock screen, notification, headset and car buttons
    // in remote mode they control the selected zone instead
    T.addEventListener(E.RemotePlay, () => (mode === "remote" ? zoneControl("resume") : T.play()));
    T.addEventListener(E.RemotePause, () => (mode === "remote" ? zoneControl("pause") : T.pause()));
    T.addEventListener(E.RemoteStop, () => (mode === "remote" ? zoneControl("pause") : T.stop()));
    T.addEventListener(E.RemoteNext, () => (mode === "remote" ? zoneControl("next") : T.skipToNext().catch(() => {})));
    T.addEventListener(E.RemotePrevious, async () => {
      if (mode === "remote") return zoneControl("previous");
      const { position } = await T.getProgress();
      if (position > 3) T.seekTo(0); else T.skipToPrevious().catch(() => T.seekTo(0));
    });
    T.addEventListener(E.RemoteSeek, (e: any) => (mode === "remote" ? zoneControl("seek", e.position) : T.seekTo(e.position)));
    T.addEventListener(E.RemoteDuck, (e: any) => {
      // a phone call or another app took the audio: in remote mode that's only our
      // silence, so leave the zone alone; get the session back afterwards
      if (mode === "remote" && !e.paused && remote?.state === "playing") T.play().catch(() => {});
    });
  });
}

async function setup() {
  if (!TP) return;
  if (!ready) {
    ready = (async () => {
      const T = TP.default, C = TP.Capability;
      try {
        await T.setupPlayer({ autoHandleInterruptions: true, minBuffer: 30, maxBuffer: 120 });
      } catch (e: any) {
        if (!String(e?.message || e).includes("already been initialized")) throw e;
      }
      await T.updateOptions({
        capabilities: [C.Play, C.Pause, C.Stop, C.SkipToNext, C.SkipToPrevious, C.SeekTo],
        compactCapabilities: [C.Play, C.Pause, C.SkipToNext],
        progressUpdateEventInterval: 1,
        android: { appKilledPlaybackBehavior: TP.AppKilledPlaybackBehavior.StopPlaybackAndRemoveNotification },
      });
      T.addEventListener(TP.Event.PlaybackActiveTrackChanged, () => sendStatus());
      T.addEventListener(TP.Event.PlaybackState, () => sendStatus());
      T.addEventListener(TP.Event.PlaybackError, (e: any) => sendStatus(e?.message || "Playback error"));
    })();
  }
  return ready;
}

function toItems(tracks: any[]) {
  const base = getState().server;
  return tracks.map((t) => ({
    id: String(t.id),
    url: base + t.url,
    title: t.title,
    artist: t.artist,
    album: t.album,
    duration: t.duration,
    artwork: t.album_id ? `${base}/art/${encodeURIComponent(t.album_id)}?size=l` : undefined,
    contentType: t.url.endsWith(".flac") ? "audio/flac" : undefined,
  }));
}

async function sendStatus(error?: string) {
  if (!TP || !ws || ws.readyState !== 1 || mode === "remote") return;
  const T = TP.default, S = TP.State;
  try {
    const [st, index, prog] = await Promise.all([T.getPlaybackState(), T.getActiveTrackIndex(), T.getProgress()]);
    const s = st?.state;
    const state = s === S.Playing ? "playing" : s === S.Paused || s === S.Ready ? "paused"
      : s === S.Buffering || s === S.Loading ? "buffering" : "stopped";
    if (typeof index === "number") lastIndex = index;
    ws.send(JSON.stringify({ type: "status", state, index: index ?? lastIndex, position: prog?.position ?? 0, error }));
  } catch {}
}

async function handle(m: any) {
  if (!TP) return;
  await setup();
  const T = TP.default;
  switch (m.type) {
    case "load":
      if (mode === "remote") await leaveRemote(false);
      mode = "phone";
      await T.reset();
      await T.add(toItems(m.tracks));
      await T.skip(m.index, m.position || 0);
      if (m.play) await T.play();
      break;
    case "queue": {
      // keep what's playing; replace everything after it
      const cur = (await T.getActiveTrackIndex()) ?? m.index;
      await T.removeUpcomingTracks();
      await T.add(toItems(m.tracks.slice(m.index + 1)));
      if (cur !== m.index) await T.skip(m.index);
      break;
    }
    case "pause": await T.pause(); break;
    case "resume": await T.play(); break;
    case "stop": await T.stop(); break;
    case "seek": await T.seekTo(m.position); break;
    case "skip": await T.skip(m.index, m.position || 0); await T.play(); break;
  }
  sendStatus();
}

export async function startPhonePlayer() {
  if (!phonePlayerSupported || !TP || !(await phonePlayerEnabled())) return;
  const base = getState().server;
  if (!base) return;
  stopPhonePlayer(false);
  const sock = new WebSocket(base.replace(/^http/, "ws") + "/ws/phone");
  ws = sock;
  sock.onopen = async () => {
    sock.send(JSON.stringify({ type: "hello", device_id: await deviceId(), name: deviceName(), platform: Platform.OS }));
    setState({ phoneZoneId: "phone:" + (await deviceId()) });
  };
  sock.onmessage = (ev) => {
    let m: any;
    try { m = JSON.parse(String(ev.data)); } catch { return; }
    handle(m).catch((e) => sendStatus(String(e?.message || e)));
  };
  sock.onclose = () => {
    if (ws !== sock) return;
    retry = setTimeout(startPhonePlayer, 3000);
  };
  sock.onerror = () => {};
  report = setInterval(() => sendStatus(), 2000);
}

export function stopPhonePlayer(stopAudio = true) {
  if (retry) clearTimeout(retry);
  if (report) clearInterval(report);
  retry = report = null;
  const old = ws;
  ws = null;
  try { old?.close(); } catch {}
  if (stopAudio && TP) TP.default.stop().catch(() => {});
}

// ---------------- remote mode ----------------

async function zoneControl(action: string, value?: any) {
  const id = remote?.zoneId;
  const base = getState().server;
  if (!id || !base) return;
  try {
    await fetch(`${base}/api/zones/${encodeURIComponent(id)}/control`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ action, value }),
    });
  } catch {}
}

/** Is this phone playing its own zone right now? Then it keeps the controls. */
async function phoneBusy() {
  if (!TP || mode !== "phone") return false;
  try {
    const st = (await TP.default.getPlaybackState())?.state;
    return st === TP.State.Playing || st === TP.State.Buffering || st === TP.State.Loading;
  } catch {
    return false;
  }
}

function meta(z: any) {
  const t = z.now_playing, base = getState().server;
  return {
    title: t.title, artist: t.artist, album: `${t.album || ""} · on ${z.name}`,
    artwork: t.album_id && base ? `${base}/art/${encodeURIComponent(t.album_id)}?size=l` : undefined,
    // no duration: the lock screen's clock would follow the silence, not the zone
  };
}

let syncing: Promise<void> = Promise.resolve();
/** Follow the selected zone: show it on the lock screen, or step back. */
export function syncRemote(z: any | null) {
  syncing = syncing.then(() => syncRemoteNow(z)).catch(() => {});
  return syncing;
}

async function syncRemoteNow(z: any | null) {
  if (!TP || Platform.OS === "web") return;
  const show = z && z.online && z.now_playing && (z.state === "playing" || z.state === "paused")
    && z.id !== getState().phoneZoneId && await lockScreenEnabled();
  if (!show) {
    if (mode === "remote") await leaveRemote(true);
    return;
  }
  if (mode !== "remote" && await phoneBusy()) return;     // the phone's own music wins
  await setup();
  const T = TP.default;
  const first = mode !== "remote";
  const changed = first || remote!.zoneId !== z.id || remote!.trackId !== z.now_playing.id;
  if (first) {
    mode = "remote";
    await T.reset();
    await T.add([{ id: "remote", url: require("../assets/silence.m4a"), ...meta(z) }]);
    await T.setRepeatMode(TP.RepeatMode.Track);
    await T.setVolume(0);       // silent anyway; never audible
    startVolumeButtons();
  } else if (changed) {
    await T.updateMetadataForTrack(0, meta(z)).catch(() => {});
  }
  remote = { zoneId: z.id, trackId: z.now_playing.id, state: z.state };
  const st = (await T.getPlaybackState())?.state;
  if (z.state === "playing" && st !== TP.State.Playing) await T.play();
  if (z.state === "paused" && st === TP.State.Playing) await T.pause();
}

async function leaveRemote(clear: boolean) {
  stopVolumeButtons();
  mode = null;
  remote = null;
  if (clear && TP) await TP.default.reset().catch(() => {});
}

// ---------------- volume buttons ----------------
// In remote mode the phone's own volume only affects the silence, so a press is
// read as "step the zone's volume", then the phone's volume is put back.

function vm() {
  try { return require("react-native-volume-manager"); } catch { return null; }
}

async function startVolumeButtons() {
  const V = vm();
  if (!V || volSub) return;
  try {
    await V.VolumeManager.showNativeVolumeUI({ enabled: false });
    const cur = await V.VolumeManager.getVolume();
    volBase = Math.min(0.9, Math.max(0.1, typeof cur === "number" ? cur : cur?.volume ?? 0.5));
    await V.VolumeManager.setVolume(volBase, { showUI: false });
    volIgnoreUntil = Date.now() + 400;
  } catch {}
  volSub = V.VolumeManager.addVolumeListener((r: any) => {
    if (mode !== "remote" || Date.now() < volIgnoreUntil) return;
    const v = typeof r === "number" ? r : r?.volume;
    if (typeof v !== "number" || Math.abs(v - volBase) < 0.01) return;
    zoneControl("volume_step", v > volBase ? 1 : -1);
    volIgnoreUntil = Date.now() + 150;
    V.VolumeManager.setVolume(volBase, { showUI: false }).catch(() => {});
  });
}

function stopVolumeButtons() {
  volSub?.remove();
  volSub = null;
  const V = vm();
  V?.VolumeManager.showNativeVolumeUI({ enabled: true }).catch(() => {});
}

