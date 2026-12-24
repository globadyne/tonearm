// App state shared by every screen, with a tiny subscribe/notify so React
// components re-render when the server pushes changes over the WebSocket.
import AsyncStorage from "@react-native-async-storage/async-storage";
import { useSyncExternalStore } from "react";

export type Zone = {
  id: string; name: string; kind: string; online: boolean; state: string;
  position: number; index: number; queue: number[]; repeat?: boolean; volume: number; muted: boolean;
  now_playing: any | null; signal_path: any | null; error: string | null; details: any;
  native_dsd?: boolean;
};

type State = {
  server: string | null;          // "http://host:8686"
  serverName: string | null;
  connected: boolean;
  zones: Record<string, Zone>;
  zoneId: string | null;
  theme: string;
  peaks: Record<number, number[] | null>;
  libraryVersion: number;         // bumps when a scan finishes
  phoneZoneId: string | null;     // this phone's own zone, when it's offered as a player
};

let state: State = {
  server: null, serverName: null, connected: false, zones: {}, zoneId: null,
  theme: "dark", peaks: {}, libraryVersion: 0, phoneZoneId: null,
};
const listeners = new Set<() => void>();

export const getState = () => state;
export function setState(patch: Partial<State> | ((s: State) => Partial<State>)) {
  const p = typeof patch === "function" ? patch(state) : patch;
  state = { ...state, ...p };
  listeners.forEach((l) => l());
}
export function subscribe(l: () => void) {
  listeners.add(l);
  return () => { listeners.delete(l); };
}
export function useStore<T>(sel: (s: State) => T): T {
  return useSyncExternalStore(
    (l) => { listeners.add(l); return () => listeners.delete(l); },
    () => sel(state),
    () => sel(state),
  );
}
export const currentZone = (s: State = state): Zone | null => (s.zoneId ? s.zones[s.zoneId] || null : null);

const KEYS = { server: "tonearm.server", zone: "tonearm.zone", theme: "tonearm.theme" };

export async function loadSaved() {
  const [server, zoneId, theme] = await Promise.all([
    AsyncStorage.getItem(KEYS.server), AsyncStorage.getItem(KEYS.zone), AsyncStorage.getItem(KEYS.theme),
  ]).catch(() => [null, null, null]);
  setState({ server, zoneId, theme: theme || "dark" });
}
export const saveServer = (s: string | null) => (s ? AsyncStorage.setItem(KEYS.server, s) : AsyncStorage.removeItem(KEYS.server)).catch(() => {});
export const saveZone = (z: string) => AsyncStorage.setItem(KEYS.zone, z).catch(() => {});
export const saveTheme = (t: string) => AsyncStorage.setItem(KEYS.theme, t).catch(() => {});
