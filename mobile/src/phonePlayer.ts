// This phone as a Tonearm zone: plays through its own headphones, Bluetooth or
// speaker. The server sends the queue as file URLs; the phone's native player
// (ExoPlayer / AVQueuePlayer, via react-native-track-player) plays them and
// pre-loads the next track, and the lock screen and headset buttons control it.
import { Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { getState, setState } from "./store";

let TP: any = null;            // react-native-track-player, native builds only
let ws: WebSocket | null = null;
let retry: ReturnType<typeof setTimeout> | null = null;
let report: ReturnType<typeof setInterval> | null = null;
let ready: Promise<void> | null = null;
let lastIndex = -1;

const KEY_ID = "tonearm.deviceId";
const KEY_ON = "tonearm.phonePlayer";

export const phonePlayerSupported = Platform.OS === "ios" || Platform.OS === "android";

export async function phonePlayerEnabled() {
  return (await AsyncStorage.getItem(KEY_ON).catch(() => null)) !== "0";
}
export async function setPhonePlayerEnabled(on: boolean) {
  await AsyncStorage.setItem(KEY_ON, on ? "1" : "0").catch(() => {});
  if (on) startPhonePlayer(); else stopPhonePlayer();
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
    T.addEventListener(E.RemotePlay, () => T.play());
    T.addEventListener(E.RemotePause, () => T.pause());
    T.addEventListener(E.RemoteStop, () => T.stop());
    T.addEventListener(E.RemoteNext, () => T.skipToNext().catch(() => {}));
    T.addEventListener(E.RemotePrevious, async () => {
      const { position } = await T.getProgress();
      if (position > 3) T.seekTo(0); else T.skipToPrevious().catch(() => T.seekTo(0));
    });
    T.addEventListener(E.RemoteSeek, (e: any) => T.seekTo(e.position));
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
  if (!TP || !ws || ws.readyState !== 1) return;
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
