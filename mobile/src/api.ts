// Talking to Tonearm Core: REST for actions, a WebSocket for live updates.
import { getState, setState, saveZone, Zone } from "./store";

export class ApiError extends Error {}

export async function api<T = any>(path: string, opts: { method?: string; body?: any } = {}): Promise<T> {
  const base = getState().server;
  if (!base) throw new ApiError("Not connected to a Tonearm server");
  const r = await fetch(base + path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: opts.body ? { "content-type": "application/json" } : undefined,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!r.ok) {
    let msg = `${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new ApiError(msg);
  }
  return r.json();
}

export const artUrl = (albumId: string, size: "s" | "l" = "s", v?: number | string) =>
  `${getState().server}/art/${encodeURIComponent(albumId)}?size=${size}${v ? `&v=${v}` : ""}`;

/** Check that an address is a Tonearm server; returns its name. */
export async function probe(base: string, timeoutMs = 2500): Promise<string | null> {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await fetch(base.replace(/\/$/, "") + "/api/info", { signal: ctl.signal });
    if (!r.ok) return null;
    const j = await r.json();
    return j.tonearm ? j.name || "Tonearm" : null;
  } catch {
    return null;
  } finally {
    clearTimeout(t);
  }
}

export function normaliseAddress(input: string): string {
  let s = input.trim();
  if (!/^https?:\/\//.test(s)) s = "http://" + s;
  if (!/:\d+(\/|$)/.test(s.replace(/^https?:\/\//, ""))) s = s.replace(/\/$/, "") + ":8686";
  return s.replace(/\/$/, "");
}

// ---- zone actions ----
const zid = () => getState().zoneId;

export async function control(action: string, value?: any) {
  const z = zid();
  if (!z) return;
  const zone = await api<Zone>(`/api/zones/${encodeURIComponent(z)}/control`, { body: { action, value } });
  upsertZone(zone);
}
export async function play(body: any) {
  const z = zid();
  if (!z) throw new ApiError("Choose where to play first");
  upsertZone(await api<Zone>(`/api/zones/${encodeURIComponent(z)}/play`, { body }));
}
export async function queueOp(body: any) {
  const z = zid();
  if (!z) throw new ApiError("Choose where to play first");
  upsertZone(await api<Zone>(`/api/zones/${encodeURIComponent(z)}/queue`, { body }));
}
export function selectZone(id: string) {
  setState({ zoneId: id });
  saveZone(id);
}
function upsertZone(z: Zone) {
  if (z && z.id) setState((s) => ({ zones: { ...s.zones, [z.id]: z } }));
}

export async function peaksFor(trackId: number) {
  const have = getState().peaks;
  if (trackId in have) return;
  setState((s) => ({ peaks: { ...s.peaks, [trackId]: null } }));
  try {
    const { peaks } = await api<{ peaks: number[] | null }>(`/api/track/${trackId}/peaks`);
    setState((s) => ({ peaks: { ...s.peaks, [trackId]: peaks || null } }));
    if (!peaks) setTimeout(() => setState((s) => { const p = { ...s.peaks }; delete p[trackId]; return { peaks: p }; }), 5000);
  } catch {
    setState((s) => { const p = { ...s.peaks }; delete p[trackId]; return { peaks: p }; });
  }
}

// ---- live updates ----
let ws: WebSocket | null = null;
let retry: ReturnType<typeof setTimeout> | null = null;
let tick: ReturnType<typeof setInterval> | null = null;

export function connectLive() {
  const base = getState().server;
  if (!base) return;
  disconnectLive();
  const sock = new WebSocket(base.replace(/^http/, "ws") + "/ws");
  ws = sock;
  sock.onopen = () => setState({ connected: true });
  sock.onmessage = (ev) => {
    let m: any;
    try { m = JSON.parse(String(ev.data)); } catch { return; }
    if (m.type === "zones") {
      const zones = Object.fromEntries(m.zones.map((z: Zone) => [z.id, z]));
      setState((s) => {
        let zoneId = s.zoneId;
        if ((!zoneId || !zones[zoneId]) && m.zones.length) {
          // keep the saved choice if it still exists; otherwise the first online zone
          zoneId = (m.zones.find((z: Zone) => z.online) || m.zones[0]).id;
          saveZone(zoneId!);
        }
        return { zones, zoneId };
      });
    } else if (m.type === "zone") {
      upsertZone(m.zone);
    } else if (m.type === "positions") {
      setState((s) => {
        const zones = { ...s.zones };
        for (const [id, p] of Object.entries(m.zones)) if (zones[id]) zones[id] = { ...zones[id], position: p as number };
        return { zones };
      });
    } else if (m.type === "peaks") {
      setState((s) => { const p = { ...s.peaks }; delete p[m.track_id]; return { peaks: p }; });
    } else if (m.type === "library") {
      setState((s) => ({ libraryVersion: s.libraryVersion + 1 }));
    }
  };
  sock.onclose = () => {
    if (ws !== sock) return;
    setState({ connected: false });
    retry = setTimeout(connectLive, 2000);
  };
  sock.onerror = () => {};
  // between server position updates, advance the clock locally
  tick = setInterval(() => {
    const s = getState();
    const z = s.zoneId ? s.zones[s.zoneId] : null;
    if (z && z.state === "playing") setState({ zones: { ...s.zones, [z.id]: { ...z, position: z.position + 0.5 } } });
  }, 500);
}

export function disconnectLive() {
  if (retry) clearTimeout(retry);
  if (tick) clearInterval(tick);
  retry = tick = null;
  const old = ws;
  ws = null;
  try { old?.close(); } catch {}
}
