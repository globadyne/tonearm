"use strict";
/* Tonearm web app: library, versions, provenance, zones and transport. */

const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

const S = {
  zones: {}, zoneId: store.get("zone", null), stats: null, media: [],
  peaks: new Map(), verify: {}, lib: store.get("lib", { f: null, sort: "artist" }), nav: 0,
};

async function api(path, opts = {}) {
  // something was edited: pages wait for the server's new copy instead of showing the old one
  if (opts.method && opts.method !== "GET" && !path.startsWith("/api/zones/")) pages.changed();
  const res = await fetch(path, {
    ...opts, headers: { "Content-Type": opts.raw ? "text/plain" : "application/json" },
    body: opts.body === undefined ? undefined : opts.raw ? opts.body : JSON.stringify(opts.body),
  });
  if (!res.ok) {
    const t = await res.text();
    let msg = t;
    try { msg = JSON.parse(t).detail || t; } catch {}
    throw new Error(msg || res.statusText);
  }
  return res.json();
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.classList.add("show");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("show"), 2600);
}

const pl = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const time = (s) => {
  if (s == null || isNaN(s)) return "–";
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${x}` : `${m}:${x}`;
};
const fmtClass = (f) => !f ? "" : f.startsWith("DS") ? "dsd" : /MP3|AAC|Vorbis|Opus/.test(f) ? "lossy" : /16\/(44\.1|48)$/.test(f) ? "" : "hires";
const fmtChip = (f) => f ? `<span class="fmt ${fmtClass(f)}">${esc(f)}</span>` : "";
/* Names are links everywhere: an artist goes to the artist page, an album title to the album. */
const artistHref = (name) => `#/artist/${encodeURIComponent(name || "")}`;
const albumHref = (id) => `#/album/${encodeURIComponent(id)}`;
const artistLink = (name, cls = "lnk") => name ? `<a class="${cls}" href="${artistHref(name)}">${esc(name)}</a>` : "";
const albumLink = (id, title, cls = "lnk") => id ? `<a class="${cls}" href="${albumHref(id)}">${esc(title)}</a>` : esc(title || "");
/* "artist, album" for a track: both clickable (the artist page uses the album artist) */
const trackSub = (t) => `${artistLink(t.album_artist || t.artist)}${t.album ? `, ${albumLink(t.album_id, t.album)}` : ""}`;
const art = (id, size = "s", v = "") => `/art/${encodeURIComponent(id)}?size=${size}${v ? `&v=${v}` : ""}`;
const cover = (a, size = "s", cls = "cover") => a.has_art
  ? `<img class="${cls}" src="${art(a.id || a.album_id, size, a.art_v)}" alt="" loading="lazy">`
  : `<div class="${cls} blank" aria-hidden="true">${esc((a.title || a.album || "?").trim()[0] || "?")}</div>`;
const lineageHTML = (steps) => {
  const s = (steps || []).filter((x) => x && x.medium);
  if (!s.length) return "";
  return `<div class="lineage" aria-label="Lineage">${s.map((x, i) =>
    `${i ? '<span class="arr" aria-hidden="true">→</span>' : ""}<span class="step">${esc(x.medium)}${x.equipment ? `<small>${esc(x.equipment)}</small>` : ""}</span>`).join("")}</div>`;
};

/* ---------------- pages at once ----------------
   Every page is drawn from the last copy this browser has, straight away, while
   the server is asked for a new one; it's drawn again only if something changed. */
const GONE = Symbol("another page was opened meanwhile");
const pages = {
  mem: new Map(), going: new Map(), idb: null,
  store() {
    return this.idb ||= new Promise((ok) => {
      try {
        const q = indexedDB.open("tonearm", 1);
        q.onupgradeneeded = () => q.result.createObjectStore("pages");
        q.onsuccess = () => ok(q.result); q.onerror = () => ok(null); q.onblocked = () => ok(null);
      } catch { ok(null); }
    });
  },
  async read(path) {
    const db = await this.store();
    if (!db) return null;
    const text = await new Promise((ok) => {
      try { const q = db.transaction("pages").objectStore("pages").get(path); q.onsuccess = () => ok(q.result); q.onerror = () => ok(null); } catch { ok(null); }
    });
    if (!text || this.mem.has(path)) return this.mem.get(path) || null;
    try { const hit = { text, data: JSON.parse(text), at: -1e9 }; this.mem.set(path, hit); return hit; } catch { return null; }
  },
  async keep(path, text) {
    const db = await this.store();
    if (!db) return;
    try {
      const st = db.transaction("pages", "readwrite").objectStore("pages");
      st.put(text, path);
      const n = st.count(); n.onsuccess = () => { if (n.result > 600) st.clear(); };
    } catch {}
  },
  ask(path) {
    if (this.going.has(path)) return this.going.get(path);
    const p = (async () => {
      const res = await fetch(path);
      const text = await res.text();
      if (!res.ok) { let msg = text; try { msg = JSON.parse(text).detail || text; } catch {} throw new Error(msg || res.statusText); }
      const old = this.mem.get(path);
      if (old && old.text === text) { old.at = performance.now(); old.changed = false; return old; }
      const hit = { text, data: JSON.parse(text), at: performance.now() };
      this.mem.set(path, hit); this.keep(path, text);
      return hit;
    })().finally(() => this.going.delete(path));
    this.going.set(path, p);
    return p;
  },
  changed() { for (const h of this.mem.values()) h.changed = true; },      // edited here: wait for the new copy
};
/* The data for a page. `again` redraws it if the server's copy turns out to differ. */
async function load(path, again) {
  const seq = S.nav;
  const hit = pages.mem.get(path) || await pages.read(path);
  if (S.nav !== seq) throw GONE;
  if (hit && !hit.changed && performance.now() - hit.at < 2500) return hit.data;
  const ask = pages.ask(path);
  if (!hit || hit.changed) {
    const now = await ask.catch((e) => { if (hit) return hit; throw e; });
    if (S.nav !== seq) throw GONE;
    return now.data;
  }
  ask.then((now) => { if (now !== hit && S.nav === seq && again && !midEdit()) Promise.resolve(again()).catch(() => {}); }).catch(() => {});
  return hit.data;
}
const midEdit = () => !!S.editing || !!view.querySelector("details.menu[open]") || (view.contains(document.activeElement) && document.activeElement.matches("input, textarea, select"));
view.addEventListener("input", (e) => { if (e.target.closest("#prov")) S.editing = true; });
// what you're about to open is fetched as you point at it or press it
const ahead = (e) => {
  const m = e.target.closest?.('a[href^="#/album/"]')?.getAttribute("href").match(/^#\/album\/(.+)$/);
  if (!m) return;
  const path = `/api/album/${m[1]}`, hit = pages.mem.get(path);
  if (!hit) pages.ask(path).catch(() => {});
};
document.addEventListener("pointerover", ahead, { passive: true });
document.addEventListener("pointerdown", ahead, { passive: true });

/* ---------------- colour from the cover ---------------- */
const COL = { map: store.get("colours", {}), wait: new Map() };
function coverColour(id, v) {
  const key = `${id}|${v || ""}`;
  if (COL.map[key]) return COL.map[key];
  if (!COL.wait.has(key)) COL.wait.set(key, new Promise((ok) => {
    const im = new Image();
    im.onerror = () => ok(null);
    im.onload = () => { try { const c = document.createElement("canvas"), n = 32; c.width = c.height = n; const x = c.getContext("2d", { willReadFrequently: true });
      x.drawImage(im, 0, 0, n, n); const got = mainHue(x.getImageData(0, 0, n, n).data);
      if (Object.keys(COL.map).length > 4000) COL.map = {};
      COL.map[key] = got; store.set("colours", COL.map); ok(got); } catch { ok(null); } };
    im.src = art(id, "s", v);
  }));
  return COL.wait.get(key);
}
/* The hue most of the colour in a picture has, and how colourful it is, in OKLCH.
   Skin, paper and print yellows count for less than a real colour does. */
function mainHue(px) {
  const lin = (c) => (c /= 255) <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  const bins = Array.from({ length: 24 }, () => [0, 0, 0]);
  let n = 0;
  for (let i = 0; i < px.length; i += 4) {
    const r = lin(px[i]), g = lin(px[i + 1]), b = lin(px[i + 2]);
    const l = Math.cbrt(.4122 * r + .5363 * g + .0815 * b), m = Math.cbrt(.2119 * r + .6807 * g + .1074 * b), s = Math.cbrt(.0883 * r + .2817 * g + .63 * b);
    const A = 1.978 * l - 2.4286 * m + .4506 * s, B = .026 * l + .7828 * m - .8087 * s, C = Math.hypot(A, B);
    n++;
    if (C < .02) continue;
    const bin = bins[Math.floor(((Math.atan2(B, A) / Math.PI * 180 + 360) % 360) / 15) % 24];
    bin[0] += A; bin[1] += B; bin[2] += C;
  }
  let best = 0, top = -1;
  for (let i = 0; i < 24; i++) { const w = bins[i][2] + .5 * (bins[(i + 1) % 24][2] + bins[(i + 23) % 24][2]); if (w > best) { best = w; top = i; } }
  if (top < 0) return [80, .004];
  const [A, B] = [bins[top][0] + bins[(top + 1) % 24][0] + bins[(top + 23) % 24][0], bins[top][1] + bins[(top + 1) % 24][1] + bins[(top + 23) % 24][1]];
  return [Math.round((Math.atan2(B, A) / Math.PI * 180 + 360) % 360), +Math.min(.05, .004 + 1.1 * best / n).toFixed(4)];
}
/* Give an element (a page, a band, the player bar) its cover's colour; null takes it away */
function tint(el, id, v) {
  const key = id ? `${id}|${v || ""}` : "";
  if (el.dataset.tint === key) return;
  el.dataset.tint = key;
  const put = (c) => {
    if (el.dataset.tint !== key) return;
    el.classList.toggle("tint", !!c);
    if (c) { el.style.setProperty("--ch", c[0]); el.style.setProperty("--cc", c[1]); }
    if (el === document.body) themeColour();
  };
  if (!id) return put(null);
  const c = coverColour(id, v);
  c instanceof Promise ? c.then(put) : put(c);
}
function themeColour() {
  document.querySelector('meta[name="theme-color"]').setAttribute("content", getComputedStyle(document.body).backgroundColor);
}

/* ---------------- naming versions ---------------- */
const MEDIUM = { Vinyl: "LP", "Reel-to-reel": "Tape", "DVD-Audio": "DVD-A", Digital: "Download", Shellac: "78" };
const FILTER = { "Reel-to-reel": "Tape", Digital: "Download" };
const quality = (f) => (f || "").replace(/^(FLAC|ALAC|WAV|AIFF|PCM|APE|WavPack|WV) /i, "");
const medium = (v) => MEDIUM[v.medium] || v.medium || quality(v.best_format) || "File";
const verName = (v) => [medium(v), v.vyear].filter(Boolean).join(" ");
const verArt = (v) => ({ id: v.id, has_art: v.has_art, art_v: v.art_v, title: v.title });
const bestFirst = (vs, ok) => [...vs].sort((a, b) => (ok ? ok(b) - ok(a) : 0) || (b.preferred || 0) - (a.preferred || 0));

/* ---------------- zones & transport ---------------- */
const zone = () => S.zones[S.zoneId] || null;

function zoneIcon(kind) { return kind === "airplay" ? "i-tv" : kind === "agent" ? "i-pc" : kind === "phone" ? "i-phone" : "i-speaker"; }

function renderZoneButton() {
  const z = zone();
  $("#zone-name").textContent = z ? z.name : Object.keys(S.zones).length ? "Choose zone" : "No zones";
  $("#zone-btn use").setAttribute("href", "#" + zoneIcon(z?.kind));
}

function openZones(reason) {
  const zs = Object.values(S.zones);
  const sheet = $("#sheet");
  sheet.innerHTML = `<h2 style="margin-top:0">Play to</h2>
    ${reason ? `<p class="muted">${esc(reason)}</p>` : ""}
    ${zs.length ? zs.map((z) => `
      <button class="zone" role="radio" aria-checked="${z.id === S.zoneId}" data-zone="${esc(z.id)}">
        <svg class="icon"><use href="#${zoneIcon(z.kind)}"/></svg>
        <span>${esc(z.name)}<small>${zoneSubtitle(z)}</small></span>
        <span class="faint small zone-np">${z.now_playing && z.state !== "stopped" ? `${z.state === "playing" ? "▶" : "❚❚"} ${esc(z.now_playing.title)}` : ""}</span>
      </button>`).join("")
    : `<div class="empty" style="padding:12px 0"><p>Zones appear here automatically: DLNA renderers like the Eversolo and Apple TVs are found on your network, and Windows PCs show up once Tonearm Agent is running on them.</p></div>`}
    <div id="zone-extra"></div>
    <p style="margin:14px 0 0"><a href="#/zones" class="link-btn" id="all-zones">See what's playing everywhere</a></p>`;
  $("#all-zones").onclick = () => closeZones();
  const z = zone();
  if (z && z.kind === "agent" && z.details?.devices?.length) {
    $("#zone-extra").innerHTML = `<label class="field" style="margin-top:12px">Output device on ${esc(z.name)}
      <select id="agent-dev">${z.details.devices.map((d) => `<option value="${esc(d.id)}" ${d.id === z.details.device ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select></label>`;
    $("#agent-dev").onchange = (e) => control("device", e.target.value);
  }
  if (z && z.volume != null && z.volume >= 0) {
    $("#zone-extra").insertAdjacentHTML("beforeend", `<div class="field" style="margin-top:14px">Volume on ${esc(z.name)}<div class="volbox" id="sheet-vol"></div></div>`);
    renderVolume($("#sheet-vol"), z);
  }
  sheet.querySelectorAll("[data-zone]").forEach((b) => b.onclick = () => {
    S.zoneId = b.dataset.zone; store.set("zone", S.zoneId);
    renderZoneButton(); renderTransport(); closeZones(); route();
  });
  $("#sheet-bg").classList.add("open"); sheet.classList.add("open");
  (sheet.querySelector('[aria-checked="true"]') || sheet.querySelector("button"))?.focus();
}
function closeZones() { $("#sheet-bg").classList.remove("open"); $("#sheet").classList.remove("open", "wide"); }
$("#sheet-bg").onclick = closeZones;
$("#zone-btn").onclick = () => openZones();
$("#t-zone").onclick = (e) => { e.stopPropagation(); zone() ? openZonePanel() : openZones(); };
// on a phone the whole bar opens Now Playing
$("#transport").addEventListener("click", (e) => {
  if (e.target.closest("button, canvas") || !matchMedia("(max-width: 899px)").matches) return;
  e.preventDefault(); location.hash = "#/now";
}, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeZones(); });

function zoneSubtitle(z) {
  const parts = [];
  if (z.power?.state === "waking") return `<span class="off">Turning on…</span>`;
  if (!z.online) return `<span class="off">${z.power?.can_on ? "Off: press play to turn it on" : "Offline"}</span>`;
  if (z.error) return `<span class="off">${esc(z.error)}</span>`;
  if (z.kind === "upnp") parts.push(z.details?.model || "DLNA renderer", z.native_dsd ? "native DSD" : "PCM only", z.details?.gapless === false ? "gaps between tracks" : "gapless");
  if (z.kind === "airplay") parts.push("AirPlay, up to 16/44.1");
  if (z.kind === "phone") parts.push("Phone app, headphones or Bluetooth");
  if (z.kind === "agent") {
    const d = z.details?.dsd_rates;
    parts.push("Tonearm Agent", d?.length ? `bit-perfect, native DSD up to DSD${Math.round(Math.max(...d) / 44100)}` : "bit-perfect, DSD via DoP");
  }
  if (z.details?.external) parts.push("in use by another app");
  return esc(parts.join(", "));
}

async function needZone() {
  if (zone()) return true;
  openZones("Choose where to play first.");
  return false;
}

async function play(body) {
  if (!(await needZone())) return;
  try { await api(`/api/zones/${encodeURIComponent(S.zoneId)}/play`, { method: "POST", body }); }
  catch (e) { toast(`Couldn't start playback: ${e.message}`); }
}
async function control(action, value) {
  if (!zone()) return;
  try { await api(`/api/zones/${encodeURIComponent(S.zoneId)}/control`, { method: "POST", body: { action, value } }); }
  catch (e) { toast(e.message); }
}
async function zoneControl(id, action, value) {
  try { await api(`/api/zones/${encodeURIComponent(id)}/control`, { method: "POST", body: { action, value } }); }
  catch (e) { toast(e.message); }
}
async function queueOp(body) {
  if (!(await needZone())) return;
  await api(`/api/zones/${encodeURIComponent(S.zoneId)}/queue`, { method: "POST", body });
}

$("#b-play").onclick = () => control("toggle");
$("#b-prev").onclick = () => control("previous");
$("#b-next").onclick = () => control("next");

async function peaksFor(trackId) {
  if (!trackId) return null;
  if (S.peaks.has(trackId)) return S.peaks.get(trackId);
  S.peaks.set(trackId, null);
  try {
    const { peaks } = await api(`/api/track/${trackId}/peaks`);
    if (peaks) S.peaks.set(trackId, peaks); else S.peaks.delete(trackId);
    return peaks;
  } catch { S.peaks.delete(trackId); return null; }
}

/* The waveform is the scrubber: played part in amber, the rest muted. */
function drawWave(canvas, peaks, progress) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const bar = h > 60 ? 3 : 2, gap = 1, n = Math.floor(w / (bar + gap));
  const css = getComputedStyle(canvas), played = css.borderTopColor, rest = css.color;     // resolved, whatever the page's tint
  const mid = h / 2;
  for (let i = 0; i < n; i++) {
    let v = 0.06;
    if (peaks && peaks.length) {
      const a = Math.floor((i / n) * peaks.length), b = Math.max(a + 1, Math.floor(((i + 1) / n) * peaks.length));
      let m = 0; for (let j = a; j < b; j++) m = Math.max(m, peaks[j]);
      v = Math.max(0.04, m / 255);
    }
    const bh = Math.max(1, v * (h - 2));
    ctx.fillStyle = (i + 0.5) / n <= progress ? played : rest;
    ctx.fillRect(i * (bar + gap), mid - bh / 2, bar, bh);
  }
}

function bindScrub(canvas, getDur) {
  const seek = (clientX) => {
    const r = canvas.getBoundingClientRect(), d = getDur();
    if (!d || !zone()) return;
    control("seek", Math.max(0, Math.min(1, (clientX - r.left) / r.width)) * d);
  };
  canvas.addEventListener("pointerup", (e) => seek(e.clientX));
  canvas.addEventListener("keydown", (e) => {
    const z = zone(); if (!z) return;
    if (e.key === "ArrowRight") control("seek", z.position + 10);
    if (e.key === "ArrowLeft") control("seek", Math.max(0, z.position - 10));
  });
}
bindScrub($("#t-wave"), () => zone()?.now_playing?.duration);

let lastWaveTrack = null;
async function renderTransport() {
  const z = zone(), t = z?.now_playing;
  // title opens the album, the artist opens the artist page
  $("#t-title").innerHTML = t ? albumLink(t.album_id, t.title) : z ? "Nothing playing" : "No zone selected";
  const sub = (v) => { $("#t-artist").innerHTML = t ? `${albumLink(t.album_id, v?.work_title || t.album)}${v ? `, ${esc(albumVer(v))}` : ""}` : z ? esc(z.name) : "Choose one with the speaker button"; };
  const known = t && pages.mem.get(`/api/album/${encodeURIComponent(t.album_id)}`)?.data;
  sub(known);
  if (S.playingAlbum !== (t?.album_id || null)) { S.playingAlbum = t?.album_id || null; markPlaying(); }
  if (known || !t) tint($("#transport"), known?.has_art ? known.id : null, known?.art_v);
  if (t && !known) playingVersion(t).then((v) => { if (v && zone()?.now_playing?.id === t.id) renderTransport(); });
  // problems at the endpoint (device refused a format, player not responding) show here
  $("#t-artist").classList.toggle("t-error", !!z?.error);
  if (z?.error) $("#t-artist").textContent = z.error;
  const img = $("#t-art");
  if (t?.album_id) { img.src = art(t.album_id); img.style.visibility = ""; img.onerror = () => img.style.visibility = "hidden"; }
  else img.removeAttribute("src");
  const playing = z?.state === "playing" || z?.state === "buffering";
  $("#b-play use").setAttribute("href", playing ? "#i-pause" : "#i-play");
  $("#b-play").setAttribute("aria-label", playing ? "Pause" : "Play");
  $("#b-play").classList.toggle("playing", playing);
  const npPlay = $("#np-play");
  if (npPlay) { npPlay.querySelector("use").setAttribute("href", playing ? "#i-pause" : "#i-play"); npPlay.setAttribute("aria-label", playing ? "Pause" : "Play"); }
  const sp = z?.signal_path;
  $("#t-q").className = `t-q ${sp?.quality === "bit-perfect" ? "q-bp" : sp?.quality === "converted" ? "q-conv" : ""}`;
  $("#t-q").innerHTML = sp ? `<span class="lamp ${esc(sp.quality)}"></span>${esc(pathLabel(sp))}` : "";
  renderChips(z);
  renderPosition();
  if (t && t.id !== lastWaveTrack) { lastWaveTrack = t.id; await peaksFor(t.id); renderPosition(); }
}
const pathLabel = (sp) => qualityLabel(sp?.quality) + (sp?.verified && sp.quality === "bit-perfect" ? ", verified" : "");
const qualityLabel = (q) => ({ "bit-perfect": "Bit-perfect", lossless: "Lossless", converted: "Converted", upsampled: "Upsampled", eq: "EQ", compare: "Comparing" }[q] || "");

/* ---------- the bar's zone and volume, and the zone panel ---------- */
function volShort(v) {
  if (!v || v.value == null) return "";
  return v.unit === "dB" ? (Math.round(v.value * 10) / 10).toFixed(Math.abs(v.step) < 1 ? 1 : 0) : String(Math.round(v.value));
}
function renderChips(z) {
  $("#t-zone-name").textContent = zoneLine(z);
  $("#t-zone").title = z ? "Volume, zone, sleep timer and DSP" : "Choose a zone";
  if (!$("#zpanel").hidden) renderZonePanel(true);
}

let zpanelTab = "vol";
async function renderZonePanel(update) {
  const el = $("#zpanel"), z = zone();
  if (!z) { closeZonePanel(); return; }
  const v = z.vol, p = z.power || {};
  const id = encodeURIComponent(z.id);
  const sp = z.signal_path || {};
  const dspOn = ["upsampled", "eq"].includes(sp.quality);
  const canDsp = z.kind === "agent" || z.kind === "upnp";
  const actions = `<div class="zp-actions" role="toolbar" aria-label="${esc(z.name)}">
      ${p.can_off || p.can_on ? `<button class="zp-act ${z.online ? "lit" : ""}" data-zp="power" title="${z.online ? "Turn off (two taps)" : "Turn on"}" aria-label="${z.online ? "Turn off" : "Turn on"} ${esc(z.name)}"><svg class="icon"><use href="#i-power"/></svg></button>` : ""}
      <button class="zp-act ${zpanelTab === "sleep" ? "sel" : ""} ${S.sleep?.active ? "lit" : ""}" data-zp="sleep" title="Sleep timer" aria-label="Sleep timer"><svg class="icon"><use href="#i-moon"/></svg></button>
      ${canDsp ? `<button class="zp-act zp-dsp ${zpanelTab === "dsp" ? "sel" : ""} ${dspOn ? "lit" : ""}" data-zp="dsp" title="DSP: upsampling and EQ" aria-label="DSP">DSP</button>` : ""}
      <button class="zp-act ${zpanelTab === "transfer" ? "sel" : ""}" data-zp="transfer" title="Transfer to another zone" aria-label="Transfer to another zone"><svg class="icon"><use href="#i-transfer"/></svg></button>
      <a class="zp-act" href="#/settings" data-zp="settings" title="Zone settings" aria-label="Zone settings"><svg class="icon"><use href="#i-gear"/></svg></a>
    </div>`;
  let body = "";
  if (zpanelTab === "vol") {
    body = v ? `<div class="zp-vol">
        <button class="zp-mute ${z.muted ? "on" : ""}" data-zp="mute" aria-pressed="${!!z.muted}" aria-label="Mute"><svg class="icon"><use href="#i-vol"/></svg><span>${z.muted ? "Muted" : esc(volShort(v))}</span></button>
        <div class="zp-slider"><input type="range" min="${v.min}" max="${v.max}" step="${v.step}" value="${v.value ?? v.min}" aria-label="Volume on ${esc(z.name)}">
          <div class="zp-range faint small"><span>${esc(volShort({ ...v, value: v.min }))}</span><span>${v.limit != null ? `limit ${esc(volShort({ ...v, value: v.max }))}` : esc(volShort({ ...v, value: v.max }))}</span></div></div>
        <button class="zp-step" data-zp="down" aria-label="Volume down one step (${esc(String(v.step))} ${esc(v.unit || "")})"><svg class="icon"><use href="#i-minus"/></svg></button>
        <button class="zp-step" data-zp="up" aria-label="Volume up one step"><svg class="icon"><use href="#i-plus"/></svg></button>
      </div>` : `<p class="faint small zp-note">${z.kind === "agent" ? "Volume is set on the DAC itself (bit-perfect)." : z.kind === "phone" ? "Use the phone's volume buttons." : "This zone has no volume control."}</p>`;
  } else if (zpanelTab === "sleep") {
    const sl = S.sleep || {};
    body = `<div class="zp-sleep">${sl.active ? `<p class="small">${sl.end_of_track ? "Stops at the end of this track." : `Stops in ${Math.max(1, Math.round((sl.left || 0) / 60))} min.`}</p>` : `<p class="faint small">Stop playing on ${esc(z.name)} after:</p>`}
      <div class="zp-chips">${[15, 30, 45, 60, 90].map((m) => `<button class="chip" data-sleep="${m}">${m} min</button>`).join("")}
        <button class="chip" data-sleep="track">End of track</button>${sl.active ? `<button class="chip" data-sleep="off">Cancel timer</button>` : ""}</div></div>`;
  } else if (zpanelTab === "dsp") {
    const [d, e] = await Promise.all([api(`/api/zones/${id}/dsp`).catch(() => null), api(`/api/zones/${id}/eq`).catch(() => null)]);
    const rates = z.kind === "upnp" ? (z.native_dsd ? ["DSD64", "DSD128", "DSD256", "DSD512"] : []) : (z.details?.dsd_rates || []).map((r) => `DSD${Math.round(r / 44100)}`);
    body = `<div class="zp-dsp">
      ${d && rates.length ? `<label class="check"><input type="checkbox" data-dsp="enabled" ${d.enabled ? "checked" : ""}> Upsample to DSD</label>
        <select data-dsp="dsd" aria-label="DSD rate" ${d.enabled ? "" : "disabled"}>${rates.map((r) => `<option ${r === d.dsd ? "selected" : ""}>${r}</option>`).join("")}</select>` : `<p class="faint small">Upsampling: ${z.kind === "upnp" ? "this streamer doesn't play DSD" : "needs a DAC with native DSD (ASIO)"}.</p>`}
      ${e?.supported && e.available ? `<label class="check"><input type="checkbox" data-eq="enabled" ${e.settings.enabled ? "checked" : ""} ${e.settings.bands.length || e.settings.convolution ? "" : "disabled"}> EQ${e.settings.bands.length || e.settings.convolution ? ` <span class="faint small">(${[e.settings.bands.filter((b) => b.on).length ? `${e.settings.bands.filter((b) => b.on).length} bands` : "", e.settings.convolution ? "room correction" : ""].filter(Boolean).join(", ")})</span>` : ` <span class="faint small">(none set up yet)</span>`}</label>` : ""}
      <a class="small" href="#/settings">Filters, modulators and EQ bands in Settings</a></div>`;
  } else if (zpanelTab === "transfer") {
    const others = Object.values(S.zones).filter((x) => x.id !== z.id && (x.online || x.power?.can_on));
    body = z.queue?.length ? `<div class="zp-transfer"><p class="faint small">Move what's playing on ${esc(z.name)}, from the same spot, to:</p>
      ${others.length ? others.map((x) => `<button class="zp-zone" data-xfer="${esc(x.id)}"><svg class="icon"><use href="#${zoneIcon(x.kind)}"/></svg>${esc(x.name)}${x.online ? "" : ` <span class="faint small">(off: turns it on)</span>`}</button>`).join("") : `<p class="faint small">No other zones right now.</p>`}</div>`
      : `<p class="faint small zp-note">Nothing queued on ${esc(z.name)} to transfer.</p>`;
  }
  const keepFocus = update && el.contains(document.activeElement) && document.activeElement.type === "range";
  if (keepFocus) {           // don't rebuild under a dragging thumb; just refresh the number
    el.querySelector(".zp-mute span").textContent = z.muted ? "Muted" : volShort(v);
    return;
  }
  el.innerHTML = `<div class="zp-head"><svg class="icon"><use href="#${zoneIcon(z.kind)}"/></svg><b>${esc(z.name)}</b>
      <span class="faint small">${esc(z.details?.model || "")}</span>${powerLabel(z) ? `<span class="faint small">· ${esc(powerLabel(z))}</span>` : ""}
      <button class="link-btn" data-zp="zones" style="margin-left:auto;min-height:32px">Change zone</button></div>${actions}<div class="zp-body">${body}</div>`;
  bindZonePanel(el, z);
}

function bindZonePanel(el, z) {
  const id = encodeURIComponent(z.id);
  el.querySelectorAll("[data-zp]").forEach((b) => b.onclick = async (e) => {
    const a = b.dataset.zp;
    if (a === "settings") { closeZonePanel(); return; }
    if (a === "zones") { closeZonePanel(); openZones(); return; }
    if (a === "up" || a === "down") { zoneControl(z.id, "volume_step", a === "up" ? 1 : -1); return; }
    if (a === "mute") { zoneControl(z.id, "mute", !z.muted); return; }
    if (a === "power") {
      if (z.online && !b.classList.contains("armed")) {
        b.classList.add("armed"); toast(`Tap power again to turn off ${z.name}`);
        setTimeout(() => b.classList.remove("armed"), 4000); return;
      }
      await zonePower(z.id, z.online ? "off" : "on"); renderZonePanel(); return;
    }
    if (a === "sleep") S.sleep = await api(`/api/zones/${id}/sleep`).catch(() => null);
    zpanelTab = zpanelTab === a ? "vol" : a;
    renderZonePanel();
  });
  const range = el.querySelector(".zp-slider input");
  if (range) {
    let t;
    range.oninput = () => {
      el.querySelector(".zp-mute span").textContent = volShort({ ...z.vol, value: +range.value });
      clearTimeout(t); t = setTimeout(() => zoneControl(z.id, "volume_display", +range.value), 150);
    };
    range.onchange = () => zoneControl(z.id, "volume_display", +range.value);
  }
  el.querySelectorAll("[data-sleep]").forEach((b) => b.onclick = async () => {
    const v = b.dataset.sleep;
    S.sleep = await api(`/api/zones/${id}/sleep`, { method: "POST", body: v === "off" ? {} : v === "track" ? { end_of_track: true } : { minutes: +v } });
    toast(v === "off" ? "Sleep timer cancelled" : v === "track" ? `${z.name} stops after this track` : `${z.name} stops in ${v} min`);
    renderZonePanel();
  });
  el.querySelectorAll("[data-dsp]").forEach((c) => c.onchange = async () => {
    const body = c.dataset.dsp === "enabled" ? { enabled: c.checked } : { dsd: c.value, enabled: true };
    try { await api(`/api/zones/${id}/dsp`, { method: "PUT", body }); toast(body.enabled === false ? "Upsampling off" : `Upsampling to ${body.dsd || "DSD"}`); }
    catch (err) { toast(err.message); }
    renderZonePanel();
  });
  el.querySelectorAll("[data-eq]").forEach((c) => c.onchange = async () => {
    try { await api(`/api/zones/${id}/eq`, { method: "PUT", body: { enabled: c.checked } }); toast(c.checked ? "EQ on" : "EQ off"); }
    catch (err) { toast(err.message); }
    renderZonePanel();
  });
  el.querySelectorAll("[data-xfer]").forEach((b) => b.onclick = async () => {
    try {
      const r = await api(`/api/zones/${id}/transfer`, { method: "POST", body: { to: b.dataset.xfer } });
      S.zoneId = r.to.id; store.set("zone", S.zoneId); S.zones[r.to.id] = r.to;
      toast(`Moved to ${r.to.name}`); zpanelTab = "vol"; renderZoneButton(); renderTransport();
    } catch (err) { toast(err.message); }
  });
}
function openZonePanel() {
  const el = $("#zpanel");
  if (!el.hidden) { closeZonePanel(); return; }
  zpanelTab = "vol";
  el.hidden = false;
  renderZonePanel();
  setTimeout(() => el.querySelector(".zp-slider input, .zp-act")?.focus(), 30);
}
function closeZonePanel() { $("#zpanel").hidden = true; }
document.addEventListener("click", (e) => {
  const el = $("#zpanel");
  // composedPath: the button clicked may have been redrawn (detached) by then
  const path = e.composedPath();
  if (el && !el.hidden && !path.includes(el) && !path.some((n) => n.id === "t-zone" || n.dataset?.zpOpen != null)) closeZonePanel();
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeZonePanel(); });

function renderPosition() {
  const z = zone(), t = z?.now_playing;
  const pos = z ? z.position : 0, dur = t?.duration || 0;
  $("#t-pos").textContent = time(pos);
  $("#t-dur").textContent = time(dur);
  const c = $("#t-wave");
  c.setAttribute("aria-valuenow", Math.round(pos)); c.setAttribute("aria-valuemax", Math.round(dur));
  drawWave(c, t ? S.peaks.get(t.id) : null, dur ? pos / dur : 0);
  const big = $("#np-wave");
  if (big) drawWave(big, t ? S.peaks.get(t.id) : null, dur ? pos / dur : 0);
  const npPos = $("#np-pos"); if (npPos) { npPos.textContent = time(pos); $("#np-dur").textContent = time(dur); }
}
// smooth local clock between server position updates
setInterval(() => {
  const z = zone();
  if (z && z.state === "playing") { z.position += 0.25; renderPosition(); }
}, 250);
window.addEventListener("resize", renderPosition);

/* Volume: shown only for zones that can control it (DLNA renderers like the
   Eversolo, AirPlay). Agent zones are bit-perfect, so volume stays on the DAC. */
let volDragging = false;
/* Volume in the device's own terms (dB on the Eversolo when it offers or is
   calibrated for it), capped by the zone's safety limit. */
const volText = (v, val) => val == null ? "" : v.unit === "dB" ? `${val > 0 ? "+" : ""}${(+val).toFixed(v.step < 1 ? 1 : 0)} dB` : `${Math.round(val)}`;
function renderVolume(box, z) {
  if (!box) return;
  const v = z?.vol;
  if (!z || !v) {
    box.innerHTML = z && z.kind === "agent" ? `<span class="faint small">Volume on your DAC</span>`
      : z && z.kind === "phone" ? `<span class="faint small">Volume on the phone</span>` : "";
    box.dataset.zone = "";
    return;
  }
  const key = `${z.id}|${v.min}|${v.max}|${v.step}|${v.unit}`;
  if (box.dataset.zone !== key || !box.firstChild) {
    box.dataset.zone = key;
    box.innerHTML = `<button class="mute" aria-label="Mute" aria-pressed="false"><svg class="icon"><use href="#i-vol"/></svg></button>
      <input type="range" class="vol" min="${v.min}" max="${v.max}" step="${v.step}" aria-label="Volume on ${esc(z.name)}"><span class="vol-n"></span>`;
    const range = box.querySelector("input");
    let t;
    range.addEventListener("pointerdown", () => volDragging = true);
    range.addEventListener("input", () => {
      box.querySelector(".vol-n").textContent = volText(v, +range.value);
      clearTimeout(t); t = setTimeout(() => zoneControl(z.id, "volume_display", +range.value), 150);
    });
    range.addEventListener("change", () => { volDragging = false; zoneControl(z.id, "volume_display", +range.value); });
    range.addEventListener("keydown", (e) => {         // arrow keys: one device step
      if (["ArrowUp", "ArrowRight", "ArrowDown", "ArrowLeft"].includes(e.key)) {
        e.preventDefault(); zoneControl(z.id, "volume_step", e.key === "ArrowUp" || e.key === "ArrowRight" ? 1 : -1);
      }
    });
    box.querySelector(".mute").onclick = () => zoneControl(z.id, "mute", !S.zones[z.id]?.muted);
  }
  const range = box.querySelector("input");
  if (!volDragging && v.value != null) range.value = v.value;
  box.querySelector(".vol-n").textContent = z.muted ? "Muted" : volText(v, v.value);
  box.title = v.limit != null ? `Safety limit ${volText(v, v.limit)}` : "";
  box.classList.toggle("limited", v.limit != null);
  const m = box.querySelector(".mute");
  m.setAttribute("aria-pressed", z.muted ? "true" : "false");
  m.querySelector("use").setAttribute("href", z.muted ? "#i-mute" : "#i-vol");
  box.classList.toggle("is-muted", !!z.muted);
  if (z.vol_note && z.vol_note !== box.dataset.note) { box.dataset.note = z.vol_note; toast(z.vol_note); }
  if (!z.vol_note) box.dataset.note = "";
}

/* Settings → Zones → Volume: dB display, the device's step size, safety limits */
async function renderVolumePanel(el, z) {
  if (!z) return;
  const r = await api(`/api/zones/${encodeURIComponent(z.id)}/volume`);
  const st = r.settings, sc = r.scale || {};
  const unit = sc.unit || "";
  const num = (name, val, attrs = "") => `<input type="number" name="${name}" value="${val ?? ""}" ${attrs} style="width:7.5em">`;
  el.innerHTML = `<details class="drawer vol-panel" ${st.limit != null ? "" : ""}>
    <summary><span class="d-title">Volume</span><span class="d-sum">${esc(sc.mode === "native_db" ? "dB, from the device" : sc.mode === "calibrated" ? "dB, calibrated" : "0–100")}${st.limit != null ? ` · limit ${esc(volText(sc, st.limit))}` : " · no safety limit"}</span></summary>
    <form class="dsp-form">
      <label class="field">Show volume as<select name="display">
        <option value="auto" ${st.display === "auto" ? "selected" : ""}>Automatic${r.native_db ? " (dB, the device reports it)" : " (0–100)"}</option>
        <option value="db" ${st.display === "db" ? "selected" : ""}>dB, like the device's display</option>
        <option value="number" ${st.display === "number" ? "selected" : ""}>0–100</option></select></label>
      ${sc.mode === "calibrated" ? `<p class="faint small">This renderer only takes 0–100 over DLNA. Tell Tonearm what those mean on its display: set the volume to 0 and to 100 here and read the dB on the device.</p>
        <div class="two"><label class="field">0 is (dB)${num("db_min", st.db_min, 'step="0.5"')}</label><label class="field">100 is (dB)${num("db_max", st.db_max, 'step="0.5"')}</label></div>` : ""}
      ${sc.mode !== "number" ? `<label class="field">Step size on the device (dB)<select name="db_step">${[0.5, 1, 2].map((x) => `<option value="${x}" ${+st.db_step === x ? "selected" : ""}>${x} dB</option>`).join("")}</select></label>` : ""}
      <h3 style="margin:10px 0 0;font-size:16px">Safety limits</h3>
      <div class="two">
        <label class="field">Never louder than ${unit ? "(dB)" : "(0–100)"}${num("limit", st.limit, `step="${sc.step || 1}"`)}</label>
        <label class="field">Start playback no louder than${num("start_max", st.start_max, `step="${sc.step || 1}"`)}</label>
      </div>
      <label class="field">Largest single increase ${unit ? "(dB)" : ""}${num("max_raise", st.max_raise, `step="${sc.step || 1}" min="0"`)}</label>
      <label class="check"><input type="checkbox" name="enforce" ${st.enforce ? "checked" : ""}> If it's turned up past the limit on the device itself, turn it back down</label>
      <p class="faint small">Limits apply to every app and phone. Leave a field empty for no limit.</p>
    </form></details>`;
  const form = el.querySelector("form");
  form.onchange = async (e) => {
    const f = form, val = (n) => f[n] && f[n].value !== "" ? +f[n].value : null;
    const body = { display: f.display.value, enforce: f.enforce.checked, limit: val("limit"), start_max: val("start_max"), max_raise: val("max_raise") };
    if (f.db_min) { body.db_min = val("db_min"); body.db_max = val("db_max"); }
    if (f.db_step) body.db_step = +f.db_step.value;
    try { await api(`/api/zones/${encodeURIComponent(z.id)}/volume`, { method: "PUT", body }); toast("Volume settings saved"); }
    catch (err) { toast(err.message); }
    if (e.target.name === "display") renderVolumePanel(el, S.zones[z.id]);
  };
}

async function openArtPicker(albumId) {
  const sheet = $("#sheet");
  sheet.innerHTML = `<h2 style="margin-top:0">Choose cover</h2><p class="muted">Loading images from the album's folders…</p>`;
  $("#sheet-bg").classList.add("open"); sheet.classList.add("open"); sheet.classList.add("wide");
  const { options, chosen, current } = await api(`/api/album/${encodeURIComponent(albumId)}/art-options`);
  const kb = (b) => b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.round(b / 1024)} KB`;
  sheet.innerHTML = `<h2 style="margin-top:0">Choose cover</h2>
    <p class="muted">Images found next to the music${options.some((o) => o.depth > 0) ? " and in its subfolders" : ""}, then any embedded artwork. Local files are preferred automatically.</p>
    ${options.length ? `<div class="art-grid">${options.map((o) => `
      <button class="art-opt" data-src="${esc(o.source)}" aria-pressed="${o.source === current}">
        <img src="/api/art-preview?album_id=${encodeURIComponent(albumId)}&source=${encodeURIComponent(o.source)}" alt="" loading="lazy">
        <span class="nm">${esc(o.name)}</span>
        <span class="faint">${o.w}×${o.h}, ${kb(o.bytes)}${o.default ? ", automatic pick" : ""}</span>
      </button>`).join("")}</div>`
    : `<p>No images were found in this album's folders or tags. Add a cover image to the folder and rescan.</p>`}
    <div class="actions">${chosen ? `<button class="btn" id="art-auto">Use automatic pick</button>` : ""}<button class="btn ghost" id="art-close">Close</button></div>`;
  const apply = async (source) => {
    await api(`/api/album/${encodeURIComponent(albumId)}/art`, { method: "PUT", body: { source } });
    closeZones(); toast(source ? "Cover updated" : "Back to the automatic pick");
    route();
  };
  sheet.querySelectorAll(".art-opt").forEach((b) => b.onclick = () => apply(b.dataset.src));
  $("#art-auto") && ($("#art-auto").onclick = () => apply(null));
  $("#art-close").onclick = closeZones;
}

/* ---------------- music folders: chosen in the app ---------------- */
async function saveFolders(folders) {
  const r = await api("/api/music-folders", { method: "PUT", body: { folders } });
  S.stats = null;
  return r;
}

/* Browse folders on the Tonearm server (names only) and pick one. */
async function openFolderPicker(onPick, startPath) {
  let cur = startPath || null;
  async function show(path) {
    let d;
    try { d = await api(`/api/fs${path ? `?path=${encodeURIComponent(path)}` : ""}`); }
    catch (e) { toast(e.message); if (path) return show(null); return; }
    cur = d.path;
    const crumbs = (d.crumbs || []).map((c) => `<button class="crumb" data-go="${esc(c.path)}">${esc(c.name)}</button>`);
    openSheet(`<h2 style="margin-top:0">Choose a music folder</h2>
      <p class="muted" style="font-size:14px">Folders on the computer running Tonearm. Pick the folder that holds your music; Tonearm looks inside all its subfolders.</p>
      <div class="roots">${d.roots.map((r) => `<button class="btn ghost" data-go="${esc(r.path)}">${esc(r.name)}</button>`).join("")}</div>
      <form id="fp-form" class="fp-path"><label class="sr" for="fp-input">Folder path</label>
        <input type="text" id="fp-input" value="${esc(d.path || "")}" placeholder="Type or paste a folder path, e.g. D:\\Music"><button class="btn" type="submit">Go</button></form>
      ${d.path ? `<div class="crumbs">${crumbs.join('<span class="faint">›</span>')}</div>
        <ul class="list fp-list">
          ${d.parent ? `<li><button class="fp-dir" data-go="${esc(d.parent)}"><span class="faint">↑</span> Up one level</button></li>` : ""}
          ${d.dirs.map((x) => `<li><button class="fp-dir" data-go="${esc(x.path)}">${esc(x.name)}</button></li>`).join("") || `<li class="faint" style="padding:10px 4px">No subfolders here.</li>`}
        </ul>
        <div class="fp-foot"><span class="faint" style="font-size:14px">${d.audio_files ? `${pl(d.audio_files, "audio file")} directly in this folder` : "Subfolders are included"}</span>
          <button class="btn primary" id="fp-use">Use this folder</button></div>`
      : `<p class="faint">Pick a drive or location above to start.</p>`}
      <div class="actions"><button class="btn ghost" id="fp-cancel">Cancel</button></div>`);
    const sheet = $("#sheet");
    sheet.querySelectorAll("[data-go]").forEach((b) => b.onclick = () => show(b.dataset.go));
    $("#fp-form").onsubmit = (e) => { e.preventDefault(); const v = $("#fp-input").value.trim(); if (v) show(v); };
    $("#fp-cancel").onclick = closeZones;
    $("#fp-use") && ($("#fp-use").onclick = async () => { closeZones(); await onPick(cur); });
  }
  await show(cur);
}

function foldersHTML(mf) {
  if (!mf.folders.length) return `<p class="muted">No music folders yet.</p>`;
  return `<ul class="list">${mf.folders.map((f, i) => `<li><span class="grow" style="overflow-wrap:anywhere">${esc(f.path)}
    ${f.exists ? "" : `<div style="color:var(--rose);font-size:13px">Not found: is the drive connected?</div>`}</span>
    ${mf.editable ? `<button class="x" data-rmf="${i}" aria-label="Remove ${esc(f.path)}">✕</button>` : ""}</li>`).join("")}</ul>`;
}

let setupPending = null;
async function renderSetup(mf) {
  // On a fresh install the listed folder is only a guess; start empty and offer it if it exists.
  if (setupPending === null) setupPending = mf.source === "default" ? [] : mf.folders.map((f) => f.path);
  const guess = mf.source === "default" ? mf.folders.find((f) => f.exists && !setupPending.includes(f.path)) : null;
  const list = { ...mf, editable: true, folders: setupPending.map((p) => ({ path: p, exists: true })) };
  view.innerHTML = `<div class="setup">
    <h1>Welcome to Tonearm</h1>
    <p class="muted" style="font-size:18px;max-width:52ch">Choose the folders that hold your music. Tonearm reads them without changing anything, then builds your library, groups versions and measures every track in the background.</p>
    ${setupPending.length ? `<div>${foldersHTML(list)}</div>` : ""}
    ${guess ? `<button class="btn ghost" id="setup-guess" style="justify-self:start">Use ${esc(guess.path)}</button>` : ""}
    <div class="actions">
      ${setupPending.length ? `<button class="btn primary" id="setup-done">Start scanning</button>` : ""}
      <button class="btn ${setupPending.length ? "" : "primary"}" id="setup-add">${setupPending.length ? "Add another folder" : "Choose music folder"}</button>
    </div>
    <p class="faint" style="font-size:14px;margin-top:18px">Your database and artwork cache are kept in ${esc(mf.data_dir)}.</p>
  </div>`;
  const rerender = () => renderSetup(mf);
  $("#setup-add").onclick = () => openFolderPicker(async (p) => { setupPending = [...new Set([...setupPending, p])]; rerender(); });
  $("#setup-guess") && ($("#setup-guess").onclick = () => { setupPending.push(guess.path); rerender(); });
  $("#setup-done") && ($("#setup-done").onclick = async () => {
    try { await saveFolders(setupPending); setupPending = null; toast("Scanning your music"); route(); }
    catch (e) { toast(e.message); }
  });
  view.querySelectorAll("[data-rmf]").forEach((b) => b.onclick = () => { setupPending.splice(+b.dataset.rmf, 1); rerender(); });
}

/* ---------------- Find release (MusicBrainz, Discogs, AcoustID) ---------------- */
const SRC_NAME = { musicbrainz: "MusicBrainz", discogs: "Discogs", acoustid: "AcoustID" };
let lookupState = { q: null, sources: store.get("lookup-sources", ["musicbrainz", "discogs"]) };

function openSheet(html) {
  const sheet = $("#sheet");
  sheet.innerHTML = html;
  sheet.classList.add("open", "wide"); $("#sheet-bg").classList.add("open");
  sheet.scrollTop = 0;
  return sheet;
}

async function openLookup(albumId, rerun = false) {
  const sheet = openSheet(`<h2 style="margin-top:0">Find release</h2><p class="muted">Searching…</p>`);
  const body = { sources: lookupState.sources };
  if (rerun && lookupState.q) Object.assign(body, lookupState.q);
  let res;
  try { res = await api(`/api/album/${encodeURIComponent(albumId)}/lookup`, { method: "POST", body }); }
  catch (e) { sheet.innerHTML = `<h2 style="margin-top:0">Find release</h2><p>${esc(e.message)}</p>`; return; }
  lookupState.q = res.query;
  renderLookupResults(albumId, res);
}

function renderLookupResults(albumId, res, title = "Find release") {
  const q = lookupState.q || {};
  const errs = Object.entries(res.errors || {});
  const sheet = openSheet(`<h2 style="margin-top:0">${esc(title)}</h2>
    <form id="lk-form" class="lk-form">
      <label class="field">Catalog number<input type="text" id="lk-catno" value="${esc(q.catno)}"></label>
      <label class="field">Barcode<input type="text" id="lk-barcode" value="${esc(q.barcode)}"></label>
      <label class="field">Title<input type="text" id="lk-title" value="${esc(q.title)}"></label>
      <label class="field">Artist<input type="text" id="lk-artist" value="${esc(q.artist)}"></label>
      <div class="lk-row">
        ${["musicbrainz", "discogs"].map((s) => `<label class="check"><input type="checkbox" data-src="${s}" ${lookupState.sources.includes(s) ? "checked" : ""}> ${SRC_NAME[s]}</label>`).join("")}
        <button class="btn primary" type="submit">Search</button>
        <button class="btn ghost" type="button" id="lk-audio" title="Fingerprint the first tracks and look them up on AcoustID">Identify by audio</button>
      </div>
    </form>
    <p class="faint" style="font-size:13px">Catalog number or barcode finds the exact edition; if they aren't listed, Tonearm searches by title and artist.</p>
    ${errs.map(([src, msg]) => `<p class="lk-err">${esc(SRC_NAME[src] || src)}: ${esc(msg)}${/Settings/.test(msg) ? ` <a href="#/settings" id="lk-settings">Open Settings</a>` : ""}</p>`).join("")}
    ${res.results.length ? `<ul class="list lk-results">${res.results.map((c, i) => `
      <li><button class="lk-cand" data-i="${i}">
        ${c.thumb ? `<img class="thumb" src="${esc(c.thumb)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="thumb lk-src">${c.source === "discogs" ? "DG" : "MB"}</span>`}
        <span class="grow">
          <div><b>${esc(c.title || "Untitled")}</b>${c.artist ? ` <span class="muted">${esc(c.artist)}</span>` : ""}</div>
          <div class="faint" style="font-size:14px">${esc([c.year, c.country, [c.label, c.catno].filter(Boolean).join(" "), c.format, c.tracks ? `${c.tracks} tracks` : ""].filter(Boolean).join(", "))}</div>
          <div class="faint" style="font-size:13px">${SRC_NAME[c.source]}${c.audio_matches ? `, matched ${c.audio_matches} track${c.audio_matches > 1 ? "s" : ""} by audio` : ""}${c.by_title ? ", found by title" : ""}</div>
        </span>
        <span class="lk-score ${c.score >= 80 ? "hi" : ""}">${c.score}%</span>
      </button></li>`).join("")}</ul>`
    : errs.length ? "" : `<p class="muted">No releases found. Try fewer words in the title, or the catalog number exactly as printed on the spine or label.</p>`}
    <div class="actions"><button class="btn ghost" id="lk-close">Close</button></div>`);
  $("#lk-form").onsubmit = (e) => {
    e.preventDefault();
    lookupState.q = { catno: $("#lk-catno").value.trim(), barcode: $("#lk-barcode").value.trim(), title: $("#lk-title").value.trim(), artist: $("#lk-artist").value.trim() };
    lookupState.sources = [...sheet.querySelectorAll("[data-src]")].filter((x) => x.checked).map((x) => x.dataset.src);
    store.set("lookup-sources", lookupState.sources);
    openLookup(albumId, true);
  };
  $("#lk-audio").onclick = async () => {
    openSheet(`<h2 style="margin-top:0">Identify by audio</h2><p class="muted">Fingerprinting the first tracks and asking AcoustID. This takes a few seconds per track…</p>`);
    const r = await api(`/api/album/${encodeURIComponent(albumId)}/identify`, { method: "POST" });
    renderLookupResults(albumId, r, "Identify by audio");
  };
  $("#lk-close").onclick = closeZones;
  $("#lk-settings") && ($("#lk-settings").onclick = closeZones);
  sheet.querySelectorAll(".lk-cand").forEach((b) => b.onclick = () => openRelease(albumId, res.results[+b.dataset.i], res));
}

async function openRelease(albumId, cand, back) {
  const sheet = openSheet(`<h2 style="margin-top:0">${esc(cand.title || "Release")}</h2><p class="muted">Loading from ${SRC_NAME[cand.source]}…</p>`);
  let d;
  try { d = await api(`/api/album/${encodeURIComponent(albumId)}/lookup/${cand.source}/${encodeURIComponent(cand.id)}`); }
  catch (e) { sheet.innerHTML += `<p class="lk-err">${esc(e.message)}</p>`; return; }
  const r = d.release;
  const sug = d.suggestions;
  const strong = (cand.score ?? 0) >= 80;   // only pre-tick fields for a confident match
  const timings = d.timings.filter((t) => t.printed || t.file);
  const credits = (r.credits || []).filter((c) => c.name);
  openSheet(`<button class="btn ghost" id="rl-back">Back to results</button>
    <h2 style="margin:12px 0 2px">${esc(r.title)}</h2>
    <div class="muted">${esc([r.artist, r.year || r.released, r.country].filter(Boolean).join(", "))}</div>
    <div class="faint" style="font-size:14px;margin:4px 0 10px">${esc(r.format || "")}${r.url ? ` <a href="${esc(r.url)}" target="_blank" rel="noopener">View on ${SRC_NAME[r.source]}</a>` : ""}</div>

    <h3>Provenance</h3>
    <p class="faint" style="font-size:14px">Pick what to copy into this version's provenance. Your files are not changed.</p>
    ${strong ? "" : `<p class="lk-err" style="color:var(--muted)">This is a ${cand.score ?? "low"}% match, so nothing is ticked: check it's the same edition before applying anything.</p>`}
    <table class="lk-table"><thead><tr><th></th><th>Field</th><th>Now</th><th>${SRC_NAME[r.source]}</th></tr></thead><tbody>
    ${sug.map((s, i) => `<tr class="${s.same ? "same" : ""}">
      <td><input type="checkbox" data-field="${esc(s.field)}" id="sg${i}" ${!s.same && !s.current && strong ? "checked" : ""} ${s.same ? "disabled" : ""} aria-label="Use ${esc(s.label)}"></td>
      <td><label for="sg${i}">${esc(s.label)}</label></td>
      <td class="faint">${esc(s.current ?? "–")}</td>
      <td>${s.same ? `<span class="faint">Same</span>` : esc(s.suggested)}</td></tr>`).join("")}
    </tbody></table>
    <label class="check" style="margin-top:10px"><input type="checkbox" id="rl-link" checked> Remember this match (groups versions by ${r.source === "musicbrainz" ? "release group" : "master release"})</label>
    <div class="actions"><button class="btn primary" id="rl-apply">Apply</button><span class="saved" id="rl-saved" role="status"></span></div>

    ${timings.length ? `<h3>Track timings</h3>
    <p class="faint" style="font-size:14px">Printed timings beside your files. "Music" leaves out leading and trailing silence, which is usually what was printed.</p>
    <div class="matrix-wrap"><table class="lk-table"><thead><tr><th>#</th><th>Title</th><th>Printed</th><th>Music</th><th>File</th></tr></thead><tbody>
    ${timings.map((t) => {
      const diff = t.printed && t.music ? t.music - t.printed : null;
      return `<tr><td class="faint">${esc(t.position || "")}</td><td>${esc(t.title)}</td><td>${t.printed ? time(t.printed) : "–"}</td>
        <td>${t.music ? time(t.music) : "–"}${diff != null && Math.abs(diff) >= 3 ? ` <span class="faint">(${diff > 0 ? "+" : "−"}${Math.abs(diff).toFixed(0)} s)</span>` : ""}</td>
        <td class="faint">${t.file ? time(t.file) : "–"}</td></tr>`; }).join("")}
    </tbody></table></div>` : ""}

    ${r.images?.length ? `<h3>Cover images</h3><div class="art-grid">${r.images.map((im, i) => `
      <div class="art-opt" style="cursor:default"><img src="${esc(im.thumb)}" alt="" loading="lazy" referrerpolicy="no-referrer">
        <span class="nm">${esc(im.type)}</span>
        <span style="display:flex;gap:6px;flex-wrap:wrap"><button class="btn ghost" data-img="${i}" data-use="0">Add to covers</button><button class="btn ghost" data-img="${i}" data-use="1">Use as cover</button></span>
      </div>`).join("")}</div>` : ""}

    ${credits.length ? `<details style="margin-top:14px"><summary>Credits (${credits.length})</summary><ul class="list">${credits.map((c) =>
      `<li><span class="grow">${esc(c.name)}<div class="faint" style="font-size:13px">${esc(c.role)}${c.tracks ? `, tracks ${esc(c.tracks)}` : ""}</div></span></li>`).join("")}</ul></details>` : ""}
    ${r.notes ? `<details style="margin-top:8px"><summary>Release notes</summary><pre class="lk-notes">${esc(r.notes)}</pre></details>` : ""}`);
  $("#rl-back").onclick = () => renderLookupResults(albumId, back);
  $("#rl-apply").onclick = async () => {
    const fields = [...$("#sheet").querySelectorAll("[data-field]")].filter((x) => x.checked).map((x) => x.dataset.field);
    try {
      const out = await api(`/api/album/${encodeURIComponent(albumId)}/lookup/apply`, { method: "POST", body: { source: r.source, id: r.id, fields, link: $("#rl-link").checked } });
      $("#rl-saved").textContent = `Applied ${fields.length} field${fields.length === 1 ? "" : "s"}${$("#rl-link").checked ? " and remembered the match" : ""}`;
      toast("Provenance updated");
      if (location.hash.startsWith(`#/album/${albumId}`)) setTimeout(() => { closeZones(); route(); }, 900);
    } catch (e) { $("#rl-saved").textContent = `Not applied: ${e.message}`; }
  };
  $("#sheet").querySelectorAll("[data-img]").forEach((b) => b.onclick = async () => {
    const im = r.images[+b.dataset.img];
    b.disabled = true; b.textContent = "Downloading…";
    try {
      await api(`/api/album/${encodeURIComponent(albumId)}/lookup/image`, { method: "POST", body: { url: im.url, label: `${SRC_NAME[r.source]} ${im.type}`, use: b.dataset.use === "1" } });
      b.textContent = b.dataset.use === "1" ? "Now the cover" : "Added to covers";
      toast(b.dataset.use === "1" ? "Cover updated" : "Added to the cover picker");
    } catch (e) { b.textContent = "Couldn't download"; toast(e.message); }
  });
}

/* ---------------- live updates ---------------- */
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "zones") {
      S.zones = Object.fromEntries(m.zones.map((z) => [z.id, z]));
      zonesBadge();
      if (location.hash.startsWith("#/zones")) scheduleZones();
      if (isHome()) scheduleHomeZones();
      if (!S.zoneId && m.zones.length === 1) { S.zoneId = m.zones[0].id; store.set("zone", S.zoneId); }
      renderZoneButton(); renderTransport();
      if (/^#\/(now|queue)/.test(location.hash)) refreshLive();   // page may have rendered before zones arrived
    } else if (m.type === "zone") {
      const prev = S.zones[m.zone.id];
      S.zones[m.zone.id] = m.zone;
      // an AirPlay device refused the stream for want of a password or a pairing code: ask once
      if (m.zone.airplay?.prompt && m.zone.airplay.prompt !== prev?.airplay?.prompt && !m.zone.airplay.pairing_in_progress) openAirplayAuth(m.zone);
      zonesBadge();
      if (location.hash.startsWith("#/zones")) scheduleZones();
      if (m.zone.id === S.zoneId) {
        renderZoneButton(); renderTransport();
        if (cmpOpen()) renderCompare();
        renderVolume($("#sheet-vol"), m.zone);
        const page = location.hash;
        if (page.startsWith("#/now") || page.startsWith("#/queue") ||
            (prev && prev.now_playing?.id !== m.zone.now_playing?.id)) refreshLive();
      }
    } else if (m.type === "positions") {
      for (const [id, p] of Object.entries(m.zones)) if (S.zones[id]) S.zones[id].position = p;
      renderPosition();
      comparePosition();
      zonePositions();
    } else if (m.type === "peaks") {
      S.peaks.delete(m.track_id);
      if (zone()?.now_playing?.id === m.track_id) peaksFor(m.track_id).then(renderPosition);
    } else if (m.type === "library") {
      S.stats = m.stats;
      for (const h of pages.mem.values()) h.at = -1e9;        // may be out of date: ask again, showing them meanwhile
      // a scan finished: refresh library-style pages so new albums appear without a reload
      if (/^(#\/?)?$|^#\/(library|versions|artists?)\b/.test(location.hash) && !document.querySelector(".sheet.open")) refresh();
    } else if (m.type === "verify") {
      S.verify[m.track_id] = m.result;
      const el = document.querySelector(`[data-verify="${m.track_id}"]`);
      if (el) el.outerHTML = verifyHTML(m.track_id);
    }
  };
  ws.onclose = () => setTimeout(connect, 2000);
}

/* ---------------- zones overview ---------------- */
const isHome = () => /^(#\/?)?$/.test(location.hash);
let zonesTimer = null;
function scheduleZones() { clearTimeout(zonesTimer); zonesTimer = setTimeout(renderZones, 250); }
function zonesBadge() {
  const n = Object.values(S.zones).filter((z) => z.state === "playing").length;
  const b = $("#zones-badge");
  if (b) { b.hidden = !n; b.textContent = n; b.title = `${pl(n, "zone")} playing`; }
}
function zonePositions() {
  document.querySelectorAll("[data-zpos]").forEach((el) => {
    const z = S.zones[el.dataset.zpos];
    const d = z?.now_playing?.duration || 0;
    if (!z || !d) return;
    el.style.width = `${Math.min(100, (z.position / d) * 100)}%`;
    const tm = el.closest(".zc-body")?.querySelector(".zc-time");
    if (tm) tm.textContent = `${time(z.position)} / ${time(d)}`;
  });
}
function zoneCard(z) {
    const np = z.now_playing, playing = z.state === "playing" || z.state === "buffering";
    const sp = z.signal_path || {};
    const cur = z.id === S.zoneId;
    return `<article class="zone-card ${cur ? "current" : ""} ${z.online ? "" : z.power?.can_on ? "asleep" : "offline"}" aria-label="${esc(z.name)}">
      <header><svg class="icon"><use href="#${zoneIcon(z.kind)}"/></svg>
        <div class="grow"><b>${esc(z.name)}</b><small>${powerLabel(z) || (z.online ? (cur ? "Controlled here" : esc(zoneSubtitle(z).replace(/<[^>]+>/g, ""))) : "Offline")}</small></div>
        ${powerButton(z)}
        ${playing ? `<span class="lamp ${esc(sp.quality || "")}" title="${esc(pathLabel(sp))}"></span>` : ""}</header>
      ${np ? `<div class="zc-body">
          <a href="#/album/${encodeURIComponent(np.album_id)}" class="zc-art"><img src="${art(np.album_id, "s")}" alt="" loading="lazy" onerror="this.style.visibility='hidden'"></a>
          <div class="zc-text">
            <div class="zc-title">${esc(np.title)}</div>
            <div class="muted small">${trackSub(np)}</div>
            ${z.error ? `<div class="lk-err small">${esc(z.error)}</div>` : `<div class="faint small">${playing ? (z.state === "buffering" ? "Starting…" : esc(sp.output || "")) : "Paused"}</div>`}
            <div class="zc-bar"><span data-zpos="${esc(z.id)}" style="width:${np.duration ? Math.min(100, (z.position / np.duration) * 100) : 0}%"></span></div>
            <div class="zc-time faint small">${time(z.position)} / ${time(np.duration)}</div>
          </div></div>` : `<p class="faint small zc-idle">${z.online ? "Nothing playing" : z.power?.can_on ? "Switched off. Turn it on, or just press play on it." : "Not reachable right now"}</p>`}
      <footer>
        ${np ? `<button class="icon-btn" data-zc="${esc(z.id)}" data-act="previous" aria-label="Previous on ${esc(z.name)}"><svg class="icon"><use href="#i-prev"/></svg></button>
        <button class="icon-btn play" data-zc="${esc(z.id)}" data-act="toggle" aria-label="${playing ? "Pause" : "Play"} on ${esc(z.name)}"><svg class="icon"><use href="${playing ? "#i-pause" : "#i-play"}"/></svg></button>
        <button class="icon-btn" data-zc="${esc(z.id)}" data-act="next" aria-label="Next on ${esc(z.name)}"><svg class="icon"><use href="#i-next"/></svg></button>` : ""}
        ${z.vol ? `<label class="zc-vol"><span class="sr">Volume on ${esc(z.name)}</span><input type="range" min="${z.vol.min}" max="${z.vol.max}" step="${z.vol.step}" value="${z.vol.value ?? z.vol.min}" data-zvol="${esc(z.id)}"><span class="faint small">${esc(volText(z.vol, z.vol.value))}</span></label>` : `<span class="grow"></span>`}
        ${cur ? `<a class="btn small-btn" href="#/now">Now playing</a>` : `<button class="btn small-btn" data-zsel="${esc(z.id)}" ${z.online || z.power?.can_on ? "" : "disabled"}>Control here</button>`}
      </footer></article>`;
}
/* Power for network streamers: Wake-on-LAN on, the Eversolo's own power-off */
function powerLabel(z) {
  const st = z.power?.state;
  return st === "waking" ? "Turning on…" : st === "turning_off" ? "Turning off…" : (!z.online && z.power?.can_on) ? "Off" : "";
}
function powerButton(z) {
  const p = z.power;
  if (!p || p.state === "waking" || p.state === "turning_off") return "";
  if (!z.online && p.can_on) return `<button class="icon-btn power" data-zpow="${esc(z.id)}" data-pact="on" title="Turn on ${esc(z.name)}" aria-label="Turn on ${esc(z.name)}"><svg class="icon"><use href="#i-power"/></svg></button>`;
  if (z.online && p.can_off && !(z.state === "playing")) return `<button class="icon-btn power on" data-zpow="${esc(z.id)}" data-pact="off" title="Turn off ${esc(z.name)}" aria-label="Turn off ${esc(z.name)}"><svg class="icon"><use href="#i-power"/></svg></button>`;
  return "";
}
async function zonePower(id, action) {
  const z = S.zones[id];
  try {
    const r = await api(`/api/zones/${encodeURIComponent(id)}/power`, { method: "POST", body: { action } });
    if (r && r.id) S.zones[id] = r;
    toast(action === "on" ? `Turning on ${z?.name || "the streamer"}…` : `${z?.name || "Streamer"} turned off`);
  } catch (e) { toast(e.message); }
}
function bindZoneCards(root, rerender) {
  root.querySelectorAll("[data-zpow]").forEach((b) => b.onclick = (e) => {
    e.stopPropagation();
    // turning off takes two taps: the first arms the button for four seconds
    if (b.dataset.pact === "off" && !b.classList.contains("armed")) {
      b.classList.add("armed");
      b.title = "Tap again to turn off";
      toast(`Tap the power button again to turn off ${S.zones[b.dataset.zpow]?.name || "the streamer"}`);
      setTimeout(() => { b.classList.remove("armed"); b.title = "Turn off"; }, 4000);
      return;
    }
    zonePower(b.dataset.zpow, b.dataset.pact).then(rerender);
  });
  root.querySelectorAll("[data-zc]").forEach((b) => b.onclick = () => zoneControl(b.dataset.zc, b.dataset.act));
  root.querySelectorAll("[data-zvol]").forEach((r) => r.onchange = () => zoneControl(r.dataset.zvol, "volume_display", +r.value));
  root.querySelectorAll("[data-zsel]").forEach((b) => b.onclick = () => {
    S.zoneId = b.dataset.zsel; store.set("zone", S.zoneId); renderZoneButton(); renderTransport(); rerender();
  });
}
const zoneOrder = (a, b) => (b.state === "playing") - (a.state === "playing") || (b.online - a.online) || a.name.localeCompare(b.name);
function renderZones() {
  if (!location.hash.startsWith("#/zones")) return;
  setNav("zones");
  const zs = Object.values(S.zones).sort(zoneOrder);
  const card = zoneCard;
  view.innerHTML = `<h1>Zones</h1>
    <p class="muted" style="margin:0 0 16px">Everything playing in the house. Control any zone from here, or pick one to control everywhere else.</p>
    ${zs.length ? `<div class="zone-grid">${zs.map(card).join("")}</div>` : `<div class="empty"><p>No zones yet. DLNA renderers like the Eversolo and Apple TVs are found on your network; Windows PCs and phones appear once Tonearm runs on them.</p></div>`}`;
  bindZoneCards(view, renderZones);
}

/* ---------------- home: a synopsis of everything going on ---------------- */
let homeTimer = null;
function scheduleHomeZones() { clearTimeout(homeTimer); homeTimer = setTimeout(renderHomeZones, 250); }
function renderHomeZones() {
  const el = $("#home-zones");
  if (!el) return;
  const active = Object.values(S.zones).filter((z) => z.now_playing && z.state !== "stopped").sort(zoneOrder);
  const idle = Object.values(S.zones).filter((z) => z.online && !(z.now_playing && z.state !== "stopped"));
  const sleeping = Object.values(S.zones).filter((z) => !z.online && z.power?.can_on);
  el.innerHTML = active.length ? `<div class="zone-grid">${active.map(zoneCard).join("")}</div>`
    : `<div class="home-empty"><p>Nothing is playing right now.</p>
        ${idle.length ? `<p class="faint small">Ready: ${idle.map((z) => esc(z.name)).join(", ")}</p>` : ""}
        ${sleeping.length ? `<p class="faint small">Switched off: ${sleeping.map((z) => `${esc(z.name)} <button class="power-link" data-zpow="${esc(z.id)}" data-pact="on">Turn on</button>`).join(", ")}</p>` : ""}</div>`;
  bindZoneCards(el, renderHomeZones);
  const n = active.filter((z) => z.state === "playing").length;
  const pz = $("#syn-zones");
  if (pz) pz.textContent = n ? `${pl(n, "zone")} playing` : active.length ? `${pl(active.length, "zone")} paused` : "Nothing playing";
}
function greeting() {
  const h = new Date().getHours();
  return h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}
async function renderHome() {
  setNav("home");
  const h = await load("/api/home", renderHome);
  if (!h.library.albums) {
    const mf = await api("/api/music-folders").catch(() => null);
    if (mf && mf.setup_needed) return renderSetup(mf);
  }
  const w = h.week, L = h.library, hours = Math.round((L.seconds || 0) / 3600);
  const bits = [w.added ? `${pl(w.added, "album")} added this week${w.new_versions ? `, ${w.new_versions} of them new versions` : ""}` : "No new albums this week"];
  if (w.hours) bits.push(`${w.hours} hours listened`);
  const shelf = (title, list, more) => list.length ? `<section class="home-sec shelf" aria-label="${esc(title)}">
      <div class="shelf-head"><h2>${esc(title)}</h2>${more || ""}</div>
      <div class="shelf-row">${list.map(albumCard).join("")}</div></section>` : "";
  const n = (x) => (x || 0).toLocaleString();
  const at = [...view.querySelectorAll(".shelf-row")].map((r) => r.scrollLeft);
  view.innerHTML = `<div class="home-head"><h1>${greeting()}</h1><p class="synopsis muted" id="synopsis"><span id="syn-zones"></span>. ${bits.join(", ")}.</p><div id="home-status"></div></div>
    <section class="home-sec" style="margin-top:18px"><div id="home-zones"></div></section>
    ${shelf("Recently played", h.played)}
    ${shelf("New versions", h.new_versions, `<a class="link-btn" href="#/versions">All versions</a>`)}
    ${shelf("Recently added", h.added, `<button class="link-btn" id="see-added">See all</button>`)}
    ${L.albums ? `<section class="home-sec"><p class="lib-line">Your library holds <a href="#/library">${n(L.works)} ${L.works === 1 ? "work" : "works"}</a> in ${n(L.albums)} ${L.albums === 1 ? "version" : "versions"} by <a href="#/artists">${n(L.artists)} ${L.artists === 1 ? "artist" : "artists"}</a>. <a href="#/versions">${n(L.multi_version_works)} ${L.multi_version_works === 1 ? "work" : "works"}</a> ${L.multi_version_works === 1 ? "comes" : "come"} in several versions. That's ${n(hours)} ${hours === 1 ? "hour" : "hours"} of music${L.dsd_tracks ? `, with ${n(L.dsd_tracks)} DSD ${L.dsd_tracks === 1 ? "track" : "tracks"}` : ""}.</p></section>` : ""}`;
  view.querySelectorAll(".shelf-row").forEach((r, i) => { if (at[i]) r.scrollLeft = at[i]; });
  renderHomeZones();
  $("#home-status").innerHTML = progressHTML(h.progress);
  watchProgress($("#home-status"));
  const see = $("#see-added");
  if (see) see.onclick = () => { S.lib = { f: null, sort: "added" }; store.set("lib", S.lib); location.hash = "#/library"; };
}

function refreshLive() {
  const h = location.hash;
  if (h.startsWith("#/now")) renderNow();
  else if (h.startsWith("#/queue")) renderQueue();
  else markPlaying();
}
function markPlaying() {
  const id = zone()?.now_playing?.id;
  document.querySelectorAll("[data-track]").forEach((el) => el.classList.toggle("playing", +el.dataset.track === id));
  document.querySelectorAll("td.cell").forEach((el) => el.classList.toggle("now", +el.dataset.track === id));
  document.querySelectorAll(".card[data-w]").forEach((el) => el.classList.toggle("on", !!S.byWork?.get(el.dataset.w)?.versions.some((v) => v.id === S.playingAlbum)));
  document.querySelectorAll(".fan-v").forEach((el) => el.classList.toggle("on", !!S.playingAlbum && el.getAttribute("href") === albumHref(S.playingAlbum)));
}

/* ---------------- views ---------------- */
// close open overflow menus on an outside click or Escape
document.addEventListener("click", (e) => document.querySelectorAll("details.menu[open]").forEach((m) => { if (!m.contains(e.target)) m.open = false; }));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll("details.menu[open]").forEach((m) => m.open = false); });

function setNav(name, coloured) {
  document.body.classList.toggle("on-now", name === "now");   // the big player replaces the bar
  document.body.classList.toggle("section", /^(#\/?)?$|^#\/(library|versions)$/.test(location.hash));
  if (!coloured) tint(document.body, null);
  document.querySelectorAll("[data-nav]").forEach((a) =>
    a.dataset.nav === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
}

/* One release on its own (Home shelves, search) */
function albumCard(a) {
  const v = { medium: a.medium || a.source_media?.split(" → ").pop(), vyear: a.year, best_format: a.best_format };
  return `<div class="card">
    <a href="${albumHref(a.id)}" aria-label="${esc(a.title)}, ${esc(a.album_artist)}" tabindex="-1">${cover(a)}</a>
    <a class="t" href="${albumHref(a.id)}">${esc(a.title)}</a>
    ${artistLink(a.album_artist, "a")}<span class="m">${esc(verName(v))}</span>
  </div>`;
}

/* A work: its versions stood one behind another. Tapping it fans them out. */
function workCard(w) {
  const vs = bestFirst(w.versions, S.libOk), many = vs.length > 1;
  const names = [...new Set(vs.map(medium))];
  const on = w.versions.some((v) => v.id === S.playingAlbum);
  return `<div class="card ${on ? "on" : ""}" data-w="${esc(w.id)}">
    <a class="stack ${many ? "" : "one"}" href="${albumHref(vs[0].id)}" ${many ? `role="button" aria-expanded="false"` : ""} aria-label="${esc(w.title)}, ${esc(w.artist)}${many ? `, ${vs.length} versions` : ""}" tabindex="-1">${vs.slice(0, 3).map((v) => cover(verArt(v))).join("")}</a>
    <a class="t" href="${albumHref(vs[0].id)}" ${many ? `role="button" aria-expanded="false"` : ""}>${esc(w.title)}</a>
    ${artistLink(w.artist, "a")}<span class="m">${esc(names.join(", "))}${many && names.length < vs.length ? ` <span class="faint">${vs.length} versions</span>` : ""}</span>
  </div>`;
}
function fanRow(w) {
  return `<div class="fan-row">${w.versions.map((v) => `<a class="fan-v ${v.id === S.playingAlbum ? "on" : ""}" href="${albumHref(v.id)}">${cover(verArt(v))}
      <b>${esc(medium(v))}<i>${v.vyear ? ` ${v.vyear}` : ""}</i></b>
      <span class="short">${esc(v.vyear || "")}</span><span class="wide">${esc(v.catalog || "")}</span>
      ${medium(v) === quality(v.best_format) ? "" : `<span class="wide">${esc(v.best_format)}</span>`}
      <span>${v.dr != null ? `DR ${v.dr}` : ""}</span></a>`).join("")}</div>`;
}
function fanHTML(w, shut = true) {
  const first = bestFirst(w.versions, S.libOk)[0];
  return `<section class="fan" data-fan="${esc(w.id)}" aria-label="${esc(w.title)}, ${w.versions.length} versions">
    <div class="fan-head"><div><h2>${esc(w.title)}</h2>${artistLink(w.artist, "a lnk")}</div>
      ${shut ? `<button class="link-btn fan-shut" data-shut="${esc(w.id)}">Stack</button>` : `<a class="link-btn fan-shut" style="display:flex;align-items:center" href="#/work/${encodeURIComponent(w.id)}">Side by side</a>`}
      ${shut ? `<div class="fan-acts"><button class="btn primary" data-play-album="${esc(first.id)}">Play ${esc(medium(first))}</button><button class="btn ghost" data-compare="${esc(w.id)}">Compare by ear</button><a class="btn ghost" href="#/work/${encodeURIComponent(w.id)}">Side by side</a></div>` : ""}</div>
    ${fanRow(w)}</section>`;
}
/* Swap a stack for its versions side by side, each sliding out from where it stood */
function openFan(card, w) {
  closeFan();
  const from = [...card.querySelectorAll(".stack .cover")].map((c) => c.getBoundingClientRect());
  const order = bestFirst(w.versions, S.libOk).map((v) => v.id);
  card.insertAdjacentHTML("afterend", fanHTML(w));
  const fan = card.nextElementSibling;
  card.hidden = true; S.fan = w.id;
  const lead = w.versions.find((v) => v.id === order[0]);
  if (lead?.has_art && matchMedia("(min-width: 900px)").matches) tint(fan, lead.id, lead.art_v);
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches && fan.animate) {
    fan.querySelectorAll(".fan-v").forEach((el, i) => {
      const c = el.querySelector(".cover"), to = c.getBoundingClientRect(), f = from[Math.min(from.length - 1, order.indexOf(w.versions[i].id))];
      if (!f || !to.width) return;
      c.animate([{ transform: `translate(${f.left - to.left}px, ${f.top - to.top}px) scale(${f.width / to.width})`, transformOrigin: "0 0" }, { transform: "none", transformOrigin: "0 0" }], { duration: 240, easing: "cubic-bezier(.2,.7,.2,1)" });
      el.querySelectorAll("b, span").forEach((t) => t.animate([{ opacity: 0 }, { opacity: 0, offset: .5 }, { opacity: 1 }], { duration: 260 }));
    });
  }
  const r = fan.getBoundingClientRect();
  if (r.top < 0 || r.bottom > innerHeight - 90) fan.scrollIntoView({ block: "nearest", behavior: "smooth" });
}
function closeFan() {
  const fan = view.querySelector(".grid .fan");
  S.fan = null;
  if (!fan) return null;
  const card = fan.previousElementSibling;
  card.hidden = false; fan.remove();
  return card;
}
// one listener for every page that shows works
view.addEventListener("click", (e) => {
  const shut = e.target.closest("[data-shut]");
  if (shut) { closeFan()?.querySelector(".t").focus(); return; }
  const pa = e.target.closest("[data-play-album]");
  if (pa) { play({ album_id: pa.dataset.playAlbum }); return; }
  const cb = e.target.closest("[data-compare]");
  if (cb) { compareWork(cb.dataset.compare); return; }
  const a = e.target.closest(".card [role='button']");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
  const w = S.byWork?.get(a.closest(".card").dataset.w);
  if (w) { e.preventDefault(); openFan(a.closest(".card"), w); if (e.detail === 0) view.querySelector(".fan-v")?.focus(); }
});
/* Compare the song that's playing, or the first one that several versions have */
async function compareWork(id, refId) {
  if (!(await needZone())) return;
  let w;
  try { w = await api(`/api/versions/${encodeURIComponent(id)}`); } catch (e) { return toast(e.message); }
  const now = zone()?.now_playing?.id, several = w.matrix.filter((r) => Object.keys(r.cells).length > 1 && (!refId || r.cells[refId]));
  const row = several.find((r) => Object.values(r.cells).some((c) => c.track_id === now)) || several[0];
  if (!row) return toast("These versions have no song in common to compare");
  startCompare(w, row, refId || w.reference);
}

/* ---------------- library: each work once ---------------- */
const FACETS = {
  decade: { name: "Decade", of: (v) => v.vyear ? Math.floor(v.vyear / 10) * 10 : null, show: (d) => `${d}s`, sort: (a, b) => b[0] - a[0] },
  label: { name: "Label", of: (v) => v.label || null, show: (l) => l, sort: (a, b) => String(a[0]).localeCompare(String(b[0]), undefined, { sensitivity: "base" }) },
  dr: { name: "Dynamic range", of: (v) => v.dr == null ? null : v.dr >= 14 ? 14 : v.dr >= 11 ? 11 : v.dr >= 8 ? 8 : 0, show: (d) => ({ 14: "DR 14 and up", 11: "DR 11 to 13", 8: "DR 8 to 10", 0: "DR 7 and below" }[d]), sort: (a, b) => b[0] - a[0] },
  format: { name: "Format", of: (v) => { const c = fmtClass(v.best_format); return c === "dsd" ? "DSD" : c === "hires" ? "Hi-res" : c === "lossy" ? "Lossy" : "CD quality"; }, show: (f) => f, sort: (a, b) => b[1] - a[1] },
};
const SORTS = {
  artist: null,                                            // as the server sends them
  title: (a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base" }),
  year: (a, b) => (b.year || 0) - (a.year || 0),
  added: (a, b) => b.added - a.added,
};
function takeWorks(list) { if (S.works !== list) { S.works = list; S.byWork = new Map(list.map((w) => [w.id, w])); } return list; }

async function renderLibrary(artist) {
  setNav(artist ? "" : "lib");
  const works = takeWorks(await load("/api/works", () => renderLibrary(artist)));
  if (!works.length) {
    const mf = await api("/api/music-folders").catch(() => null);
    if (mf && mf.setup_needed) return renderSetup(mf);
    if (!artist) { view.innerHTML = `<h1>Library</h1><div class="empty"><h2>No albums yet</h2><p>Tonearm is scanning your music folders. Albums appear as they're found.</p></div>`; return; }
  }
  if (artist) return drawArtist(artist, works);
  drawLibrary(works);
}
async function drawArtist(artist, works) {
  S.libOk = null;
  const mine = works.filter((w) => w.key === artist || w.artist === artist);
  if (mine.length) {
    view.innerHTML = `<h1>${esc(mine.find((w) => w.artist === artist)?.artist || mine[0].artist)}</h1><div class="grid" id="grid"></div>`;
    renderProgressive($("#grid"), mine, workCard); reopenFan(); return;
  }
  // a spelling the library files under another name
  const seq = S.nav;
  const [who, albums] = await Promise.all([api(`/api/artist/${encodeURIComponent(artist)}`).catch(() => ({ name: artist })), api(`/api/albums?artist=${encodeURIComponent(artist)}`)]);
  if (S.nav !== seq) return;
  view.innerHTML = `<h1>${esc(who.name)}</h1><div class="grid" id="grid">${albums.map(albumCard).join("") || `<div class="empty"><p>No albums by this artist.</p></div>`}</div>`;
}
function drawLibrary(works) {
  const L = S.lib;
  const media = new Map(), counts = {};
  for (const w of works) for (const m of new Set(w.versions.map((v) => v.medium || ""))) media.set(m, (media.get(m) || 0) + 1);
  const known = ["Vinyl", "SACD", "Reel-to-reel", "CD", "Cassette", "Shellac", "DVD-Audio", "Blu-ray", "DAT", "MiniDisc", "Digital"].filter((m) => media.has(m));
  if (L.f && L.f.k === "medium" ? !media.has(L.f.v) : L.f && !FACETS[L.f.k]) L.f = null;
  const facet = L.open && FACETS[L.open];
  if (facet) {
    counts.list = new Map();
    for (const w of works) for (const x of new Set(w.versions.map(facet.of))) if (x != null) counts.list.set(x, (counts.list.get(x) || 0) + 1);
  }
  const ok = !L.f ? null : L.f.k === "medium" ? (v) => (v.medium || "") === L.f.v : (v) => FACETS[L.f.k].of(v) === L.f.v;
  S.libOk = ok;
  let list = ok ? works.filter((w) => w.versions.some(ok)) : works;
  if (SORTS[L.sort]) list = [...list].sort(SORTS[L.sort]);
  const isM = (m) => L.f?.k === "medium" && L.f.v === m;
  view.innerHTML = `<h1>Library</h1>
    <div class="words" role="group" aria-label="Show">
      <button data-f="" aria-pressed="${!L.f}">All</button>
      ${known.map((m) => `<button data-f="${esc(m)}" aria-pressed="${isM(m)}">${esc(FILTER[m] || m)}</button>`).join("")}
      ${Object.entries(FACETS).map(([k, x]) => `<button data-facet="${k}" aria-expanded="${L.open === k}">${L.f?.k === k ? esc(x.show(L.f.v)) : x.name}</button>`).join("")}
      ${known.length && media.has("") ? `<button data-f="-" aria-pressed="${isM("")}">Source not noted</button>` : ""}
      <span class="sep"></span><a href="#/artists">Artists</a>
      <label class="sr" for="sort">Order</label><select id="sort">${[["artist", "By artist"], ["title", "By title"], ["year", "Newest first"], ["added", "Recently added"]].map(([v, l]) => `<option value="${v}" ${L.sort === v ? "selected" : ""}>${l}</option>`).join("")}</select>
    </div>
    ${facet ? `<div class="words sub" role="group" aria-label="${facet.name}">${[...counts.list].sort(facet.sort).map(([x, n]) => `<button data-x="${esc(JSON.stringify(x))}" aria-pressed="${L.f?.k === L.open && L.f.v === x}">${esc(facet.show(x))}<small>${n.toLocaleString()}</small></button>`).join("") || `<span class="faint" style="padding:10px 0">Nothing to choose from yet.</span>`}</div>` : ""}
    <div class="grid" id="grid"></div>`;
  const redo = () => { store.set("lib", { f: L.f, sort: L.sort }); S.fan = null; const x = view.querySelector(".words")?.scrollLeft; S.shown = 0; drawLibrary(works); const w = view.querySelector(".words"); if (w) w.scrollLeft = x; };
  view.querySelectorAll("[data-f]").forEach((b) => b.onclick = () => { L.f = b.dataset.f ? { k: "medium", v: b.dataset.f === "-" ? "" : b.dataset.f } : null; L.open = null; redo(); });
  view.querySelectorAll("[data-facet]").forEach((b) => b.onclick = () => { L.open = L.open === b.dataset.facet ? null : b.dataset.facet; if (!L.open && L.f?.k === b.dataset.facet) L.f = null; redo(); });
  view.querySelectorAll("[data-x]").forEach((b) => b.onclick = () => { const v = JSON.parse(b.dataset.x); L.f = L.f?.k === L.open && L.f.v === v ? null : { k: L.open, v }; redo(); });
  $("#sort").onchange = (e) => { L.sort = e.target.value; redo(); };
  if (list.length) renderProgressive($("#grid"), list, workCard);
  else $("#grid").innerHTML = `<div class="empty"><h2>Nothing here</h2><p>No version in your library matches this.</p></div>`;
  reopenFan();
}
function reopenFan() {
  const card = S.fan && view.querySelector(`.card[data-w="${CSS.escape(S.fan)}"]`), w = S.byWork?.get(S.fan);
  if (!card || !w || w.versions.length < 2) return;
  card.insertAdjacentHTML("afterend", fanHTML(w)); card.hidden = true;
  const lead = bestFirst(w.versions, S.libOk)[0];
  if (lead?.has_art && matchMedia("(min-width: 900px)").matches) tint(card.nextElementSibling, lead.id, lead.art_v);
}

/* Large libraries: cards are added as you scroll, so 10,000 works don't build
   10,000 pieces of page up front. S.shown remembers how far a page had got, so
   going back lands where you were. */
function renderProgressive(container, items, fn, page = 120) {
  let n = 0;
  container.innerHTML = "";
  const sentinel = document.createElement("div");
  sentinel.style.gridColumn = "1 / -1";
  const more = (count) => {
    container.insertAdjacentHTML("beforeend", items.slice(n, n + count).map(fn).join(""));
    n += count; S.shown = n;
    container.appendChild(sentinel);
    if (n >= items.length) { io.disconnect(); sentinel.remove(); }
  };
  const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && more(page), { rootMargin: "1600px" });
  more(Math.max(page, S.shown || 0));
  if (n < items.length) io.observe(sentinel);
}

async function renderArtists() {
  setNav("");
  const list = await load("/api/artists", renderArtists);
  view.innerHTML = `<h1>Artists</h1><ul class="list" id="arts"></ul>`;
  renderProgressive($("#arts"), list, (a) => `
    <li><a class="grow" href="#/artist/${encodeURIComponent(a.key)}" style="display:flex;gap:14px;align-items:center">
      ${a.art ? `<img class="thumb" src="${art(a.art)}" alt="" loading="lazy">` : `<span class="thumb"></span>`}
      <span class="grow"><div>${esc(a.name)}</div><div class="muted" style="font-size:14px">${a.works} ${a.works === 1 ? "work" : "works"}${a.albums > a.works ? `, ${a.albums} versions` : ""}</div></span></a></li>`);
}

function verifyHTML(id) {
  const r = S.verify[id];
  if (!r) return `<span data-verify="${id}"></span>`;
  const label = { ok: "Verified", mismatch: "Checksum mismatch", error: "Decode error", decodes: "Decodes cleanly", running: "Checking…" }[r.status];
  const cls = r.status === "ok" || r.status === "decodes" ? "ok" : r.status === "running" ? "" : "bad";
  return `<span class="verify ${cls}" data-verify="${id}" title="${esc(r.detail || r.actual || "")}">${label}</span>`;
}

/* What the back of the sleeve says, for one version */
function sleeveFacts(a) {
  const c = a.curation, p = c.pressing || {}, t = c.transfer || {}, m = c.mastering || {};
  const steps = (c.lineage || []).filter((x) => x?.medium), f = [];
  const add = (k, v, wide) => { if (v) f.push([k, v, wide]); };
  add("Catalogue no.", p.catalog || a.catalog);
  add("Matrix", p.matrix);
  add("Format", a.best_format);
  add("Edition", a.edition);
  if (steps.length > 1) add("Lineage", steps.map((x) => x.equipment ? `${x.medium} (${x.equipment})` : x.medium).join(" to "), true);
  add("Transfer", [t.playback, t.adc, t.by && `by ${t.by}`, t.untouched ? "flat" : t.processing].filter(Boolean).join(", "), true);
  add("Mastering", [m.engineer, m.year, m.notes].filter(Boolean).join(", "), true);
  add("Dynamic range", a.dr != null ? `DR ${a.dr}` : "");
  if (a.siblings?.length > 1) add("Speed", speedFact(a));
  return f;
}
/* How this version's speed compares, once the versions have been lined up */
function speedFact(a) {
  const w = pages.mem.get(`/api/versions/${encodeURIComponent(a.work_id)}`)?.data;
  const v = w?.versions.find((x) => x.id === a.id);
  if (!v) return "";
  if (v.id === w.reference) return "Reference";
  const pct = v.compare?.speed_pct;
  if (pct == null) return "";
  const ref = w.versions.find((x) => x.id === w.reference);
  return Math.abs(pct) < .05 ? `Same as the ${medium({ medium: ref.curation?.source_media, best_format: ref.best_format })}` : `${Math.abs(pct).toFixed(1)}% ${pct > 0 ? "fast" : "slow"}`;
}
const sleeveHTML = (a) => sleeveFacts(a).map(([k, v, wide]) => `<div class="${wide ? "w2" : ""}"><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("");

async function renderAlbum(id) {
  setNav("lib", true);
  const a = await load(`/api/album/${encodeURIComponent(id)}`, () => renderAlbum(id));
  const c = a.curation, sibs = a.siblings || [];
  tint(document.body, a.has_art ? a.id : null, a.art_v);
  const me = { medium: c.source_media, best_format: a.best_format };
  const discs = new Set(a.tracks.map((t) => t.disc_no)).size > 1;
  const mixed = new Set(a.tracks.map((x) => x.format)).size > 1;
  let lastDisc = null;
  const rows = a.tracks.map((t, i) => {
    let head = "";
    if (discs && t.disc_no !== lastDisc) { lastDisc = t.disc_no; head = `<tr class="disc"><td colspan="5">Disc ${t.disc_no}</td></tr>`; }
    return head + `<tr data-track="${t.id}" data-i="${i}">
      <td class="n">${t.track_no ?? ""}</td>
      <td class="ti">${esc(t.title)}${t.artist !== a.album_artist ? `<small>${esc(t.artist)}</small>` : ""}</td>
      <td class="r hide-s">${mixed ? fmtChip(t.format) : ""} ${t.dr != null ? `DR ${t.dr}` : ""}</td>
      <td class="r">${verifyHTML(t.id)}</td>
      <td class="r">${time(t.duration)}</td></tr>`;
  }).join("");
  const folders = (a.folders || "").split("\n").filter(Boolean);
  const p = c.pressing || {}, year = p.year || a.year;
  const beside = [year && a.original_year && +a.original_year !== +year ? `${year}, first out ${a.original_year}` : year, p.label || a.label, p.country || a.country, `${pl(a.track_count, "track")}, ${time(a.duration)}`].filter(Boolean);
  const noted = p.matrix || c.transfer?.playback || c.mastering?.engineer;
  const fav = sibs.find((v) => v.preferred);
  const keep = view.querySelector(".vtabs")?.scrollLeft;
  view.innerHTML = `<div class="alb">
    <div class="alb-side"><div class="alb-cover">${cover(a, "l")}</div><p>${beside.map(esc).join("<br>")}</p></div>
    <div class="alb-main">
      <h1>${esc(sibs.length > 1 ? a.work_title || a.title : a.title)}</h1>
      <div class="album-artist"><a class="lnk" href="${artistHref(a.artist_key || a.album_artist)}">${esc(a.album_artist)}</a></div>
      ${sibs.length > 1 ? `<nav class="vtabs" aria-label="Versions">${sibs.map((v) => `<a href="${albumHref(v.id)}" data-ver="${esc(v.id)}" ${v.id === a.id ? `aria-current="true"` : ""}><b>${esc(medium(v))}</b>${esc(v.vyear || quality(v.best_format))}</a>`).join("")}</nav>` : ""}
      <div class="sleeve"><dl id="sleeve">${sleeveHTML(a)}</dl><button class="link-btn" id="a-edit">${noted ? "Edit details" : "Add matrix, transfer and mastering"}</button></div>
      <div class="alb-acts">
        <button class="btn primary ${sibs.length > 1 ? "" : "solo"}" id="a-play">Play${c.source_media ? ` ${esc(medium(me))}` : ""}</button>
        ${sibs.length > 1 ? `<button class="btn ghost" id="a-cmp">Compare by ear</button>` : ""}
        <details class="menu"><summary class="ib" aria-label="More"><svg class="icon"><use href="#i-more"/></svg></summary>
          <div class="menu-pop" role="menu" style="left:auto;right:0">
            <button role="menuitem" id="a-next">Play next</button>
            <button role="menuitem" id="a-add">Add to queue</button>
            ${sibs.length > 1 ? `<button role="menuitem" id="a-work">Versions side by side</button>` : ""}
            <button role="menuitem" id="a-lookup">Find release…</button>
            <button role="menuitem" id="a-art">Change cover…</button>
            <button role="menuitem" id="a-verify">Verify integrity</button>
          </div></details>
      </div>
      <table class="tracks" aria-label="Tracks"><tbody>${rows}</tbody></table>
      ${fav ? `<p class="muted small" style="margin-top:14px">You prefer the ${esc(verName(fav))}${fav.id === a.id ? "" : ` over this one`}.</p>` : ""}
      <details class="drawer" id="prov-drawer" style="margin-top:22px">
        <summary><span class="d-title">Provenance</span><span class="d-sum">Source, mastering, pressing and transfer</span></summary>
        <form class="prov" id="prov">${provForm(c)}</form>
      </details>
      <details class="drawer">
        <summary><span class="d-title">Files</span><span class="d-sum">${pl(folders.length, "folder")}${a.sidecars ? `, ${pl(a.sidecars, "extra file")}` : ""}</span></summary>
        <ul class="list">${folders.map((f) => `<li><span class="grow" style="overflow-wrap:anywhere">${esc(f)}</span></li>`).join("")}</ul>
        ${folders.length > 1 ? `<p class="muted small">This release is spread across ${folders.length} folders and has been assembled from its tags.</p>` : ""}
        ${a.sidecars ? `<div id="sidecars" class="muted">Loading…</div>` : ""}
      </details>
    </div></div>`;
  S.editing = false;
  if (keep && view.querySelector(".vtabs")) view.querySelector(".vtabs").scrollLeft = keep;
  view.querySelector('.vtabs [aria-current]')?.scrollIntoView({ block: "nearest", inline: "nearest" });

  // another version takes this page's place, so Back leaves the album
  view.querySelectorAll("[data-ver]").forEach((el) => el.onclick = (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    if (el.dataset.ver === id) return;
    history.replaceState(history.state, "", albumHref(el.dataset.ver));
    S.nav++; renderAlbum(el.dataset.ver).catch(shrug);
  });
  const menu = view.querySelector("details.menu");
  menu.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => menu.open = false));
  view.querySelectorAll("tr[data-track]").forEach((tr) => tr.onclick = () => play({ album_id: a.id, index: +tr.dataset.i }));
  $("#a-play").onclick = () => play({ album_id: a.id });
  $("#a-cmp") && ($("#a-cmp").onclick = () => compareWork(a.work_id, a.id));
  $("#a-work") && ($("#a-work").onclick = () => { location.hash = `#/work/${encodeURIComponent(a.work_id)}`; });
  $("#a-next").onclick = async () => { await queueOp({ op: "next", album_id: a.id }); toast("Playing next"); };
  $("#a-add").onclick = async () => { await queueOp({ op: "add", album_id: a.id }); toast("Added to queue"); };
  $("#a-verify").onclick = async () => {
    await api(`/api/album/${encodeURIComponent(a.id)}/verify`, { method: "POST" });
    toast("Checking every track against its stored checksum");
  };
  $("#a-edit").onclick = () => { const d = $("#prov-drawer"); d.open = true; d.scrollIntoView({ behavior: "smooth", block: "start" }); };
  bindProv(a.id, c);
  $("#a-art").onclick = () => openArtPicker(a.id);
  $("#a-lookup").onclick = () => openLookup(a.id);
  markPlaying();
  const seq = S.nav;
  if (sibs.length > 1) {
    // the other versions are ready before you tap them, and their speeds arrive when measured
    sibs.forEach((v) => { const at = `/api/album/${encodeURIComponent(v.id)}`; if (!pages.mem.has(at)) pages.ask(at).catch(() => {}); if (v.has_art) { new Image().src = art(v.id, "l", v.art_v); coverColour(v.id, v.art_v); } });
    const at = `/api/versions/${encodeURIComponent(a.work_id)}`;
    if (!speedFact(a)) pages.ask(at).then(() => { if (S.nav === seq && $("#sleeve")) $("#sleeve").innerHTML = sleeveHTML(a); }).catch(() => {});
  }
  if (a.sidecars) {
    const files = await api(`/api/album/${encodeURIComponent(a.id)}/sidecars`);
    if (S.nav !== seq || !$("#sidecars")) return;
    $("#sidecars").innerHTML = files.map((f) => `<details class="sidecar"><summary><b>${esc(f.name)}</b><span class="faint">${esc(f.kind)}</span></summary>
      <pre>${esc(f.text || "(binary file)")}</pre></details>`).join("") || "None";
    $("#sidecars").classList.remove("muted");
  }
}

function provForm(c) {
  const opt = (sel) => ['<option value="">Unknown</option>', ...S.media.map((m) => `<option ${m === sel ? "selected" : ""}>${esc(m)}</option>`)].join("");
  const inp = (name, val, label, ph = "") => `<label class="field">${label}<input type="text" name="${name}" value="${esc(val)}" placeholder="${esc(ph)}"></label>`;
  const steps = (c.lineage && c.lineage.length ? c.lineage : [{ medium: c.source_media || "", equipment: "", notes: "" }]);
  return `
    <fieldset>
      <legend>Source</legend>
      <label class="field">Played back for this transfer<select name="source_media">${opt(c.source_media)}</select></label>
      <div class="field">Lineage, earliest generation first
        <div id="chain">${steps.map((s, i) => chainRow(s, i)).join("")}</div>
        <button type="button" class="btn ghost small-btn" id="add-step">Add generation</button>
      </div>
      ${c.detected_media ? `<p class="faint small">Detected from tags and folder names: ${esc(c.detected_media)}</p>` : ""}
      <label class="check"><input type="checkbox" name="preferred" ${c.preferred ? "checked" : ""}> Preferred version of this work</label>
    </fieldset>
    <fieldset>
      <legend>Mastering</legend>
      <div class="two">${inp("mastering.engineer", c.mastering?.engineer, "Engineer")}${inp("mastering.year", c.mastering?.year, "Year")}</div>
      ${inp("mastering.notes", c.mastering?.notes, "Notes", "Original analog master, half-speed, 2011 remaster…")}
    </fieldset>
    <fieldset>
      <legend>Pressing / release</legend>
      <div class="two">${inp("pressing.label", c.pressing?.label, "Label")}${inp("pressing.catalog", c.pressing?.catalog, "Catalog number")}</div>
      <div class="two">${inp("pressing.country", c.pressing?.country, "Country")}${inp("pressing.year", c.pressing?.year, "Year")}</div>
      <div class="two">${inp("pressing.matrix", c.pressing?.matrix, "Matrix / runout")}${inp("pressing.plant", c.pressing?.plant, "Pressing plant")}</div>
    </fieldset>
    <fieldset>
      <legend>Transfer</legend>
      <div class="two">${inp("transfer.by", c.transfer?.by, "Transferred by")}${inp("transfer.date", c.transfer?.date, "Date")}</div>
      ${inp("transfer.playback", c.transfer?.playback, "Playback chain", "Turntable, cartridge, phono stage / tape deck")}
      <div class="two">${inp("transfer.adc", c.transfer?.adc, "ADC")}${inp("transfer.software", c.transfer?.software, "Software")}</div>
      ${inp("transfer.processing", c.transfer?.processing, "Processing applied", "None, de-click, speed correction, EQ…")}
      <label class="check"><input type="checkbox" name="transfer.untouched" ${c.transfer?.untouched ? "checked" : ""}> Flat transfer, no processing</label>
    </fieldset>
    <fieldset style="grid-column:1/-1">
      <label class="field">Notes<textarea name="notes">${esc(c.notes)}</textarea></label>
      <label class="field">Reference link<input type="url" name="reference" value="${esc(c.reference)}" placeholder="Seller or label page, Discogs entry, forum thread"></label>
      ${c.reference && /^https?:\/\//.test(c.reference) ? `<a class="faint small" style="overflow-wrap:anywhere" href="${esc(c.reference)}" target="_blank" rel="noopener">${esc(c.reference)}</a>` : ""}
      <div class="save-row"><button class="btn primary" type="submit">Save</button><span class="saved" id="saved" role="status"></span>
        <span class="faint small">Stored in Tonearm's database. Your music files are never modified.</span></div>
    </fieldset>`;
}
function chainRow(s, i) {
  return `<div class="chain-row" data-step="${i}">
    <select aria-label="Medium"><option value="">Medium</option>${S.media.map((m) => `<option ${m === s.medium ? "selected" : ""}>${esc(m)}</option>`).join("")}</select>
    <input type="text" aria-label="Equipment or notes" placeholder="Equipment, notes" value="${esc(s.equipment || s.notes || "")}">
    <button type="button" class="rm" aria-label="Remove generation">✕</button></div>`;
}
function bindProv(albumId) {
  const form = $("#prov");
  const chain = $("#chain");
  const bindRows = () => chain.querySelectorAll(".rm").forEach((b) => b.onclick = () => { b.parentElement.remove(); });
  bindRows();
  $("#add-step").onclick = () => { chain.insertAdjacentHTML("beforeend", chainRow({}, chain.children.length)); bindRows(); };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const data = { mastering: {}, pressing: {}, transfer: {} };
    form.querySelectorAll("[name]").forEach((el) => {
      const v = el.type === "checkbox" ? el.checked : el.value.trim() || null;
      const [g, k] = el.name.split(".");
      if (k) data[g][k] = v; else data[g] = v;
    });
    data.lineage = [...chain.children].map((r) => ({ medium: r.querySelector("select").value || null, equipment: r.querySelector("input").value.trim() || null, notes: null }))
      .filter((s) => s.medium || s.equipment);
    try {
      await api(`/api/album/${encodeURIComponent(albumId)}/curation`, { method: "PUT", body: data });
      $("#saved").textContent = "Saved";
      S.editing = false;
      const now = await load(`/api/album/${encodeURIComponent(albumId)}`);
      if ($("#sleeve")) $("#sleeve").innerHTML = sleeveHTML(now);
      setTimeout(() => $("#saved") && ($("#saved").textContent = ""), 2500);
    } catch (err) { $("#saved").textContent = `Not saved: ${err.message}`; }
  };
}

async function renderVersionsIndex() {
  setNav("versions");
  const works = takeWorks(await load("/api/works", renderVersionsIndex)).filter((w) => w.versions.length > 1);
  S.libOk = null;
  view.innerHTML = `<h1>Versions</h1>
    ${works.length ? `<p class="muted">${pl(works.length, "work")} you have in more than one mastering, medium, transfer or format.</p><div class="vlist" id="vlist"></div>`
    : `<div class="empty"><h2>One version of everything, so far</h2><p>When you add another copy of a record you already have, like a vinyl rip of a CD you own or a new remaster, it appears here for side-by-side comparison.</p></div>`}`;
  if (works.length) renderProgressive($("#vlist"), works, (w) => fanHTML(w, false), 30);
}

/* What tells this version apart: edition text, else medium and year. */
function versionName(v) {
  if (v.edition) return v.edition;
  return verName({ medium: v.curation?.source_media, vyear: v.curation?.pressing?.year || v.year, best_format: v.best_format });
}

/* Speed/pitch of a version relative to the reference, from aligning the music. */
function speedText(cmp, short = false) {
  if (!cmp) return null;
  if (!cmp.comparable) return "Not comparable";
  if (cmp.uncertain) return "Uncertain match";
  if (Math.abs(cmp.speed_pct) < 0.05 && !cmp.drifts) return "Same speed";
  const pct = Math.abs(cmp.speed_pct).toFixed(2), c = Math.abs(Math.round(cmp.cents));
  const dir = cmp.speed_pct > 0 ? "faster" : "slower", pitch = cmp.cents > 0 ? "sharp" : "flat";
  return short ? `${pct}% ${dir}, ${c}¢ ${pitch}` : `${pct}% ${dir}, ${c} cents ${pitch}`;
}
const speedFlag = (cmp) => cmp && cmp.comparable && !cmp.uncertain && (Math.abs(cmp.speed_pct) >= 0.3 || cmp.drifts);
function driftText(cmp) {
  if (!cmp || !cmp.drifts || !cmp.drift) return "";
  const f = (p) => `${Math.abs(p).toFixed(2)}% ${p > 0 ? "faster" : "slower"}`;
  return `drifts from ${f(cmp.drift.start_pct)} to ${f(cmp.drift.end_pct)}`;
}
S.workRef = S.workRef || {};

async function renderWork(workId) {
  setNav("versions");
  const chosenRef = S.workRef[workId];
  const w = await load(`/api/versions/${encodeURIComponent(workId)}${chosenRef ? `?reference=${encodeURIComponent(chosenRef)}` : ""}`, () => renderWork(workId));
  const ref = w.versions.find((v) => v.id === w.reference) || w.versions[0];
  // one column per version, one row per fact: read across to see what differs
  const fact = {};
  for (const v of w.versions) {
    const c = v.curation, cmpS = v.compare || {};
    const speed = v.id === ref.id ? "Reference" : cmpS.speed_pct == null ? "" :
      speedText({ comparable: true, speed_pct: cmpS.speed_pct, cents: cmpS.cents }) + (cmpS.songs < cmpS.of ? ` (${cmpS.songs} of ${cmpS.of} songs)` : "");
    const f = {
      Format: fmtChip(v.best_format), Source: esc(c.source_media || ""),
      Lineage: (c.lineage || []).filter((x) => x.medium).length > 1 ? lineageHTML(c.lineage) : "",
      Released: esc(v.year || ""), Label: esc(v.label || c.pressing?.label || ""),
      Catalog: esc(v.catalog || c.pressing?.catalog || ""), Matrix: esc(c.pressing?.matrix || ""),
      Mastering: esc([c.mastering?.engineer, c.mastering?.year, c.mastering?.notes].filter(Boolean).join(", ")),
      Transfer: esc([c.transfer?.playback, c.transfer?.adc].filter(Boolean).join(", ")),
      Processing: c.transfer?.untouched ? "None (flat)" : esc(c.transfer?.processing || ""),
      "Dynamic range": v.dr != null ? `DR ${v.dr}` : "",
      Speed: speed ? `<span class="${v.id !== ref.id && Math.abs(cmpS.speed_pct || 0) >= 0.3 ? "warn" : ""}">${esc(speed)}</span>` : "",
      Tuning: cmpS.a4_hz ? `A ≈ ${cmpS.a4_hz.toFixed(1)} Hz` : "", "Lead-in": cmpS.lead_in != null ? `${cmpS.lead_in.toFixed(1)} s` : "",
      Tracks: `${v.track_count}, ${time(v.duration)}`,
    };
    for (const [k, val] of Object.entries(f)) (fact[k] = fact[k] || {})[v.id] = val;
  }
  const n = w.versions.length;
  const facts = Object.entries(fact).filter(([, by]) => Object.values(by).some(Boolean)).map(([k, by]) => {
    const same = n > 1 && new Set(Object.values(by)).size === 1;
    return `<tr class="${same ? "same" : ""}"><th class="song" scope="row">${k}</th>${w.versions.map((v) => `<td class="${v.id === ref.id ? "refcol" : ""}">${by[v.id] || `<span class="faint">–</span>`}</td>`).join("")}</tr>`;
  }).join("");

  const nowId = zone()?.now_playing?.id;
  const head = w.versions.map((v) => `<th scope="col" class="vh ${v.id === ref.id ? "refcol" : ""}">
      <a href="#/album/${encodeURIComponent(v.id)}">${cover(v)}<span class="vn">${esc(versionName(v))}</span></a>
      <span class="d">${[v.preferred ? `<span class="pref-mark">Preferred</span>` : "", v.id === ref.id ? "Reference" : ""].filter(Boolean).join(", ") || "&nbsp;"}</span>
      <button class="btn" data-play="${esc(v.id)}"><svg class="icon"><use href="#i-play"/></svg>Play</button></th>`).join("");
  const body = w.matrix.map((row) => {
    const refCell = row.cells[ref.id];
    const several = Object.keys(row.cells).length > 1;
    return `<tr><td class="song">${esc(row.title)}${several ? `<button class="link-btn cmp-go" data-cmp="${w.matrix.indexOf(row)}">Compare by ear</button>` : ""}</td>${w.versions.map((v) => {
      const c = row.cells[v.id];
      if (!c) return `<td class="faint">–</td>`;
      let detail = "";
      if (v.id !== ref.id && refCell) {
        const st = speedText(c.cmp, true);
        if (st) {
          const dr = driftText(c.cmp);
          detail = `<span class="d ${speedFlag(c.cmp) ? "drift" : ""}" title="${esc(dr || "Measured by lining up the music with the reference version")}">${esc(st)}</span>${dr ? `<span class="d">${esc(dr)}</span>` : ""}`;
        } else {
          const d = c.duration - refCell.duration;   // not analysed yet: plain duration difference
          detail = `<span class="d" title="Speed comparison appears once both tracks are analysed">${d >= 0 ? "+" : "−"}${Math.abs(d).toFixed(1)} s</span>`;
        }
      }
      const lead = c.lead_in != null ? `<span class="d">lead-in ${c.lead_in.toFixed(1)} s</span>` : "";
      return `<td class="cell ${v.id === ref.id ? "ref" : ""} ${c.track_id === nowId ? "now" : ""}" data-track="${c.track_id}" tabindex="0">
        ${time(c.duration)}${c.dr != null ? ` <span class="faint">DR ${c.dr}</span>` : ""}${detail}${lead}</td>`;
    }).join("")}</tr>`;
  }).join("");

  view.innerHTML = `<h1>${esc(w.title)}</h1>
    <div style="font-size:20px" class="muted">${artistLink(w.album_artist)}, ${w.versions.length} versions</div>
    <div class="matrix-wrap" style="margin-top:20px"><table class="matrix vtable"><thead><tr><th class="song"></th>${head}</tr></thead>
      <tbody>${facts}</tbody>
      <tbody><tr class="sect"><th class="song" scope="colgroup">Songs</th><td colspan="${n}"></td></tr>${body}</tbody></table></div>
    <div class="toolbar" style="margin-top:18px"><label class="field" style="flex-direction:row;display:flex;align-items:center;gap:8px">Measure against
      <select id="ref-pick" style="width:auto">${w.versions.map((v) => `<option value="${esc(v.id)}" ${v.id === ref.id ? "selected" : ""}>${esc(versionName(v))}</option>`).join("")}</select></label></div>
    <p class="muted">Rows that are the same for every version are dimmed. Tap a song's time to play that version; if the song is already playing, it switches at the same moment in the music.</p>
    <details class="drawer"><summary><span class="d-title">How speed and tuning are measured</span></summary>
      <p class="muted">The music itself is lined up against the reference every few seconds, so silence and tape leader don't skew it. On analog transfers speed and pitch move together: 1% faster is 17 cents sharp. Tuning shows where the instruments sit against A = 440 Hz.</p></details>`;
  view.querySelectorAll("[data-cmp]").forEach((b) => b.onclick = (e) => { e.stopPropagation(); startCompare(w, w.matrix[+b.dataset.cmp], ref.id); });
  $("#ref-pick").onchange = (e) => { S.workRef[workId] = e.target.value; renderWork(workId); };

  view.querySelectorAll("[data-play]").forEach((b) => b.onclick = () => play({ album_id: b.dataset.play }));
  view.querySelectorAll("td.cell").forEach((td) => {
    const go = async () => {
      const id = +td.dataset.track;
      const z = zone();
      const row = w.matrix.find((r) => Object.values(r.cells).some((c) => c.track_id === id));
      const sameSong = z?.now_playing && Object.values(row.cells).some((c) => c.track_id === z.now_playing.id);
      if (sameSong && (z.state === "playing" || z.state === "paused")) {
        await api(`/api/zones/${encodeURIComponent(S.zoneId)}/switch`, { method: "POST", body: { track_id: id } });
      } else {
        const v = w.versions.find((v) => v.tracks.some((t) => t.id === id));
        await play({ album_id: v.id, index: v.tracks.findIndex((t) => t.id === id) });
      }
    };
    td.onclick = go;
    td.onkeydown = (e) => { if (e.key === "Enter") go(); };
  });
}

/* ---------- comparing versions by ear: level-matched, gapless, and blind ---------- */
S.cmpNames = S.cmpNames || {};
async function startCompare(w, row, refId) {
  if (!(await needZone())) return;
  const vs = w.versions.filter((v) => row.cells[v.id]).sort((a, b) => (b.id === refId) - (a.id === refId));
  for (const v of w.versions) S.cmpNames[v.id] = versionName(v);
  try {
    const z = await api(`/api/zones/${encodeURIComponent(S.zoneId)}/compare`, { method: "POST", body: { op: "start", song: row.title, track_ids: vs.map((v) => row.cells[v.id].track_id) } });
    S.zones[z.id] = z; openCompare();
  } catch (e) { toast(e.message); }
}
async function cmpOp(op, body = {}) {
  try {
    const z = await api(`/api/zones/${encodeURIComponent(S.zoneId)}/compare`, { method: "POST", body: { op, ...body } });
    S.zones[z.id] = z; renderCompare();
  } catch (e) { toast(e.message); }
}
const cmpOpen = () => !!$("#sheet.open .cmp");
function openCompare() { openSheet(`<div class="cmp"></div>`).setAttribute("aria-label", "Compare versions"); renderCompare(); }
function renderCompare() {
  const box = $("#sheet .cmp"), z = zone(), c = z?.compare;
  if (!box) return;
  if (!c) { closeZones(); return; }
  const name = (v) => S.cmpNames[v.album_id] || v.format;
  const bl = c.blind, on = z.state === "playing" || z.state === "buffering";
  const focus = document.activeElement?.closest?.("#sheet [data-k]")?.dataset.k;
  if (c.error || !c.ready) {
    box.innerHTML = `<h2>Compare “${esc(c.song)}”</h2>${c.error ? `<p class="lk-err">${esc(c.error)}</p>` :
      `<p class="muted" role="status">Loading ${c.versions.length} versions and measuring how loud each one is… ${c.versions.filter((v) => v.loaded).length} of ${c.versions.length} ready</p>`}
      <div class="actions"><button class="btn ghost" data-k="stop">Cancel</button></div>`;
    box.querySelector('[data-k="stop"]').onclick = () => cmpOp("end");
    return;
  }
  const vbtn = (v, i, letter, hide) => `<button class="cmp-v" data-k="v${i}" data-sel="${i}" aria-pressed="${c.current === i}">
      <b>${letter}</b><span>${esc(name(v))}<small>${esc(v.format)}${hide ? "" : c.match ? (v.gain_db < -0.05 ? `, turned down ${Math.abs(v.gain_db).toFixed(1)} dB` : ", level unchanged") : v.lufs != null ? `, ${v.lufs.toFixed(1)} LUFS` : ""}${v.lined_up ? "" : ", not lined up exactly"}</small></span></button>`;
  let main;
  if (bl && !bl.done) {
    main = `<p class="muted">Round ${bl.rounds + 1}. X is either A or B. Switch as often as you like, then say which.</p>
      <div class="cmp-vs three">${vbtn(c.versions[bl.a], bl.a, "A", true)}
        <button class="cmp-v x" data-k="x" aria-pressed="${c.playing_x}"><b>X</b><span>One of the two</span></button>
        ${vbtn(c.versions[bl.b], bl.b, "B", true)}</div>
      <div class="actions cmp-ans"><button class="btn primary" data-k="isA">X is A</button><button class="btn primary" data-k="isB">X is B</button>
        <button class="btn ghost" data-k="score" ${bl.rounds ? "" : "disabled"}>See score</button></div>
      <p class="faint small">${bl.rounds < 10 ? `${10 - bl.rounds} more round${bl.rounds === 9 ? "" : "s"} for a solid result.` : "That's enough rounds for a solid result."} The score stays hidden until you ask for it.</p>`;
  } else if (bl) {
    const pct = bl.chance == null ? null : Math.max(1, Math.round(bl.chance * 100));
    const heard = bl.chance != null && bl.chance <= 0.05;
    main = `<div class="cmp-score"><p class="big">${bl.right} of ${bl.rounds} right</p>
        <p>${heard ? `You can hear the difference. Guessing scores this well only ${pct}% of the time.`
          : `This doesn't show a difference you can hear. Guessing scores this well ${pct}% of the time.${bl.rounds < 10 ? " More rounds would make it clearer." : ""}`}</p></div>
      <div class="actions"><button class="btn" data-k="again">Test again</button><button class="btn ghost" data-k="unblind">Back to comparing</button></div>`;
  } else {
    main = `<div class="cmp-vs">${c.versions.map((v, i) => vbtn(v, i, v.letter)).join("")}</div>
      <label class="check"><input type="checkbox" data-k="match" ${c.match ? "checked" : ""}> Match loudness <span class="faint small">The louder version usually seems better, even when it isn't</span></label>
      <div class="cmp-blind"><h3>Blind test</h3><p class="muted">Can you tell them apart without seeing which is playing?</p>
        <div class="actions">${c.versions.length > 2 ? `<select data-k="ba" aria-label="First version">${c.versions.map((v, i) => `<option value="${i}" ${i === (S.cmpA ?? 0) ? "selected" : ""}>${v.letter}: ${esc(name(v))}</option>`).join("")}</select>
          <select data-k="bb" aria-label="Second version">${c.versions.map((v, i) => `<option value="${i}" ${i === (S.cmpB ?? 1) ? "selected" : ""}>${v.letter}: ${esc(name(v))}</option>`).join("")}</select>` : ""}
          <button class="btn" data-k="blind">Start blind test</button></div></div>`;
  }
  const dur = z.now_playing?.duration || 0;
  box.innerHTML = `<h2>Compare “${esc(c.song)}”</h2>${main}
    <div class="cmp-bar"><button class="btn" data-k="play" aria-label="${on ? "Pause" : "Play"}"><svg class="icon"><use href="#${on ? "i-pause" : "i-play"}"/></svg></button>
      <span id="cmp-pos" class="faint"></span><input type="range" id="cmp-seek" data-k="seek" min="0" max="${dur}" step="0.5" aria-label="Position in the song"><span class="faint">${time(dur)}</span></div>
    <div class="actions"><button class="btn ghost" data-k="loop" aria-pressed="${!!c.loop}">${c.loop ? `Looping ${time(c.loop[0])} to ${time(c.loop[1])}: stop` : "Loop 15 s from here"}</button></div>
    ${bl && !bl.done ? "" : `<div class="actions cmp-end"><button class="btn primary" data-k="keep">Play ${esc(name(c.versions[c.current ?? 0]))} from here</button><button class="btn ghost" data-k="stop">Stop comparing</button></div>`}`;
  const k = (key, fn) => { const el = box.querySelector(`[data-k="${key}"]`); if (el) el.onclick = fn; };
  box.querySelectorAll("[data-sel]").forEach((b) => b.onclick = () => cmpOp("select", { i: +b.dataset.sel }));
  k("x", () => cmpOp("x")); k("isA", () => cmpOp("answer", { is: "A" })); k("isB", () => cmpOp("answer", { is: "B" }));
  k("score", () => cmpOp("score")); k("again", () => cmpOp("blind", { a: bl.a, b: bl.b })); k("unblind", () => cmpOp("close_blind"));
  k("play", () => control("toggle")); k("stop", () => cmpOp("end"));
  k("loop", () => cmpOp("loop", { start: c.loop ? null : S.zones[S.zoneId].position }));
  k("keep", () => cmpOp("end", { play: c.versions[c.current ?? 0].track_id }));
  k("blind", () => {
    const a = +(box.querySelector('[data-k="ba"]')?.value ?? 0), b = +(box.querySelector('[data-k="bb"]')?.value ?? 1);
    S.cmpA = a; S.cmpB = b; cmpOp("blind", { a, b });
  });
  const m = box.querySelector('[data-k="match"]'); if (m) m.onchange = () => cmpOp("match", { on: m.checked });
  $("#cmp-seek").onchange = (e) => control("seek", +e.target.value);
  comparePosition();
  if (focus) box.querySelector(`[data-k="${focus}"]`)?.focus();
}
function comparePosition() {
  const el = $("#cmp-pos"), z = zone();
  if (!el || !z) return;
  el.textContent = time(z.position);
  const r = $("#cmp-seek"); if (r && document.activeElement !== r) r.value = z.position;
}
document.addEventListener("keydown", (e) => {          // A-F and X switch while comparing
  if (!cmpOpen() || e.ctrlKey || e.metaKey || e.altKey || e.target.matches("select")) return;
  const c = zone()?.compare, key = e.key.toUpperCase();
  if (!c?.ready) return;
  if (c.blind && !c.blind.done) {
    if (key === "X") cmpOp("x"); else if (key === "A") cmpOp("select", { i: c.blind.a }); else if (key === "B") cmpOp("select", { i: c.blind.b });
  } else if (!c.blind) { const i = "ABCDEF".indexOf(key); if (key.length === 1 && i >= 0 && i < c.versions.length) cmpOp("select", { i }); }
});

async function renderSearch(q) {
  setNav("");
  if (!q) return renderLibrary();
  const r = await load(`/api/search?q=${encodeURIComponent(q)}`, () => renderSearch(q));
  view.innerHTML = `<h1>Results for “${esc(q)}”</h1>
    ${r.artists.length ? `<h2>Artists</h2><ul class="list">${r.artists.map((a) => `<li><a class="grow" href="#/artist/${encodeURIComponent(a.key)}">${esc(a.name)}</a></li>`).join("")}</ul>` : ""}
    ${r.albums.length ? `<h2>Albums</h2><div class="grid">${r.albums.map((a) => albumCard(a).replace(/<\/div>\s*$/, a.match ? `<div class="why">${esc(a.match)}</div></div>` : "</div>")).join("")}</div>` : ""}
    ${r.tracks.length ? `<h2>Tracks</h2><table class="tracks"><tbody>${r.tracks.map((t) => `<tr data-track="${t.id}" data-album="${esc(t.album_id)}">
      <td class="ti">${esc(t.title)}<small>${trackSub(t)}</small></td><td class="r hide-s">${fmtChip(t.format)}</td><td class="r">${time(t.duration)}</td></tr>`).join("")}</tbody></table>` : ""}
    ${!r.artists.length && !r.albums.length && !r.tracks.length ? `<div class="empty"><p>Nothing matches. Search covers titles, artists, composers, labels, catalog numbers, editions, source media, mastering engineers and your provenance notes.</p></div>` : ""}`;
  view.querySelectorAll("tr[data-track]").forEach((tr) => tr.onclick = (e) => { if (!e.target.closest("a")) play({ track_ids: [+tr.dataset.track] }); });
}

async function renderQueue() {
  setNav("queue");
  const seq = S.nav, z = zone();
  if (!z) { view.innerHTML = `<div class="empty"><h2>No zone selected</h2><p>Choose a zone to see what's queued on it.</p><button class="btn" id="pick">Choose zone</button></div>`; $("#pick").onclick = () => openZones(); return; }
  if (S.dragging) return;
  const q = await api(`/api/zones/${encodeURIComponent(z.id)}/queue`);
  if (S.nav !== seq) return;
  const item = (t, i) => `<li class="${i === q.index ? "current" : i < q.index ? "past" : ""}" data-qi="${i}">
        ${i > q.index ? `<button class="grip" aria-label="Move ${esc(t.title)}. Use the arrow keys"><svg class="icon"><use href="#i-grip"/></svg></button>` : ""}
        ${t.album_id ? `<a href="${albumHref(t.album_id)}" tabindex="-1"><img class="thumb" src="${art(t.album_id)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'"></a>` : ""}
        <span class="grow" style="min-width:0"><button data-jump="${i}" style="background:none;border:0;text-align:left;padding:0;min-width:0;max-width:100%;display:block">
          <div>${esc(t.title)}</div></button><div class="faint small">${trackSub(t)}</div></span>
        <span class="hide-s">${fmtChip(t.format)}</span>
        <span class="faint">${time(t.duration)}</span>
        ${i !== q.index ? `<button class="x" data-rm="${i}" aria-label="Remove ${esc(t.title)}">✕</button>` : `<span style="width:28px"></span>`}
      </li>`;
  const past = q.tracks.slice(0, q.index), next = q.tracks.slice(q.index + 1), cur = q.tracks[q.index];
  const left = next.reduce((a, t) => a + (t.duration || 0), 0) + Math.max(0, (cur?.duration || 0) - (z.position || 0));
  const ends = new Date(Date.now() + left * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  view.innerHTML = `<div class="q-head"><h1>Queue</h1>
      ${q.tracks.length ? `<button class="btn ghost" id="q-repeat" aria-pressed="${!!z.repeat}"><svg class="icon"><use href="#i-repeat"/></svg>${z.repeat ? "Repeating" : "Repeat"}</button><button class="btn ghost" id="clear">Clear</button>` : ""}</div>
    <p class="muted">On ${esc(z.name)}${q.tracks.length ? z.repeat ? ", going round until you stop it" : `, ${longTime(left)} left${z.state === "playing" ? `, until ${ends}` : ""}` : ""}</p>
    ${q.tracks.length ? `
      ${past.length ? `<details class="drawer q-past" ${S.qPast ? "open" : ""}><summary><span class="d-title">Played</span><span class="d-sum">${pl(past.length, "track")}</span></summary><ul class="list">${past.map((t, i) => item(t, i)).join("")}</ul></details>` : ""}
      <h2 class="q-h">${z.state === "playing" || z.state === "buffering" ? "Now playing" : "Paused at"}</h2><ul class="list">${cur ? item(cur, q.index) : ""}</ul>
      ${next.length ? `<h2 class="q-h">Up next</h2><ul class="list" id="q-next">${next.map((t, i) => item(t, q.index + 1 + i)).join("")}</ul>` : ""}`
    : `<div class="empty"><p>The queue is empty. Play an album or use “Add to queue”.</p></div>`}`;
  view.querySelectorAll("[data-jump]").forEach((b) => b.onclick = () => control("jump", +b.dataset.jump));
  view.querySelectorAll("[data-rm]").forEach((b) => b.onclick = async () => { await queueOp({ op: "remove", index: +b.dataset.rm }); renderQueue(); });
  $("#clear") && ($("#clear").onclick = async () => { await queueOp({ op: "clear" }); renderQueue(); });
  $("#q-repeat") && ($("#q-repeat").onclick = () => control("repeat", !z.repeat));
  const pastEl = view.querySelector(".q-past"); if (pastEl) pastEl.ontoggle = () => { S.qPast = pastEl.open; };
  if ($("#q-next")) bindQueueDrag($("#q-next"));
}
const longTime = (s) => { const m = Math.round(s / 60); return m < 60 ? pl(m, "minute") : `${Math.floor(m / 60)} h ${m % 60} min`; };

/* Drag upcoming tracks by their handle (mouse or finger), or move them with the arrow keys */
function bindQueueDrag(list) {
  const move = async (from, to) => { if (from !== to) await queueOp({ op: "move", from, to }); renderQueue(); };
  const first = +list.firstElementChild.dataset.qi;
  list.querySelectorAll(".grip").forEach((g) => {
    const li = g.closest("li"), from = +li.dataset.qi;
    g.onkeydown = async (e) => {
      const d = e.key === "ArrowUp" ? -1 : e.key === "ArrowDown" ? 1 : 0, to = from + d;
      if (!d || to < first || to >= first + list.children.length) return;
      e.preventDefault(); await move(from, to);
      setTimeout(() => document.querySelector(`#q-next li[data-qi="${to}"] .grip`)?.focus(), 120);
    };
    g.onpointerdown = (e) => {
      e.preventDefault();
      S.dragging = true; li.classList.add("drag");
      const onMove = (ev) => {
        const over = [...list.children].find((x) => { const r = x.getBoundingClientRect(); return x !== li && ev.clientY > r.top && ev.clientY < r.bottom; });
        if (over) { const r = over.getBoundingClientRect(); list.insertBefore(li, ev.clientY > r.top + r.height / 2 ? over.nextSibling : over); }
        if (ev.clientY < 90) scrollBy(0, -12); else if (ev.clientY > innerHeight - 160) scrollBy(0, 12);
      };
      // on the window: moving the row in the page would end a capture on its handle
      const end = () => {
        removeEventListener("pointermove", onMove); removeEventListener("pointerup", end); removeEventListener("pointercancel", end);
        S.dragging = false; li.classList.remove("drag"); move(from, first + [...list.children].indexOf(li));
      };
      addEventListener("pointermove", onMove); addEventListener("pointerup", end); addEventListener("pointercancel", end);
    };
  });
}

/* The version of the album that's playing, for the player bar and Now Playing */
async function playingVersion(t) {
  if (!t?.album_id) return null;
  const path = `/api/album/${encodeURIComponent(t.album_id)}`;
  const hit = pages.mem.get(path) || await pages.ask(path).catch(() => null);
  return hit?.data || null;
}
const albumVer = (a) => a ? verName({ medium: a.curation.source_media, vyear: a.curation.pressing?.year || a.year, best_format: a.best_format }) : "";

let nowSig = "";
async function renderNow() {
  setNav("now", true);
  const z = zone(), t = z?.now_playing;
  if (!t) {
    nowSig = ""; tint(document.body, null);
    view.innerHTML = `<div class="np-top"><button class="ib" id="np-close" aria-label="Close"><svg class="icon"><use href="#i-down"/></svg></button></div><div class="empty"><h2>Nothing playing</h2><p>${z ? `${esc(z.name)} is idle.` : "Choose a zone, then pick something from your library."}</p><p><a class="btn" href="#/library">Open the library</a></p></div>`;
    $("#np-close").onclick = closeNow;
    return;
  }
  const sp = z.signal_path || {};
  const seq = S.nav;
  const album = await playingVersion(t);
  if (S.nav !== seq || zone()?.now_playing?.id !== t.id) return;
  const sig = JSON.stringify([z.id, z.name, t.id, t.album_id, z.error, sp, !!z.compare, !!z.repeat, album?.art_v, album?.siblings?.length]);
  if (sig === nowSig && view.querySelector(".np")) { npLive(z); return; }      // only the volume, state or position moved
  nowSig = sig;
  tint(document.body, album?.has_art ? album.id : null, album?.art_v);
  const sibs = album?.siblings || [], many = sibs.length > 1;
  const behind = sibs.filter((v) => v.id !== t.album_id && v.has_art).slice(0, 2);
  const qcls = sp.quality === "bit-perfect" ? "q-bp" : sp.quality === "converted" ? "q-conv" : "";
  const qcol = { "bit-perfect": "var(--amber)", converted: "var(--rose)" }[sp.quality] || "var(--text)";
  const playing = z.state === "playing" || z.state === "buffering";
  view.innerHTML = `<div class="np-top">
      <button class="ib" id="np-close" aria-label="Close"><svg class="icon"><use href="#i-down"/></svg></button>
      <button class="np-zone" data-zp-open aria-haspopup="dialog"></button>
      <details class="menu"><summary class="ib" aria-label="More"><svg class="icon"><use href="#i-more"/></svg></summary><div class="menu-pop" role="menu">
        <a role="menuitem" href="${albumHref(t.album_id)}">Open album</a><a role="menuitem" href="${artistHref(t.album_artist || t.artist)}">Open artist</a>
        ${many ? `<a role="menuitem" href="#/work/${encodeURIComponent(album.work_id)}">Versions side by side</a>` : ""}<a role="menuitem" href="#/queue">Queue</a></div></details>
    </div>
    <div class="np">
    <div class="np-covers ${behind.length ? "" : "one"}">${album ? cover(album, "l") + behind.map((v) => cover(verArt(v))).join("") : ""}</div>
    <div class="np-main">
      <div class="np-head"><div><h1 class="np-title">${esc(t.title)}</h1>
        <div class="np-artist">${artistLink(t.album_artist || t.artist)}${t.album_artist && t.artist !== t.album_artist ? `, ${esc(t.artist)}` : ""}<br>${albumLink(t.album_id, album?.work_title || t.album)}</div></div>
        ${many ? `<button class="np-ver" id="np-ver"><b>${esc(albumVer(album))}</b>Switch version</button>` : album ? `<span class="np-ver"><b>${esc(albumVer(album))}</b></span>` : ""}</div>
      ${z.error ? `<p class="lk-err np-err">${esc(z.error)}</p>` : ""}
      <canvas class="big-wave" id="np-wave" aria-label="Seek" role="slider" tabindex="0"></canvas>
      <div class="np-times"><span id="np-pos"></span><span id="np-dur"></span></div>
      ${z.compare ? `<button class="btn" id="np-cmp" style="margin-top:10px">Comparing versions: open</button>` : ""}
      <div class="np-ctl">
        <button id="np-prev" aria-label="Previous"><svg class="icon"><use href="#i-prev"/></svg></button>
        <button id="np-play" class="play" aria-label="${playing ? "Pause" : "Play"}"><svg class="icon"><use href="${playing ? "#i-pause" : "#i-play"}"/></svg></button>
        <button id="np-next" aria-label="Next"><svg class="icon"><use href="#i-next"/></svg></button>
        <button id="np-repeat" class="np-rep" aria-label="Repeat the queue" aria-pressed="${!!z.repeat}" title="Repeat the queue"><svg class="icon"><use href="#i-repeat"/></svg></button>
      </div>
      <div class="np-foot"><button class="np-zone" data-zp-open aria-haspopup="dialog"></button><div class="volbox" id="np-vol"></div></div>
      <details class="drawer np-signal" ${store.get("np-signal", false) ? "open" : ""}>
        <summary><span class="quality ${qcls}"><span class="lamp ${esc(sp.quality)}"></span>${esc([pathLabel(sp) || "Signal path", t.format].filter(Boolean).join(", "))}</span></summary>
        <div class="signal" style="--quality:${qcol}">
          <div class="node"><span>${esc(sp.source || t.format)}<small>Source file</small></span></div>
          ${(sp.steps || []).map((s) => `<div class="node"><span>${esc(s)}</span></div>`).join("")}
          <div class="node"><span>${esc(sp.output || z.name)}<small>${esc(z.name)}</small></span></div>
        </div>
      </details>
      <a class="np-next" href="#/queue" id="np-up" hidden></a>
    </div></div>`;
  bindScrub($("#np-wave"), () => zone()?.now_playing?.duration);
  $("#np-close").onclick = closeNow;
  $("#np-play").onclick = () => control("toggle");
  $("#np-prev").onclick = () => control("previous");
  $("#np-next").onclick = () => control("next");
  view.querySelectorAll("[data-zp-open]").forEach((b) => b.onclick = (e) => { e.stopPropagation(); openZonePanel(); });
  $("#np-repeat").onclick = () => control("repeat", !zone()?.repeat);
  $("#np-cmp") && ($("#np-cmp").onclick = openCompare);
  $("#np-ver")?.id && many && ($("#np-ver").onclick = () => openSwitch(album, t));
  bindSwipe(view.querySelector(".np-covers"));
  const sig2 = view.querySelector(".np-signal");
  sig2.addEventListener("toggle", () => store.set("np-signal", sig2.open));
  npLive(z);
  await peaksFor(t.id);
  renderPosition();
}
function closeNow() { S.depth > 0 ? history.back() : (location.hash = "#/library"); }
/* the parts of Now Playing that change without a new track */
let upKey = "";
async function npLive(z) {
  view.querySelectorAll("[data-zp-open]").forEach((b) => b.textContent = zoneLine(z));
  renderVolume($("#np-vol"), z);
  const el = $("#np-up");
  if (!el) return;
  const key = `${z.id}|${z.index}|${(z.queue || []).slice(z.index).join()}|${z.repeat}`;
  if (key !== upKey || !el.innerHTML) {
    upKey = key;
    const left = (z.queue || []).length - z.index - 1;
    if (left < 1) { el.hidden = false; el.innerHTML = `<span><small>Up next</small><b>Nothing: this is the last track</b></span><svg class="icon"><use href="#i-down"/></svg>`; return; }
    const q = await api(`/api/zones/${encodeURIComponent(z.id)}/queue`).catch(() => null);
    if (!q || upKey !== key || !$("#np-up")) return;
    const next = q.tracks.slice(q.index + 1), secs = next.reduce((n, t) => n + (t.duration || 0), 0);
    $("#np-up").hidden = false;
    $("#np-up").innerHTML = `<span><small>Up next${z.repeat ? ", going round" : `, ${pl(next.length, "track")}, ${longTime(secs)}`}</small><b>${esc(next[0]?.title || "")}</b></span><svg class="icon"><use href="#i-down"/></svg>`;
  }
}
const zoneLine = (z) => !z ? "Choose a zone" : [z.name, z.vol ? (z.muted ? "muted" : volText(z.vol, z.vol.value).replace("-", "−")) : ""].filter(Boolean).join(", ");

/* Carry on from the same moment in another version */
async function openSwitch(album, t) {
  const sheet = openSheet(`<h2 style="margin-top:0">Switch version</h2><p class="muted">${esc(t.title)} carries on from the same moment.</p><div id="sw" class="muted">Finding this song in the others…</div>`);
  sheet.setAttribute("aria-label", "Switch version");
  let w;
  try { w = await api(`/api/versions/${encodeURIComponent(album.work_id)}`); } catch (e) { return void ($("#sw") && ($("#sw").textContent = e.message)); }
  if (!$("#sw")) return;
  const row = w.matrix.find((r) => Object.values(r.cells).some((c) => c.track_id === t.id));
  const by = new Map(album.siblings.map((v) => [v.id, v]));
  $("#sw").classList.remove("muted");
  $("#sw").innerHTML = `<ul class="list">${w.versions.map((v) => {
    const s = by.get(v.id) || v, c = row?.cells[v.id], cur = c?.track_id === t.id;
    return `<li class="${cur ? "current" : ""}"><button class="lk-cand" ${c && !cur ? `data-to="${c.track_id}"` : "disabled"} style="${c ? "" : "opacity:.5"}">
      ${s.has_art ? `<img class="thumb" src="${art(v.id, "s", s.art_v)}" alt="">` : `<span class="thumb"></span>`}
      <span class="grow"><div><b>${esc(verName(s))}</b></div><div class="muted small">${esc([s.catalog, v.best_format, c?.dr != null ? `DR ${c.dr}` : ""].filter(Boolean).join(", "))}${c ? cur ? "" : c.cmp?.comparable && speedText(c.cmp, true) ? `, ${esc(speedText(c.cmp, true).toLowerCase())}` : "" : ", doesn't have this song"}</div></span>
      <span class="small">${cur ? "Playing" : ""}</span></button></li>`;
  }).join("")}</ul>${row && Object.keys(row.cells).length > 1 ? `<div class="actions"><button class="btn" id="sw-cmp">Compare by ear</button></div>` : ""}`;
  sheet.querySelectorAll("[data-to]").forEach((b) => b.onclick = async () => {
    closeZones();
    try { await api(`/api/zones/${encodeURIComponent(S.zoneId)}/switch`, { method: "POST", body: { track_id: +b.dataset.to } }); } catch (e) { toast(e.message); }
  });
  $("#sw-cmp") && ($("#sw-cmp").onclick = () => startCompare(w, row, album.id));
}

/* Swipe the cover to skip, as on most phones' players */
function bindSwipe(el) {
  let x0 = null, y0 = 0;
  el.style.touchAction = "pan-y";
  const inner = el.firstElementChild;
  el.addEventListener("pointerdown", (e) => { if (e.pointerType !== "mouse") { x0 = e.clientX; y0 = e.clientY; } });
  el.addEventListener("pointermove", (e) => { if (x0 != null && inner) inner.style.transform = `translateX(${(e.clientX - x0) * 0.6}px)`; });
  const end = (e) => {
    if (x0 == null) return;
    const dx = e.clientX - x0, dy = Math.abs(e.clientY - y0); x0 = null;
    if (inner) { inner.style.transition = "transform .18s"; inner.style.transform = ""; setTimeout(() => inner.style.transition = "", 200); }
    if (e.type === "pointerup" && Math.abs(dx) > 60 && Math.abs(dx) > dy) control(dx < 0 ? "next" : "previous");
  };
  el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end);
}

/* ---------------- settings ---------------- */
const THEMES = [
  { id: null, name: "System", note: "Follows your device", sw: ["#17191b", "#e6e8ea", "#f0b54a"] },
  { id: "dark", name: "Dark", note: "Neutral, near black", sw: ["#17191b", "#2b2f32", "#eceae4", "#f0b54a"] },
  { id: "light", name: "Light", note: "Archive grey", sw: ["#e6e8ea", "#f4f5f6", "#1b1e20", "#8a5600"] },
  { id: "vintage", name: "Vintage", note: "1970s keycaps", sw: ["#ddd3bf", "#4a463f", "#a1370a", "#22596a"] },
  { id: "oled", name: "OLED Black", note: "True black", sw: ["#000000", "#161616", "#e9e6e1", "#f0b54a"] },
];
function applyTheme(id) {
  if (id) document.documentElement.dataset.theme = id; else delete document.documentElement.dataset.theme;
  store.set("theme", id);
  themeColour();
  renderPosition();
}

/* Upsampling (Tonearm's DSD engine) for a player zone or a DSD-capable network renderer */
async function renderDsp(el, z) {
  if (!z) return;
  const [info, st] = await Promise.all([api("/api/dsp"), api(`/api/zones/${encodeURIComponent(z.id)}/dsp`)]);
  const upnp = z.kind === "upnp";
  const native = upnp ? (z.native_dsd ? [...info.rates] : []) : (z.details?.dsd_rates || []).map((r) => `DSD${Math.round(r / 44100)}`);
  if (!info.available) {
    el.innerHTML = `<p class="faint small" style="margin-top:8px">Upsampling: the engine (tonearm-dsp) isn't installed on the server.</p>`;
    return;
  }
  const cat = info.catalogue;
  const opt = (list, cur, label = (x) => x.name) => list.map((x) => `<option value="${esc(x.id)}" ${x.id === cur ? "selected" : ""}>${esc(label(x))}</option>`).join("");
  const rates = info.rates.map((r) => ({ id: r, name: native.includes(r) ? r : `${r} (not offered by this DAC)` }));
  const rateNote = upnp ? `<p class="faint small">Tonearm makes the DSD and streams it to ${esc(z.name)} as DFF files over the network: DSD256 needs about 23 Mbit/s and DSD512 about 45 Mbit/s, so a wired connection is best for DSD512. Pick a rate the renderer supports.</p>` : "";
  const f = cat.filters.find((x) => x.id === st.filter) || cat.filters[0];
  const m = cat.modulators.find((x) => x.id === st.modulator) || cat.modulators[0];
  const noise = m.noise_20k_db?.[st.dsd];
  el.innerHTML = `<details class="drawer dsp" ${st.enabled ? "open" : ""}>
    <summary><span class="d-title">Upsampling</span><span class="d-sum">${st.enabled ? `On: ${esc(st.dsd)}, ${esc(f.name)}, ${esc(m.name)}` : "Off: bit-perfect"}</span></summary>
    <form class="dsp-form">
      <label class="check"><input type="checkbox" name="enabled" ${st.enabled ? "checked" : ""}> Upsample PCM to DSD</label>
      ${native.length ? "" : upnp
        ? `<p class="lk-err">${esc(z.name)} doesn't list DSD among the formats it plays, so upsampling can't be used.</p>`
        : `<p class="lk-err">${esc(z.name)}'s current output doesn't play native DSD, so upsampling can't be used. Choose the DAC's ASIO driver as the output device.</p>`}
      <div class="two">
        <label class="field">Output rate<select name="dsd">${opt(rates, st.dsd)}</select></label>
        <label class="field">Headroom<select name="gain_db">${[0, -1, -3, -6].map((g) => `<option value="${g}" ${+st.gain_db === g ? "selected" : ""}>${g ? `${g} dB` : "None"}</option>`).join("")}</select></label>
      </div>
      ${rateNote}
      <label class="field">Filter<select name="filter">${opt(cat.filters, st.filter)}</select></label>
      <p class="faint small">${esc(f.about)}</p>
      <label class="field">Modulator<select name="modulator">${opt(cat.modulators, st.modulator)}</select></label>
      <p class="faint small">${esc(m.about)}${noise != null ? ` Designed noise to 20 kHz at ${esc(st.dsd)}: ${Math.round(noise)} dB.` : ""}</p>
      <p class="faint small">DSD files always play untouched. Headroom leaves space for peaks between the samples, which go over full scale on about half of modern masters. −3 dB is enough for nearly all of them; “None” is slightly louder but clips those peaks.</p>
    </form></details>`;
  const form = el.querySelector("form");
  form.onchange = async () => {
    const body = { enabled: form.enabled.checked, dsd: form.dsd.value, filter: form.filter.value, modulator: form.modulator.value, gain_db: +form.gain_db.value };
    try { await api(`/api/zones/${encodeURIComponent(z.id)}/dsp`, { method: "PUT", body }); toast(body.enabled ? "Upsampling updated" : "Upsampling off: bit-perfect"); }
    catch (e) { toast(e.message); }
    renderDsp(el, S.zones[z.id]);
  };
}

/* EQ and room correction for a zone: parametric bands, a convolution filter, preamp */
const EQ_TYPES = { peak: "Peak", lowshelf: "Low shelf", highshelf: "High shelf", lowpass: "Low pass", highpass: "High pass", notch: "Notch" };
function eqGraph(resp, preamp) {
  const W = 640, H = 200, padL = 34, padB = 20;
  const f = resp.freq, lo = Math.log10(20), hi = Math.log10(20000);
  const x = (fr) => padL + (Math.log10(fr) - lo) / (hi - lo) * (W - padL - 6);
  const curves = resp.db.map((c) => c.map((v) => (v == null ? null : v + (preamp || 0))));
  const vals = curves.flat().filter((v) => v != null);
  const top = Math.max(6, Math.ceil((Math.max(...vals, 0) + 1) / 6) * 6), bot = Math.min(-12, Math.floor((Math.min(...vals, 0) - 1) / 6) * 6);
  const y = (db) => 6 + (top - db) / (top - bot) * (H - padB - 6);
  const grid = [];
  for (let d = bot; d <= top; d += 6) grid.push(`<line x1="${padL}" x2="${W - 6}" y1="${y(d)}" y2="${y(d)}" class="${d === 0 ? "eq-zero" : "eq-grid"}"/><text x="${padL - 4}" y="${y(d) + 4}" class="eq-ax" text-anchor="end">${d > 0 ? "+" : ""}${d}</text>`);
  for (const fr of [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]) grid.push(`<line x1="${x(fr)}" x2="${x(fr)}" y1="6" y2="${H - padB}" class="eq-grid"/><text x="${x(fr)}" y="${H - 5}" class="eq-ax" text-anchor="middle">${fr >= 1000 ? fr / 1000 + "k" : fr}</text>`);
  const path = (c) => { let d = "", pen = false; c.forEach((v, i) => { if (f[i] < 20 || f[i] > 20000 || v == null) { pen = false; return; } d += `${pen ? "L" : "M"}${x(f[i]).toFixed(1)},${y(Math.max(bot, Math.min(top, v))).toFixed(1)}`; pen = true; }); return d; };
  const names = curves.length === 2 ? ["Left", "Right"] : curves.map((_, i) => `Channel ${i + 1}`);
  const same = curves.length > 1 && curves.every((c) => c.every((v, i) => Math.abs((v ?? 0) - (curves[0][i] ?? 0)) < 0.01));
  const lines = (same ? [curves[0]] : curves).map((c, i) => `<path d="${path(c)}" class="eq-line eq-c${i}"/>`).join("");
  const legend = same ? "" : `<div class="eq-legend">${names.map((n, i) => `<span><i class="eq-c${i}"></i>${esc(n)}</span>`).join("")}</div>`;
  return `<svg viewBox="0 0 ${W} ${H}" class="eq-svg" role="img" aria-label="Frequency response, including preamp">${grid.join("")}${lines}</svg>${legend}`;
}

async function renderEq(el, z) {
  if (!z) return;
  let v = await api(`/api/zones/${encodeURIComponent(z.id)}/eq`).catch(() => null);
  if (!v || !v.supported) { el.innerHTML = ""; return; }
  if (!v.available) { el.innerHTML = `<p class="faint small" style="margin-top:8px">EQ needs a newer DSP engine (tonearm-dsp) on the server: update Tonearm.</p>`; return; }
  let st = structuredClone(v.settings);
  let dirty = false;
  const id = encodeURIComponent(z.id);
  const sum = () => (v.active ? `On: ${[st.bands.filter((b) => b.on).length ? `${st.bands.filter((b) => b.on).length} bands` : "", st.convolution ? "room correction" : "", v.effective_preamp ? `${v.effective_preamp > 0 ? "+" : ""}${v.effective_preamp} dB` : ""].filter(Boolean).join(", ")}` : "Off");
  const filt = v.filters.find((x) => x.name === st.convolution);
  const bandRow = (b, i) => `<tr data-i="${i}">
      <td><input type="checkbox" data-k="on" ${b.on ? "checked" : ""} aria-label="Band ${i + 1} on"></td>
      <td><select data-k="type" aria-label="Type">${Object.entries(EQ_TYPES).map(([k, n]) => `<option value="${k}" ${k === b.type ? "selected" : ""}>${n}</option>`).join("")}</select></td>
      <td><input data-k="freq" type="number" min="5" max="40000" step="1" value="${b.freq}" aria-label="Frequency, Hz"></td>
      <td><input data-k="gain" type="number" min="-30" max="20" step="0.1" value="${b.gain}" aria-label="Gain, dB" ${["lowpass", "highpass", "notch"].includes(b.type) ? "disabled" : ""}></td>
      <td><input data-k="q" type="number" min="0.05" max="40" step="0.01" value="${b.q}" aria-label="Q"></td>
      <td><select data-k="channel" aria-label="Channel"><option value="">Both</option><option value="0" ${b.channel === 0 ? "selected" : ""}>Left</option><option value="1" ${b.channel === 1 ? "selected" : ""}>Right</option></select></td>
      <td><button type="button" class="icon-btn" data-del title="Remove band" aria-label="Remove band ${i + 1}">✕</button></td></tr>`;
  const draw = () => {
    el.innerHTML = `<details class="drawer dsp eq" ${st.enabled || el.dataset.open ? "open" : ""}>
    <summary><span class="d-title">EQ and room correction</span><span class="d-sum">${esc(sum())}</span></summary>
    <form class="dsp-form eq-form" onsubmit="return false">
      <label class="check"><input type="checkbox" name="enabled" ${st.enabled ? "checked" : ""}> Use EQ on ${esc(z.name)}</label>
      <div class="eq-graph">${eqGraph(v.response, v.effective_preamp)}</div>
      <div class="two">
        <label class="field">Preamp (dB)<input name="preamp" type="number" step="0.1" min="-30" max="12" value="${st.preamp}"></label>
        <label class="check" style="align-self:end"><input type="checkbox" name="auto_headroom" ${st.auto_headroom ? "checked" : ""}> Automatic headroom</label>
      </div>
      <p class="faint small">${st.auto_headroom && v.response.max_boost > 0 ? `The EQ boosts up to ${v.response.max_boost} dB, so the level is lowered by that much to avoid clipping. Total preamp: ${v.effective_preamp} dB.` : `Total preamp: ${v.effective_preamp} dB.`}</p>
      <div class="eq-bands-wrap"><table class="eq-bands"><thead><tr><th></th><th>Type</th><th>Hz</th><th>dB</th><th>Q</th><th>Channel</th><th></th></tr></thead>
        <tbody>${st.bands.map(bandRow).join("") || `<tr><td colspan="7" class="faint small">No bands yet.</td></tr>`}</tbody></table></div>
      <div class="eq-actions">
        <button type="button" class="btn" data-add>Add band</button>
        <details class="eq-import"><summary class="btn">Import from REW or AutoEQ</summary>
          <textarea rows="5" placeholder="Preamp: -6.2 dB&#10;Filter 1: ON PK Fc 105 Hz Gain -3.5 dB Q 1.41" aria-label="EQ text to import"></textarea>
          <button type="button" class="btn" data-import>Import (replaces the bands)</button></details>
      </div>
      <h4 class="eq-h">Room correction filter</h4>
      <label class="field">Filter<select name="convolution"><option value="">None</option>${v.filters.map((x) => `<option value="${esc(x.name)}" ${x.name === st.convolution ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select></label>
      ${filt ? `<p class="faint small">${filt.taps.toLocaleString()} taps at ${filt.rate / 1000} kHz (${filt.seconds} s), ${filt.channels === 1 ? "one channel, used for both" : `${filt.channels} channels`}; its ${filt.delay_ms} ms delay is compensated. Converted to each track's sample rate.</p>` : ""}
      <label class="btn file-btn">Upload a filter (WAV)<input type="file" accept=".wav,audio/wav" hidden data-upload></label>
      <p class="faint small">An impulse response from REW, Acourate, DRC-FIR or similar: mono for both channels, or one channel per speaker.</p>
      <div class="eq-apply"><button type="button" class="btn primary" data-apply ${dirty ? "" : "disabled"}>Apply</button>
        ${dirty ? `<span class="faint small">Not applied yet. Playback restarts from the same spot.</span>` : ""}</div>
      <p class="faint small">EQ runs in 64-bit float, before upsampling, or is dithered to the DAC's format. DSD files play untouched unless they're upsampled. While EQ is on, playback is no longer bit-perfect: the signal path shows it.</p>
    </form></details>`;
    bind();
  };
  let pv = null;
  const preview = () => {
    dirty = true;
    clearTimeout(pv);
    pv = setTimeout(async () => {
      try { const r = await api("/api/eq/response", { method: "POST", body: st }); v.response = r.response; v.effective_preamp = r.effective_preamp; } catch {}
      const open = el.querySelector("details.eq")?.open; el.dataset.open = open ? "1" : ""; const focus = document.activeElement?.closest?.("[data-i]") ? [document.activeElement.closest("[data-i]").dataset.i, document.activeElement.dataset.k] : null;
      draw();
      if (focus) el.querySelector(`[data-i="${focus[0]}"] [data-k="${focus[1]}"]`)?.focus();
    }, 250);
  };
  const bind = () => {
    const form = el.querySelector("form");
    el.querySelector("details.eq").ontoggle = (e) => { el.dataset.open = e.target.open ? "1" : ""; };
    form.enabled.onchange = () => { st.enabled = form.enabled.checked; preview(); };
    form.auto_headroom.onchange = () => { st.auto_headroom = form.auto_headroom.checked; preview(); };
    form.preamp.oninput = () => { st.preamp = +form.preamp.value || 0; preview(); };
    form.convolution.onchange = () => { st.convolution = form.convolution.value || null; preview(); };
    form.querySelectorAll("[data-i]").forEach((row) => {
      const b = st.bands[+row.dataset.i];
      row.querySelectorAll("[data-k]").forEach((inp) => {
        inp.oninput = inp.onchange = () => {
          const k = inp.dataset.k;
          b[k] = k === "on" ? inp.checked : k === "type" ? inp.value : k === "channel" ? (inp.value === "" ? null : +inp.value) : +inp.value;
          if (k === "type") { el.dataset.open = "1"; }
          preview();
        };
      });
      row.querySelector("[data-del]").onclick = () => { st.bands.splice(+row.dataset.i, 1); el.dataset.open = "1"; preview(); };
    });
    form.querySelector("[data-add]").onclick = () => { st.bands.push({ type: "peak", freq: 1000, gain: 0, q: 1, on: true, channel: null }); el.dataset.open = "1"; preview(); };
    form.querySelector("[data-import]").onclick = async () => {
      try {
        const r = await api("/api/eq/import", { method: "POST", body: form.querySelector(".eq-import textarea").value, raw: true });
        st.bands = r.bands.map((b) => ({ ...b, channel: null })); st.preamp = r.preamp;
        toast(`Imported ${r.bands.length} bands${r.skipped ? ` (${r.skipped} unsupported skipped)` : ""}`);
        el.dataset.open = "1"; preview();
      } catch (e) { toast(e.message); }
    };
    form.querySelector("[data-upload]").onchange = async (e) => {
      const file = e.target.files[0]; if (!file) return;
      toast(`Uploading ${file.name}…`);
      try {
        const r = await fetch(`/api/eq/filters?name=${encodeURIComponent(file.name)}`, { method: "PUT", body: file });
        const j = await r.json(); if (!r.ok) throw new Error(j.detail || "Upload failed");
        v.filters = [...v.filters.filter((x) => x.name !== j.name), j]; st.convolution = j.name;
        toast(`Filter added: ${j.taps.toLocaleString()} taps at ${j.rate / 1000} kHz`); el.dataset.open = "1"; preview();
      } catch (err) { toast(err.message); }
    };
    form.querySelector("[data-apply]").onclick = async () => {
      try {
        v = await api(`/api/zones/${id}/eq`, { method: "PUT", body: st });
        st = structuredClone(v.settings); dirty = false; el.dataset.open = "1";
        toast(v.active ? `EQ on ${z.name} applied` : `EQ off on ${z.name}`); draw();
      } catch (e) { toast(e.message); }
    };
  };
  draw();
}

/* Library scan and analysis progress: bars with percentage, counts and time left */
function fmtEta(s) {
  if (s == null) return "";
  if (s < 90) return "under 2 min left";
  if (s < 3600) return `about ${Math.round(s / 60)} min left`;
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return `about ${h} h${m ? ` ${m} min` : ""} left`;
}
function progressHTML(p, { idle = false } = {}) {
  if (!p) return "";
  const bar = (label, pct, detail, busy) => `<div class="prog" role="group" aria-label="${esc(label)}">
      <div class="prog-top"><span class="prog-label">${busy ? `<span class="spin"></span>` : ""}${esc(label)}</span>
        <span class="prog-pct">${pct == null ? "" : `${Math.floor(pct)}%`}</span></div>
      <div class="prog-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" ${pct == null ? "" : `aria-valuenow="${Math.floor(pct)}"`}>
        <div class="prog-fill ${pct == null ? "indet" : ""}" style="width:${pct == null ? 30 : Math.max(1, pct)}%"></div></div>
      <div class="prog-detail faint small">${esc(detail)}</div></div>`;
  const out = [];
  const sc = p.scan, an = p.analysis;
  if (sc.running) {
    if (sc.phase === "finding") out.push(bar("Scanning: finding files", sc.percent,
      `${sc.done.toLocaleString()} files found${sc.total ? ` (the library had ${sc.total.toLocaleString()} last time)` : ""}`, true));
    else if (sc.phase === "reading") out.push(bar("Scanning: reading tags", sc.percent,
      `${sc.done.toLocaleString()} of ${sc.total.toLocaleString()} new or changed files${sc.eta_s != null ? ` · ${fmtEta(sc.eta_s)}` : ""}`, true));
    else out.push(bar("Scanning: sorting albums and versions", null, "Almost done", true));
  }
  if (an.to_go > 0 && (an.running || an.waiting_for_scan || idle)) {
    const detail = an.waiting_for_scan ? `${an.to_go.toLocaleString()} tracks to go; starts when the scan finishes`
      : an.paused ? `${an.to_go.toLocaleString()} tracks to go; paused (TONEARM_ANALYSIS_WORKERS is 0)`
      : `${an.done.toLocaleString()} of ${an.total.toLocaleString()} tracks${an.per_min ? ` · ${an.per_min.toLocaleString()} a minute` : ""}${an.eta_s != null ? ` · ${fmtEta(an.eta_s)}` : ""}`;
    out.push(bar("Measuring waveforms and dynamic range", an.percent, detail, an.running));
  }
  return out.length ? `<div class="progs">${out.join("")}</div>` : "";
}
let progTimer = null;
function watchProgress(el, opts) {
  clearTimeout(progTimer);
  const tick = async () => {
    if (!el.isConnected) return;
    const p = await api("/api/progress").catch(() => null);
    if (!el.isConnected) return;
    el.innerHTML = progressHTML(p, opts);
    const busy = p && (p.scan.running || p.analysis.running || p.analysis.waiting_for_scan);
    progTimer = setTimeout(tick, busy ? 2000 : 15000);
  };
  tick();
}

/* In the Mac/Windows app's own window: which library server it uses */
async function renderAppServer() {
  const el = $("#app-server");
  const desk = window.pywebview?.api?.app_info;
  if (!el || !desk) return;
  const info = await window.pywebview.api.app_info();
  el.hidden = false;
  el.innerHTML = `<h2 style="margin-top:0">Library server</h2>
    <p class="muted" style="margin:0 0 8px">This app uses the library on <b>${esc(info.label)}</b>${info.server === "local" ? ", which it runs itself" : ""}.
      <span class="faint">Tonearm app ${esc(info.version || "")}</span></p>
    <div class="actions"><button class="btn" id="app-server-change">Change library server…</button></div>`;
  $("#app-server-change").onclick = async () => {
    const r = await window.pywebview.api.choose_server();
    if (r?.go) { location.href = r.go; return; }      // the new library server
    if (r) renderAppServer();
  };
}
window.addEventListener("pywebviewready", () => { if (location.hash.startsWith("#/settings")) renderAppServer(); });

/* Eversolo: its display follows the music; power on/off */
async function renderEversolo(el, z) {
  if (!z) return;
  const st = await api(`/api/zones/${encodeURIComponent(z.id)}/eversolo`).catch(() => null);
  if (!st) return;
  el.innerHTML = `<details class="drawer dsp"><summary><span class="d-title">Eversolo screen and power</span>
      <span class="d-sum">${st.screen_follow ? `Screen follows the music, off after ${st.screen_off_delay} s` : "Screen: left alone"}</span></summary>
    <form class="dsp-form" onsubmit="return false">
      <label class="check"><input type="checkbox" name="screen_follow" ${st.screen_follow ? "checked" : ""}> Turn the screen on when music plays, and off when it stops</label>
      <label class="field">Screen off after (seconds)<input type="number" name="screen_off_delay" min="0" max="3600" step="5" value="${st.screen_off_delay}"></label>
      <p class="faint small">While music plays, the screen is woken again at every track, so the Eversolo's own screensaver doesn't cut in mid-album.</p>
      <p class="faint small">Power: Tonearm turns ${esc(z.name)} off with its own power-off command, and on with Wake-on-LAN${z.power?.can_on ? "" : " (once it has seen it switched on, to learn its address)"}. Wake-on-LAN works over the Eversolo's <b>wired</b> network port only; on Wi-Fi it has to be switched on by hand.</p>
    </form></details>`;
  const f = el.querySelector("form");
  const save = async () => {
    try { await api(`/api/zones/${encodeURIComponent(z.id)}/eversolo`, { method: "PUT", body: { screen_follow: f.screen_follow.checked, screen_off_delay: +f.screen_off_delay.value } }); toast("Saved"); }
    catch (e) { toast(e.message); }
  };
  f.screen_follow.onchange = save;
  f.screen_off_delay.onchange = save;
}

/* AirPlay: a saved password ("Require password") and pairing with the code the device shows */
function airplaySummary(a) {
  const bits = [];
  if (a.has_password) bits.push("Password saved");
  else if (a.needs_password) bits.push("Asks for a password");
  if (a.paired) bits.push("Paired");
  else if (a.pairing === "Mandatory") bits.push("Needs pairing");
  return bits.join(", ") || "No password or pairing needed";
}

function renderAirplay(el, z) {
  if (!z || !z.airplay) return;
  const a = z.airplay;
  el.innerHTML = `<details class="drawer dsp"><summary><span class="d-title">AirPlay password and pairing</span>
      <span class="d-sum">${esc(airplaySummary(a))}</span></summary>
    <form class="dsp-form ap-form" onsubmit="return false">
      <label class="field">AirPlay password ${a.has_password ? `<span class="saved">Saved</span>` : ""}
        <input type="password" name="pw" autocomplete="off" placeholder="${a.has_password ? "Leave empty to keep the saved password" : "The password set on the device"}"></label>
      <div class="actions"><button class="btn" type="submit">Save password</button>
        ${a.has_password ? `<button class="btn ghost" type="button" data-ap="rm-pw">Remove password</button>` : ""}</div>
      <p class="faint small">Kept on the Tonearm server and only sent to ${esc(z.name)}; it's never shown again here.</p>
      <div class="actions"><button class="btn" type="button" data-ap="pair">${a.paired ? "Pair again" : "Pair with a code"}</button>
        ${a.paired ? `<button class="btn ghost" type="button" data-ap="unpair">Forget pairing</button>` : ""}</div>
      <p class="faint small">For an Apple TV, HomePod or speaker that shows a code on screen. Tonearm asks ${esc(z.name)} for a code, you type it here, and it's remembered so the code isn't asked for again.</p>
    </form></details>`;
  const f = el.querySelector("form"), url = `/api/zones/${encodeURIComponent(z.id)}/airplay`;
  const redraw = (info) => { z.airplay = { ...z.airplay, ...info }; renderAirplay(el, z); el.querySelector("details").open = true; };
  f.onsubmit = async () => {
    if (!f.pw.value) return toast("Type the password first");
    try { redraw(await api(url, { method: "PUT", body: { password: f.pw.value } })); toast("Password saved"); } catch (e) { toast(e.message); }
  };
  el.querySelector('[data-ap="rm-pw"]')?.addEventListener("click", async () => {
    try { redraw(await api(url, { method: "PUT", body: { password: null } })); toast("Password removed"); } catch (e) { toast(e.message); }
  });
  el.querySelector('[data-ap="unpair"]')?.addEventListener("click", async () => {
    try { redraw(await api(url, { method: "PUT", body: { forget_pairing: true } })); toast("Pairing forgotten"); } catch (e) { toast(e.message); }
  });
  el.querySelector('[data-ap="pair"]').onclick = () => openAirplayAuth(z, "pin");
}

/* The sheet that asks for the password or the on-screen code */
async function openAirplayAuth(z, want) {
  want = want || z.airplay?.prompt || "pin";
  const url = `/api/zones/${encodeURIComponent(z.id)}/airplay`;
  const retry = () => { closeZones(); if (z.queue?.length) api(`/api/zones/${encodeURIComponent(z.id)}/control`, { method: "POST", body: { action: "resume" } }).catch(() => {}); };
  if (want === "password") {
    const sheet = openSheet(`<h2 style="margin-top:0">AirPlay password for ${esc(z.name)}</h2>
      <p class="muted">${esc(z.name)} is set to require a password. Tonearm saves it so you're only asked once.</p>
      <form class="ap-ask" onsubmit="return false"><label class="field">Password<input type="password" name="pw" autocomplete="off" required></label>
        <div class="actions"><button class="btn primary" type="submit">Save and play</button><button class="btn ghost" type="button" data-x>Not now</button></div>
        <p class="faint small ap-msg" aria-live="polite"></p></form>`);
    const f = sheet.querySelector("form");
    f.pw.focus();
    sheet.querySelector("[data-x]").onclick = closeZones;
    f.onsubmit = async () => {
      try { await api(url, { method: "PUT", body: { password: f.pw.value } }); toast("Password saved"); retry(); }
      catch (e) { f.querySelector(".ap-msg").textContent = e.message; }
    };
    return;
  }
  const sheet = openSheet(`<h2 style="margin-top:0">Pair with ${esc(z.name)}</h2>
    <p class="muted ap-msg" aria-live="polite">Asking ${esc(z.name)} for a code…</p>
    <form class="ap-ask" onsubmit="return false" hidden><label class="field">Code shown on ${esc(z.name)}
        <input type="text" name="pin" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]*" maxlength="8" required></label>
      <div class="actions"><button class="btn primary" type="submit">Pair</button><button class="btn ghost" type="button" data-x>Cancel</button></div></form>`);
  const f = sheet.querySelector("form"), msg = sheet.querySelector(".ap-msg");
  const cancel = () => { api(`${url}/pair`, { method: "POST", body: { cancel: true } }).catch(() => {}); closeZones(); };
  sheet.querySelector("[data-x]").onclick = cancel;
  try {
    const r = await api(`${url}/pair`, { method: "POST", body: {} });
    msg.textContent = r.shows_code ? `Type the code ${z.name} is showing now. It's only good for this attempt.`
                                   : `${z.name} didn't show a code. If it has a fixed code (often on a sticker or in its app), type that.`;
    f.hidden = false; f.pin.focus();
  } catch (e) { msg.textContent = e.message; return; }
  f.onsubmit = async () => {
    msg.textContent = "Pairing…";
    try { await api(`${url}/pair`, { method: "POST", body: { pin: f.pin.value.trim() } }); toast(`Paired with ${z.name}`); retry(); }
    catch (e) { msg.textContent = e.message; f.hidden = true; }
  };
}

/* Streamers by IP address: for other subnets, blocked discovery, or to give a MAC for turning one on */
async function renderStreamers(el, list) {
  if (!el) return;
  list = list || await api("/api/streamers").catch(() => []);
  el.innerHTML = `<p class="muted" style="margin:0 0 10px">If a streamer isn't found (another subnet or VLAN, or a router that blocks discovery), add it by its IP address. The MAC address lets Tonearm turn it on; the Eversolo reports its own once it's been seen switched on.</p>
    ${list.length ? `<ul class="list">${list.map((x) => `<li>
      <svg class="icon"><use href="#i-speaker"/></svg>
      <span class="grow"><div>${esc(x.name || "Not found yet")}${x.manual ? ` <span class="faint small">· added by IP</span>` : ""}</div>
        <div class="faint" style="font-size:14px">${esc(x.ip || "")}${x.mac ? ` · MAC ${esc(x.mac)}` : " · MAC not known yet (needed to turn it on)"}${x.online ? "" : " · off or unreachable"}</div></span>
      ${x.manual ? `<button class="btn ghost small-btn" data-st-rm="${esc(x.ip)}">Remove</button>` : ""}</li>`).join("")}</ul>` : ""}
    <form class="st-add" onsubmit="return false">
      <label class="field">IP address<input type="text" name="ip" inputmode="decimal" placeholder="192.168.1.50" autocomplete="off" required></label>
      <label class="field">MAC address (optional)<input type="text" name="mac" placeholder="a8:b1:c2:d3:e4:f5" autocomplete="off"></label>
      <button class="btn" type="submit">Add streamer</button>
    </form>
    <p class="faint small st-msg" aria-live="polite"></p>`;
  const form = el.querySelector(".st-add"), msg = el.querySelector(".st-msg");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button");
    btn.disabled = true;
    msg.textContent = form.mac.value ? `Looking for it at ${form.ip.value} (waking it if it's off; up to a minute)…` : `Looking for it at ${form.ip.value}…`;
    try {
      const r = await api("/api/streamers", { method: "POST", body: { ip: form.ip.value.trim(), mac: form.mac.value.trim() || null } });
      if (r.found) toast(`Added ${r.name}`); else toast(r.message);
      renderStreamers(el, r.streamers);
    } catch (err) { msg.textContent = err.message; btn.disabled = false; }
  };
  el.querySelectorAll("[data-st-rm]").forEach((b) => b.onclick = async () => renderStreamers(el, await api(`/api/streamers/${encodeURIComponent(b.dataset.stRm)}`, { method: "DELETE" })));
}

const gb = (mb) => mb >= 1000 ? `${(mb / 1000).toFixed(mb >= 10000 ? 0 : 1)} GB` : `${Math.round(mb)} MB`;
async function renderSettings() {
  setNav("settings");
  const cur = store.get("theme", null);
  const st = await api("/api/stats");
  const md = await api("/api/metadata/settings");
  const L = st.library, sc = st.scan, an = st.analysis;
  const mf = await api("/api/music-folders");
  view.innerHTML = `<h1>Settings</h1>
    <div id="app-server" hidden></div>
    <h2 style="margin-top:0">Music folders</h2>
    <div id="mf-list">${foldersHTML(mf)}</div>
    ${mf.editable ? `<div class="actions"><button class="btn" id="mf-add">Add folder</button></div>`
      : `<p class="faint" style="font-size:14px">Set by the server's TONEARM_MUSIC setting (for example in docker-compose.yml), so they're changed there.</p>`}

    <h2>Appearance</h2>
    <div class="themes" role="radiogroup" aria-label="Theme">${THEMES.map((t) => `
      <button class="theme-opt" role="radio" aria-checked="${t.id === cur}" data-theme-id="${t.id ?? ""}">
        <span class="swatch" aria-hidden="true">${t.sw.map((c) => `<span style="background:${c}"></span>`).join("")}</span>
        <span><b>${t.name}</b><br><span class="faint" style="font-size:14px">${t.note}</span></span>
      </button>`).join("")}</div>
    <p class="faint" style="margin-top:8px;font-size:14px">Saved on this device.</p>

    <h2>Metadata sources</h2>
    <p class="muted" style="max-width:68ch">Used only when you press Find release on an album. Matches are suggestions you review; your files are never changed.</p>
    <form id="md-form" class="md-form">
      <label class="field">Discogs personal access token ${md.discogs_token ? `<span class="saved">Saved</span>` : ""}
        <input type="password" id="md-discogs" autocomplete="off" placeholder="${md.discogs_token ? "Leave empty to keep the saved token" : "Paste token"}">
        <span class="faint" style="font-size:13px">Free: discogs.com → Settings → Developers → Generate new token. Needed for Discogs search.</span></label>
      <label class="field">AcoustID application key ${md.acoustid_key ? `<span class="saved">Saved</span>` : ""}
        <input type="password" id="md-acoustid" autocomplete="off" placeholder="${md.acoustid_key ? "Leave empty to keep the saved key" : "Paste key"}">
        <span class="faint" style="font-size:13px">Free: acoustid.org/new-application. Enables Identify by audio${md.fingerprinting ? "" : ". Also needs Chromaprint's fpcalc installed on the server"}.</span></label>
      <label class="field">Contact email for MusicBrainz
        <input type="text" id="md-contact" value="${esc(md.contact)}" placeholder="you@example.com">
        <span class="faint" style="font-size:13px">MusicBrainz asks apps to identify who is calling. Sent only to MusicBrainz.</span></label>
      <div class="actions"><button class="btn primary" type="submit">Save</button>
        ${md.discogs_token || md.acoustid_key ? `<button class="btn ghost" type="button" id="md-clear">Remove saved keys</button>` : ""}<span class="saved" id="md-saved" role="status"></span></div>
    </form>

    <h2>Library</h2>
    <p>${pl(L.albums, "album")} in ${pl(L.works, "work")}, ${pl(L.tracks, "track")}${L.dsd_tracks ? `, ${L.dsd_tracks} in DSD` : ""}.
      ${L.multi_version_works === 1 ? "1 work has" : `${L.multi_version_works} works have`} more than one version.</p>
    <p class="muted">${sc.last && !sc.running ? `Last scanned ${new Date(sc.last * 1000).toLocaleString()}.` : ""}
      ${st.progress && !st.progress.analysis.to_go ? ` Waveforms and dynamic range measured for all ${L.tracks.toLocaleString()} tracks.` : ""}</p>
    <div id="lib-progress">${progressHTML(st.progress, { idle: true })}</div>
    ${st.ram_cache?.limit_mb ? `<p class="muted">Music held ready in the server's memory: ${pl(st.ram_cache.files, "track")}, ${gb(st.ram_cache.mb)} of the ${gb(st.ram_cache.limit_mb * 1.048576)} set aside.</p>` : ""}
    ${sc.offline?.length ? `<p style="color:var(--rose)">Not found during the last scan, so their albums were kept: ${sc.offline.map(esc).join(", ")}. Check the drive or share is mounted.</p>` : ""}
    <div class="actions">
      <button class="btn" id="rescan">Scan for changes</button>
      <button class="btn ghost" id="fullscan">Re-read all tags</button>
    </div>

    <h2>Zones</h2>
    ${Object.values(S.zones).length ? `<ul class="list">${Object.values(S.zones).map((z) => `<li>
      <svg class="icon"><use href="#${zoneIcon(z.kind)}"/></svg>
      <span class="grow"><div>${esc(z.name)}</div><div class="faint" style="font-size:14px">${zoneSubtitle(z)}</div>
        ${z.kind === "agent" && z.details?.devices?.length ? `<label class="field" style="margin-top:6px">Output device
          <select data-agent-dev="${esc(z.id)}">${z.details.devices.map((d) => `<option value="${esc(d.id)}" ${d.id === z.details.device ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select></label>` : ""}
        ${z.kind === "agent" || (z.kind === "upnp" && z.native_dsd) ? `<div class="dsp-panel" data-dsp-zone="${esc(z.id)}"></div>` : ""}
        ${z.kind === "agent" || z.kind === "upnp" ? `<div class="dsp-panel" data-eq-zone="${esc(z.id)}"></div>` : ""}
        ${z.vol ? `<div class="dsp-panel" data-vol-zone="${esc(z.id)}"></div>` : ""}
        ${z.power?.eversolo ? `<div class="dsp-panel" data-ev-zone="${esc(z.id)}"></div>` : ""}
        ${z.kind === "airplay" ? `<div class="dsp-panel" data-ap-zone="${esc(z.id)}"></div>` : ""}</span></li>`).join("")}</ul>` : ""}
    <p class="muted" style="margin-top:10px">Streamers and Apple TVs are found automatically; Windows and Mac players and phones join when Tonearm runs on them.</p>

    <h2>Streamers by IP address</h2>
    <div id="streamers"></div>`;
  view.querySelectorAll("[data-theme-id]").forEach((b) => b.onclick = () => {
    applyTheme(b.dataset.themeId || null);
    view.querySelectorAll("[data-theme-id]").forEach((x) => x.setAttribute("aria-checked", x === b ? "true" : "false"));
  });
  $("#mf-add") && ($("#mf-add").onclick = () => openFolderPicker(async (p) => {
    try { await saveFolders([...mf.folders.map((f) => f.path), p]); toast("Folder added; scanning"); renderSettings(); }
    catch (e) { toast(e.message); }
  }));
  view.querySelectorAll("[data-rmf]").forEach((b) => b.onclick = async () => {
    const keep = mf.folders.filter((_, i) => i !== +b.dataset.rmf).map((f) => f.path);
    try { await saveFolders(keep); toast("Folder removed from the library"); renderSettings(); } catch (e) { toast(e.message); }
  });
  renderStreamers($("#streamers"));
  view.querySelectorAll("[data-ev-zone]").forEach((el) => renderEversolo(el, S.zones[el.dataset.evZone]));
  view.querySelectorAll("[data-ap-zone]").forEach((el) => renderAirplay(el, S.zones[el.dataset.apZone]));
  view.querySelectorAll("[data-dsp-zone]").forEach((el) => renderDsp(el, S.zones[el.dataset.dspZone]));
  view.querySelectorAll("[data-eq-zone]").forEach((el) => renderEq(el, S.zones[el.dataset.eqZone]));
  view.querySelectorAll("[data-vol-zone]").forEach((el) => renderVolumePanel(el, S.zones[el.dataset.volZone]));
  view.querySelectorAll("[data-agent-dev]").forEach((sel) => sel.onchange = async () => {
    await api(`/api/zones/${encodeURIComponent(sel.dataset.agentDev)}/control`, { method: "POST", body: { action: "device", value: sel.value } });
    toast("Output device changed");
  });
  $("#md-form").onsubmit = async (e) => {
    e.preventDefault();
    const body = { contact: $("#md-contact").value.trim() };
    if ($("#md-discogs").value.trim()) body.discogs_token = $("#md-discogs").value.trim();
    if ($("#md-acoustid").value.trim()) body.acoustid_key = $("#md-acoustid").value.trim();
    await api("/api/metadata/settings", { method: "PUT", body });
    toast("Metadata settings saved"); renderSettings();
  };
  $("#md-clear") && ($("#md-clear").onclick = async () => {
    await api("/api/metadata/settings", { method: "PUT", body: { discogs_token: "", acoustid_key: "" } });
    toast("Saved keys removed"); renderSettings();
  });
  $("#rescan").onclick = async () => { await api("/api/scan", { method: "POST" }); toast("Scanning for changes"); watchProgress($("#lib-progress"), { idle: true }); };
  $("#fullscan").onclick = async () => { await api("/api/scan?full=true", { method: "POST" }); toast("Re-reading every file's tags"); watchProgress($("#lib-progress"), { idle: true }); };
  watchProgress($("#lib-progress"), { idle: true });
  renderAppServer();
}

/* ---------------- router ---------------- */
let searchTimer;
$("#q").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { const q = e.target.value.trim(), on = location.hash.startsWith("#/search");
    if (!q) { if (on) S.depth > 0 ? history.back() : (location.hash = "#/library"); return; }
    const to = `#/search/${encodeURIComponent(q)}`;
    on ? location.replace(to) : (location.hash = to);       // one step back leaves the search, however much was typed
  }, 200);
});
$("#q-open").onclick = () => { document.body.classList.add("searching"); $("#q").focus(); };
$("#q").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.target.value = ""; document.body.classList.remove("searching"); e.target.blur(); } });
$("#q").addEventListener("blur", (e) => { if (!e.target.value) document.body.classList.remove("searching"); });

const shrug = (e) => {
  if (e === GONE) return;
  view.innerHTML = `<div class="empty"><h2>This page didn't load</h2><p>${esc(e.message)}</p><p>Check that Tonearm Core is running, then reload.</p></div>`;
};
async function draw() {
  const [, page, arg] = location.hash.replace(/^#\/?/, "#/").split("/");
  const a = arg ? decodeURIComponent(arg) : "";
  try {
    if (page === "album") await renderAlbum(a);
    else if (page === "work") await renderWork(a);
    else if (page === "artists") await renderArtists();
    else if (page === "artist") await renderLibrary(a);
    else if (page === "versions") await renderVersionsIndex();
    else if (page === "queue") await renderQueue();
    else if (page === "now") await renderNow();
    else if (page === "zones") await renderZones();
    else if (page === "library") await renderLibrary();
    else if (page === "search") await renderSearch(a);
    else if (page === "settings") await renderSettings();
    else await renderHome();
  } catch (e) { shrug(e); }
}
/* Going back to a page puts it back as you left it: same place, same versions fanned out. */
history.scrollRestoration = "manual";
const places = new Map();        // history entry -> { y, shown, fan }
let place = null;
addEventListener("scroll", () => { if (place && !S.leaving) Object.assign(place, { y: scrollY, shown: S.shown, fan: S.fan }); }, { passive: true });
async function route() {
  const key = history.state?.tk, back = key != null && places.has(key);
  const id = key ?? `${Date.now()}-${Math.random()}`;
  if (key == null) history.replaceState({ ...history.state, tk: id, depth: S.depth = place ? (S.depth || 0) + 1 : 0 }, "");
  else S.depth = history.state.depth || 0;
  if (place) Object.assign(place, { fan: S.fan });
  const was = back ? places.get(key) : { y: 0 };
  places.set(id, place = was);
  S.nav++; S.leaving = true; S.editing = false;
  S.shown = was.shown || 0; S.fan = was.fan || null;
  if (!location.hash.startsWith("#/search")) document.body.classList.remove("searching");
  updateBack(); closeZonePanel();
  const seq = S.nav, y = was.y || 0;
  await draw();
  if (S.nav !== seq) return;
  scrollTo(0, y);
  S.leaving = false;
}
/* the same page again with whatever is new, without moving it */
async function refresh() { if (!midEdit()) await draw(); }
addEventListener("hashchange", route);

/* Back: the desktop app has no browser toolbar, so pages below the three
   sections get a back button. */
function updateBack() {
  const b = $("#back");
  if (b) b.hidden = !/^#\/(album|artist|artists|work|search|queue|zones|settings|now)\b/.test(location.hash);
}
document.addEventListener("click", (e) => {
  if (e.target.closest("#back")) { S.depth > 0 ? history.back() : (location.hash = /^#\/(album|artists?)\b/.test(location.hash) ? "#/library" : "#/"); }
});
document.addEventListener("keydown", (e) => {
  if (e.altKey && e.key === "ArrowLeft") history.back();
  if (e.altKey && e.key === "ArrowRight") history.forward();
});

// Space plays and pauses, / searches, wherever nothing is being typed or pressed
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest("input, textarea, select, button, summary, [contenteditable], [tabindex='0']")) {
    if (!(e.key === " " && e.target.closest("#sheet .cmp-v"))) return;
  }
  if (e.key === " ") { e.preventDefault(); if (!e.repeat) control("toggle"); }
  if (e.key === "/") { e.preventDefault(); document.body.classList.add("searching"); $("#q").focus(); }
});
$("#t-q").addEventListener("click", (e) => { if (zone()?.compare) { e.stopPropagation(); openCompare(); } });

(async function init() {
  applyTheme(store.get("theme", null));
  try { const s = await api("/api/stats"); S.stats = s.library; S.media = s.source_media; } catch {}
  connect();
  route();
  updateBack();
})();
