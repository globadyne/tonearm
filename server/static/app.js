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
  peaks: new Map(), verify: {}, lib: store.get("lib", { fmt: "", sort: "artist", group: false }),
};

async function api(path, opts = {}) {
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
/* "artist — album" for a track: both clickable (the artist page uses the album artist) */
const trackSub = (t) => `${artistLink(t.album_artist || t.artist)}${t.album ? ` — ${albumLink(t.album_id, t.album)}` : ""}`;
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
$("#t-zone").onclick = () => openZones();
$("#t-volchip").onclick = (e) => { e.stopPropagation(); openZonePanel(); };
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

function cssVar(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }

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
  const played = cssVar("--amber"), rest = cssVar("--wave-bg");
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
  $("#t-artist").innerHTML = t ? trackSub(t) : z ? esc(z.name) : "Tap the speaker icon to choose a zone";
  // problems at the endpoint (device refused a format, player not responding) show here
  $("#t-artist").classList.toggle("t-error", !!z?.error);
  if (z?.error) $("#t-artist").textContent = z.error;
  const img = $("#t-art");
  if (t?.album_id) { img.src = art(t.album_id); img.style.visibility = ""; img.onerror = () => img.style.visibility = "hidden"; }
  else img.removeAttribute("src");
  const playing = z?.state === "playing" || z?.state === "buffering";
  $("#b-play use").setAttribute("href", playing ? "#i-pause" : "#i-play");
  $("#b-play").setAttribute("aria-label", playing ? "Pause" : "Play");
  const npPlay = $("#np-play");
  if (npPlay) { npPlay.querySelector("use").setAttribute("href", playing ? "#i-pause" : "#i-play"); npPlay.setAttribute("aria-label", playing ? "Pause" : "Play"); }
  const sp = z?.signal_path;
  $("#t-q").innerHTML = sp ? `<span class="lamp ${esc(sp.quality)}"></span>${esc(pathLabel(sp))}` : "";
  renderVolume($("#t-vol"), z);
  renderChips(z);
  renderPosition();
  if (t && t.id !== lastWaveTrack) { lastWaveTrack = t.id; await peaksFor(t.id); renderPosition(); }
}
const pathLabel = (sp) => qualityLabel(sp?.quality) + (sp?.verified && sp.quality === "bit-perfect" ? ", verified" : "");
const qualityLabel = (q) => ({ "bit-perfect": "Bit-perfect", lossless: "Lossless", converted: "Converted", upsampled: "Upsampled", eq: "EQ", compare: "Comparing" }[q] || "");

/* ---------- the bar's zone and volume chips, and the zone panel (as Roon) ---------- */
function volShort(v) {
  if (!v || v.value == null) return "";
  return v.unit === "dB" ? (Math.round(v.value * 10) / 10).toFixed(Math.abs(v.step) < 1 ? 1 : 0) : String(Math.round(v.value));
}
function renderChips(z) {
  const zc = $("#t-zone"), vc = $("#t-volchip");
  if (!zc) return;
  zc.querySelector("use").setAttribute("href", "#" + zoneIcon(z?.kind));
  $("#t-zone-name").textContent = z ? z.name : "Choose zone";
  zc.title = z ? `Playing to ${z.name}. Choose another zone` : "Choose a zone";
  const v = z?.vol;
  vc.hidden = !z;
  $("#t-vol-n").textContent = v ? (z.muted ? "Muted" : volShort(v)) : "";
  vc.classList.toggle("muted", !!z?.muted);
  vc.title = v ? `Volume ${volText(v, v.value)}` : "Zone controls";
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
      <span class="faint small">${esc(z.details?.model || "")}</span>${powerLabel(z) ? `<span class="faint small">· ${esc(powerLabel(z))}</span>` : ""}</div>${actions}<div class="zp-body">${body}</div>`;
  bindZonePanel(el, z);
}

function bindZonePanel(el, z) {
  const id = encodeURIComponent(z.id);
  el.querySelectorAll("[data-zp]").forEach((b) => b.onclick = async (e) => {
    const a = b.dataset.zp;
    if (a === "settings") { closeZonePanel(); return; }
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
  if (el && !el.hidden && !path.includes(el) && !path.some((n) => n.id === "t-volchip")) closeZonePanel();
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
    const { art_v } = await api(`/api/album/${encodeURIComponent(albumId)}/art`, { method: "PUT", body: { source } });
    closeZones(); toast(source ? "Cover updated" : "Back to the automatic pick");
    view.querySelectorAll(".album-head .cover").forEach((img) => { if (img.tagName === "IMG") img.src = art(albumId, "l", art_v); });
    if (!view.querySelector(".album-head img.cover")) route();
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
        renderVolume($("#np-vol"), m.zone); renderVolume($("#sheet-vol"), m.zone);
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
      S.stats = m.stats; railStats();
      // a scan finished: refresh library-style pages so new albums appear without a reload
      if (/^(#\/?)?$|^#\/(library|versions|artists)\b/.test(location.hash) && !document.querySelector(".sheet.open")) route();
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
  view.innerHTML = `<h1 style="margin:10px 0 4px">Zones</h1>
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
  const mf = await api("/api/music-folders").catch(() => null);
  if (mf && mf.setup_needed) return renderSetup(mf);
  view.innerHTML = `<div class="home-head"><h1>${greeting()}</h1><p class="synopsis muted" id="synopsis">Loading…</p><div id="home-status"></div></div>
    <section class="home-sec"><div class="shelf-head"><h2>Active zones</h2><a class="link-btn" href="#/zones">All zones</a></div><div id="home-zones"></div></section>
    <div id="home-shelves"></div>
    <section class="home-sec"><div class="shelf-head"><h2>Your library</h2><a class="link-btn" href="#/library">Open library</a></div><div id="home-lib" class="stat-tiles"></div></section>`;
  renderHomeZones();
  const h = await api("/api/home").catch(() => null);
  if (!h || !$("#synopsis")) return;
  const w = h.week, L = h.library;
  const bits = [`<span id="syn-zones"></span>`];
  bits.push(w.added ? `${pl(w.added, "album")} added this week${w.new_versions ? `, ${w.new_versions} of them new versions` : ""}` : "No new albums this week");
  if (w.hours) bits.push(`${w.hours} h listened`);
  $("#synopsis").innerHTML = bits.join(" · ");
  renderHomeZones();
  $("#home-status").innerHTML = progressHTML(h.progress);
  watchProgress($("#home-status"));
  const shelf = (title, list, more) => list.length ? `<section class="home-sec shelf" aria-label="${esc(title)}">
      <div class="shelf-head"><h2>${esc(title)}</h2>${more || ""}</div>
      <div class="shelf-row">${list.map(albumCard).join("")}</div></section>` : "";
  $("#home-shelves").innerHTML =
    shelf("New versions", h.new_versions,
      `<span class="faint small">Another copy of something you already have</span><a class="link-btn" href="#/versions">Compare</a>`) +
    shelf("Recently added", h.added, `<button class="link-btn" id="see-added">See all</button>`) +
    shelf("Recently played", h.played);
  const see = $("#see-added");
  if (see) see.onclick = () => { S.lib.sort = "added"; S.lib.fmt = ""; store.set("lib", S.lib); location.hash = "#/library"; };
  const hours = Math.round((L.seconds || 0) / 3600);
  const tile = (n, label, href) => `<a class="stat-tile" href="${href}"><b>${(n || 0).toLocaleString()}</b><span>${label}</span></a>`;
  $("#home-lib").innerHTML = tile(L.albums, L.albums === 1 ? "album" : "albums", "#/library") +
    tile(L.works, L.works === 1 ? "work" : "works", "#/library") +
    tile(L.multi_version_works, "with several versions", "#/versions") +
    tile(L.artists, L.artists === 1 ? "artist" : "artists", "#/artists") +
    tile(L.dsd_tracks, "DSD tracks", "#/library") +
    tile(hours, hours === 1 ? "hour of music" : "hours of music", "#/library");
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
}

async function railStats() {
  try {
    if (!S.stats) S.stats = (await api("/api/stats")).library;
    const s = S.stats;
    $("#rail-stats").innerHTML = `${pl(s.albums, "album")} in ${pl(s.works, "work")}<br>${s.multi_version_works} with several versions<br>${pl(s.tracks, "track")}, ${pl(Math.round((s.seconds || 0) / 3600), "hour")}`;
  } catch {}
}

/* ---------------- views ---------------- */
// close open overflow menus on an outside click or Escape
document.addEventListener("click", (e) => document.querySelectorAll("details.menu[open]").forEach((m) => { if (!m.contains(e.target)) m.open = false; }));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll("details.menu[open]").forEach((m) => m.open = false); });

function setNav(name) {
  document.body.classList.toggle("on-now", name === "now");   // the big player replaces the bar
  document.querySelectorAll("[data-nav]").forEach((a) =>
    a.dataset.nav === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
}

function albumCard(a) {
  const many = a.versions > 1;
  return `<div class="card">
    <a class="card-art" href="${albumHref(a.id)}" aria-label="${esc(a.title)}, ${esc(a.album_artist)}">${cover(a)}${many ? `<span class="stack-badge">${a.versions} versions</span>` : ""}</a>
    <a class="t" href="${albumHref(a.id)}" tabindex="-1">${esc(a.title)}</a>
    ${artistLink(a.album_artist, "a")}
    <div class="m">${fmtChip(a.best_format)}${a.source_media ? `<span>${esc(a.source_media.split(" → ").pop())}</span>` : ""}${a.year ? `<span>${a.year}</span>` : ""}</div>
  </div>`;
}

async function renderLibrary(artist) {
  setNav(artist ? "artists" : "lib");
  if (!artist) {
    const mf = await api("/api/music-folders").catch(() => null);
    if (mf && mf.setup_needed) return renderSetup(mf);
  }
  const L = S.lib;
  const qs = new URLSearchParams({ sort: L.sort, group: L.group });
  if (L.fmt) qs.set("fmt", L.fmt);
  if (artist) qs.set("artist", artist);
  const artistName = artist ? (await api(`/api/artist/${encodeURIComponent(artist)}`).catch(() => ({ name: artist }))).name : null;
  const showShelves = false;          // shelves live on the Home page
  view.innerHTML = `<h1 style="margin:10px 0 4px">${artist ? esc(artistName) : "Library"}</h1>
    ${showShelves ? `<div id="shelves"></div><h2 class="all-albums">All albums</h2>` : ""}
    <div class="toolbar">
      <div class="seg" role="group" aria-label="Filter">
        ${[["", "All"], ["hires", "Hi-res"], ["dsd", "DSD"], ["multi", "Several versions"]].map(([v, l]) =>
          `<button data-fmt="${v}" aria-pressed="${L.fmt === v}">${l}</button>`).join("")}
      </div>
      <label class="sr" for="sort">Sort</label>
      <select id="sort" style="width:auto">${[["artist", "Artist"], ["title", "Title"], ["year", "Year"], ["added", "Recently added"]].map(([v, l]) =>
        `<option value="${v}" ${L.sort === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <label class="check"><input type="checkbox" id="group" ${L.group ? "checked" : ""}> One per work</label>
    </div>
    <div class="grid" id="grid"><p class="muted">Loading…</p></div>`;
  view.querySelectorAll("[data-fmt]").forEach((b) => b.onclick = () => { L.fmt = b.dataset.fmt; store.set("lib", L); renderLibrary(artist); });
  $("#sort").onchange = (e) => { L.sort = e.target.value; store.set("lib", L); renderLibrary(artist); };
  $("#group").onchange = (e) => { L.group = e.target.checked; store.set("lib", L); renderLibrary(artist); };
  if (showShelves) renderShelves($("#shelves"));
  const albums = await api("/api/albums?" + qs);
  if (albums.length) return renderProgressive($("#grid"), albums, albumCard);
  $("#grid").innerHTML = albums.length ? ""
    : `<div class="empty"><h2>No albums yet</h2><p>${S.stats?.tracks === 0 || !S.stats ? "Tonearm is scanning your music folders. Albums appear as they're found." : "Nothing matches this filter."}</p></div>`;
}

/* Recently played and recently added, as rows that scroll sideways */
async function renderShelves(el) {
  const h = await api("/api/home").catch(() => null);
  if (!h || !el.isConnected) return;
  const shelf = (title, list, more) => list.length ? `<section class="shelf" aria-label="${esc(title)}">
      <div class="shelf-head"><h2>${esc(title)}</h2>${more || ""}</div>
      <div class="shelf-row">${list.map(albumCard).join("")}</div></section>` : "";
  el.innerHTML = shelf("Recently played", h.played) +
    shelf("Recently added", h.added, `<button class="link-btn" id="see-added">See all</button>`);
  const see = el.querySelector("#see-added");
  if (see) see.onclick = () => { S.lib.sort = "added"; S.lib.fmt = ""; store.set("lib", S.lib); location.hash = "#/library"; };
  if (!h.played.length && !h.added.length) el.nextElementSibling?.remove();   // no "All albums" heading on an empty library
}

/* Large libraries: render cards in pages as the user scrolls, so 10,000 albums
   don't build 10,000 DOM nodes up front. */
function renderProgressive(container, items, fn, page = 150) {
  let n = 0;
  container.innerHTML = "";
  const sentinel = document.createElement("div");
  sentinel.style.gridColumn = "1 / -1";
  const more = () => {
    container.insertAdjacentHTML("beforeend", items.slice(n, n + page).map(fn).join(""));
    n += page;
    container.appendChild(sentinel);
    if (n >= items.length) { io.disconnect(); sentinel.remove(); }
  };
  const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && more(), { rootMargin: "1200px" });
  more();
  if (n < items.length) io.observe(sentinel);
}

async function renderArtists() {
  setNav("artists");
  const list = await api("/api/artists");
  view.innerHTML = `<h1 style="margin:10px 0 16px">Artists</h1><ul class="list">${list.map((a) => `
    <li><a class="grow" href="#/artist/${encodeURIComponent(a.key)}" style="display:flex;gap:12px;align-items:center">
      ${a.art ? `<img class="thumb" src="${art(a.art)}" alt="" loading="lazy">` : `<span class="thumb"></span>`}
      <span class="grow"><div>${esc(a.name)}</div><div class="faint" style="font-size:14px">${a.works} ${a.works === 1 ? "work" : "works"}${a.albums > a.works ? `, ${a.albums} versions` : ""}</div></span></a></li>`).join("")}</ul>`;
}

function verifyHTML(id) {
  const r = S.verify[id];
  if (!r) return `<span data-verify="${id}"></span>`;
  const label = { ok: "Verified", mismatch: "Checksum mismatch", error: "Decode error", decodes: "Decodes cleanly", running: "Checking…" }[r.status];
  const cls = r.status === "ok" || r.status === "decodes" ? "ok" : r.status === "running" ? "" : "bad";
  return `<span class="verify ${cls}" data-verify="${id}" title="${esc(r.detail || r.actual || "")}">${label}</span>`;
}

async function renderAlbum(id) {
  setNav("lib");
  const a = await api(`/api/album/${encodeURIComponent(id)}`);
  const c = a.curation;
  const discs = new Set(a.tracks.map((t) => t.disc_no)).size > 1;
  let lastDisc = null;
  const rows = a.tracks.map((t, i) => {
    let head = "";
    if (discs && t.disc_no !== lastDisc) { lastDisc = t.disc_no; head = `<tr class="disc"><td colspan="5">Disc ${t.disc_no}</td></tr>`; }
    const mixed = new Set(a.tracks.map((x) => x.format)).size > 1;
    return head + `<tr data-track="${t.id}" data-i="${i}">
      <td class="n">${t.track_no ?? ""}</td>
      <td class="ti">${esc(t.title)}${t.artist !== a.album_artist ? `<small>${esc(t.artist)}</small>` : ""}</td>
      <td class="r hide-s">${mixed ? fmtChip(t.format) : ""} ${t.dr != null ? `DR${t.dr}` : ""}</td>
      <td class="r">${verifyHTML(t.id)}</td>
      <td class="r">${time(t.duration)}</td></tr>`;
  }).join("");
  const folders = (a.folders || "").split("\n").filter(Boolean);
  const provBits = [c.source_media, c.mastering?.engineer && `mastered by ${c.mastering.engineer}`,
    c.pressing?.catalog, c.transfer?.by && `transfer by ${c.transfer.by}`].filter(Boolean);
  view.innerHTML = `
    <div class="album-head" style="${a.has_art ? `--hero:url('${art(a.id, "s", a.art_v || "")}')` : ""}">
      <div class="cover-wrap">${cover(a, "l")}</div>
      <div class="album-info">
        <h1>${esc(a.title)}</h1>
        <div class="album-artist"><a href="#/artist/${encodeURIComponent(a.artist_key || a.album_artist)}">${esc(a.album_artist)}</a></div>
        <div class="facts">
          ${fmtChip(a.best_format)}
          ${a.year ? `<span>${a.year}${a.original_year && a.original_year !== a.year ? ` <span class="faint">(orig. ${a.original_year})</span>` : ""}</span>` : ""}
          ${a.label ? `<span>${esc(a.label)}${a.catalog ? ` <span class="faint">${esc(a.catalog)}</span>` : ""}</span>` : a.catalog ? `<span>${esc(a.catalog)}</span>` : ""}
          ${a.dr != null ? `<span>DR${a.dr}</span>` : ""}
          <span>${pl(a.track_count, "track")}, ${time(a.duration)}</span>
        </div>
        ${lineageHTML(c.lineage)}
        <div class="actions">
          <button class="btn primary" id="a-play"><svg class="icon"><use href="#i-play"/></svg>Play</button>
          <button class="btn" id="a-next">Play next</button>
          <button class="btn" id="a-add">Add to queue</button>
          ${a.versions > 1 ? `<a class="btn" href="#/work/${encodeURIComponent(a.work_id)}"><svg class="icon"><use href="#i-vers"/></svg>${a.versions} versions</a>` : ""}
          <details class="menu">
            <summary class="btn ghost" aria-label="More actions"><svg class="icon"><use href="#i-more"/></svg></summary>
            <div class="menu-pop" role="menu">
              <button role="menuitem" id="a-lookup">Find release…</button>
              <button role="menuitem" id="a-art">Change cover…</button>
              <button role="menuitem" id="a-verify">Verify integrity</button>
            </div>
          </details>
        </div>
      </div>
    </div>
    <table class="tracks" aria-label="Tracks"><tbody>${rows}</tbody></table>

    <details class="drawer" id="prov-drawer">
      <summary><span class="d-title">Provenance</span><span class="d-sum">${esc(provBits.join(" · ") || "Add source, mastering, pressing and transfer details")}</span></summary>
      <form class="prov" id="prov">${provForm(c)}</form>
    </details>
    <details class="drawer">
      <summary><span class="d-title">Files and location</span><span class="d-sum">${pl(folders.length, "folder")}${a.sidecars ? `, ${pl(a.sidecars, "extra file")}` : ""}</span></summary>
      <ul class="list">${folders.map((f) => `<li><span class="grow" style="overflow-wrap:anywhere">${esc(f)}</span></li>`).join("")}</ul>
      ${folders.length > 1 ? `<p class="faint small">This release is spread across ${folders.length} folders and has been assembled from its tags.</p>` : ""}
      ${a.sidecars ? `<div id="sidecars" class="muted">Loading…</div>` : ""}
    </details>`;

  const menu = view.querySelector("details.menu");
  menu.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => menu.open = false));
  view.querySelectorAll("tr[data-track]").forEach((tr) => tr.onclick = () => play({ album_id: a.id, index: +tr.dataset.i }));
  $("#a-play").onclick = () => play({ album_id: a.id });
  $("#a-next").onclick = async () => { await queueOp({ op: "next", album_id: a.id }); toast("Playing next"); };
  $("#a-add").onclick = async () => { await queueOp({ op: "add", album_id: a.id }); toast("Added to queue"); };
  $("#a-verify").onclick = async () => {
    await api(`/api/album/${encodeURIComponent(a.id)}/verify`, { method: "POST" });
    toast("Checking every track against its stored checksum");
  };
  bindProv(a.id, c);
  $("#a-art").onclick = () => openArtPicker(a.id);
  $("#a-lookup").onclick = () => openLookup(a.id);
  markPlaying();
  if (a.sidecars) {
    const files = await api(`/api/album/${encodeURIComponent(a.id)}/sidecars`);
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
      const rec = await api(`/api/album/${encodeURIComponent(albumId)}/curation`, { method: "PUT", body: data });
      $("#saved").textContent = "Saved";
      const lin = view.querySelector(".album-head .lineage");
      const html = lineageHTML(rec.lineage);
      if (lin) lin.outerHTML = html || ""; else view.querySelector(".album-head .actions").insertAdjacentHTML("beforebegin", html);
      setTimeout(() => $("#saved") && ($("#saved").textContent = ""), 2500);
    } catch (err) { $("#saved").textContent = `Not saved: ${err.message}`; }
  };
}

async function renderVersionsIndex() {
  setNav("versions");
  const albums = await api("/api/albums?fmt=multi&sort=artist");
  const works = new Map();
  for (const a of albums) { if (!works.has(a.work_id)) works.set(a.work_id, []); works.get(a.work_id).push(a); }
  view.innerHTML = `<h1 style="margin:10px 0 4px">Versions</h1>
    <p class="muted" style="margin-bottom:18px">Works you have in more than one version: different masterings, media, transfers or formats.</p>
    ${works.size ? `<ul class="list">${[...works.entries()].map(([wid, vs]) => {
      const pref = vs.find((v) => v.preferred) || vs[0];
      return `<li><a class="grow" href="#/work/${encodeURIComponent(wid)}" style="display:flex;gap:12px;align-items:center">
        ${pref.has_art ? `<img class="thumb" src="${art(pref.id)}" alt="" loading="lazy">` : `<span class="thumb"></span>`}
        <span class="grow"><div><b>${esc(pref.title.replace(/\s*[\(\[].*$/, "") || pref.title)}</b> <span class="muted">${esc(pref.album_artist)}</span></div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">${vs.map((v) => `${fmtChip(v.best_format)}${v.source_media ? `<span class="faint" style="font-size:13px">${esc(v.source_media.split(" → ").pop())}</span>` : ""}`).join("")}</div></span>
        <span class="faint">${vs.length}</span></a></li>`;
    }).join("")}</ul>`
    : `<div class="empty"><h2>One version of everything, so far</h2><p>When you add another copy of a record you already have, like a vinyl rip of a CD you own or a new remaster, it appears here for side-by-side comparison.</p></div>`}`;
}

/* What tells this version apart: edition text, else source + year/catalog. */
function versionName(v) {
  if (v.edition) return v.edition;
  const src = v.curation?.source_media;
  const bits = [src, v.catalog || v.year].filter(Boolean);
  return bits.length ? bits.join(" ") : v.best_format;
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
  const w = await api(`/api/versions/${encodeURIComponent(workId)}${chosenRef ? `?reference=${encodeURIComponent(chosenRef)}` : ""}`);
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
      "Dynamic range": v.dr != null ? `DR${v.dr}` : "",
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
        ${time(c.duration)}${c.dr != null ? ` <span class="faint">DR${c.dr}</span>` : ""}${detail}${lead}</td>`;
    }).join("")}</tr>`;
  }).join("");

  view.innerHTML = `<h1 style="margin:10px 0 2px">${esc(w.title)}</h1>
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
  const r = await api(`/api/search?q=${encodeURIComponent(q)}`);
  view.innerHTML = `<h1 style="margin:10px 0 12px">Results for “${esc(q)}”</h1>
    ${r.artists.length ? `<h2>Artists</h2><ul class="list">${r.artists.map((a) => `<li><a class="grow" href="#/artist/${encodeURIComponent(a.key)}">${esc(a.name)}</a></li>`).join("")}</ul>` : ""}
    ${r.albums.length ? `<h2>Albums</h2><div class="grid">${r.albums.map((a) => albumCard(a).replace(/<\/div>\s*$/, a.match ? `<div class="why">${esc(a.match)}</div></div>` : "</div>")).join("")}</div>` : ""}
    ${r.tracks.length ? `<h2>Tracks</h2><table class="tracks"><tbody>${r.tracks.map((t) => `<tr data-track="${t.id}" data-album="${esc(t.album_id)}">
      <td class="ti">${esc(t.title)}<small>${trackSub(t)}</small></td><td class="r hide-s">${fmtChip(t.format)}</td><td class="r">${time(t.duration)}</td></tr>`).join("")}</tbody></table>` : ""}
    ${!r.artists.length && !r.albums.length && !r.tracks.length ? `<div class="empty"><p>Nothing matches. Search covers titles, artists, composers, labels, catalog numbers, editions, source media, mastering engineers and your provenance notes.</p></div>` : ""}`;
  view.querySelectorAll("tr[data-track]").forEach((tr) => tr.onclick = (e) => { if (!e.target.closest("a")) play({ track_ids: [+tr.dataset.track] }); });
}

async function renderQueue() {
  setNav("queue");
  const z = zone();
  if (!z) { view.innerHTML = `<div class="empty"><h2>No zone selected</h2><p>Choose a zone to see what's queued on it.</p><button class="btn" id="pick">Choose zone</button></div>`; $("#pick").onclick = () => openZones(); return; }
  if (S.dragging) return;
  const q = await api(`/api/zones/${encodeURIComponent(z.id)}/queue`);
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

async function renderNow() {
  setNav("now");
  const z = zone(), t = z?.now_playing;
  if (!t) {
    view.innerHTML = `<div class="empty"><h2>Nothing playing</h2><p>${z ? `${esc(z.name)} is idle.` : "Choose a zone, then pick something from your library."}</p></div>`;
    return;
  }
  const sp = z.signal_path || {};
  const album = await api(`/api/album/${encodeURIComponent(t.album_id)}`).catch(() => null);
  const errBox = z.error ? `<p class="lk-err np-err">${esc(z.error)}</p>` : "";
  const qcol = { "bit-perfect": "var(--amber)", lossless: "var(--paper)", converted: "var(--rose)", upsampled: "var(--amber)" }[sp.quality] || "var(--faint)";
  const playing = z.state === "playing" || z.state === "buffering";
  view.innerHTML = `<div class="np">
    <div class="np-art">${album ? cover(album, "l") : ""}</div>
    <div class="np-main">
      <h1 class="np-title">${esc(t.title)}</h1>
      <div class="np-artist">${artistLink(t.album_artist || t.artist)}${t.album_artist && t.artist !== t.album_artist ? `<span class="muted small"> · ${esc(t.artist)}</span>` : ""}</div>
      <div class="np-album"><a href="#/album/${encodeURIComponent(t.album_id)}">${esc(t.album)}</a>${album?.versions > 1 ? `<a href="#/work/${encodeURIComponent(album.work_id)}">${album.versions} versions</a>` : ""}</div>
      ${album ? lineageHTML(album.curation.lineage) : ""}
      ${errBox}
      <canvas class="big-wave" id="np-wave" aria-label="Seek" role="slider" tabindex="0"></canvas>
      <div class="np-times"><span id="np-pos"></span><span id="np-dur"></span></div>
      ${z.compare ? `<button class="btn" id="np-cmp" style="margin-top:10px">Comparing versions: open</button>` : ""}
      <div class="np-ctl">
        <button id="np-prev" aria-label="Previous"><svg class="icon"><use href="#i-prev"/></svg></button>
        <button id="np-play" class="play" aria-label="${playing ? "Pause" : "Play"}"><svg class="icon"><use href="${playing ? "#i-pause" : "#i-play"}"/></svg></button>
        <button id="np-next" aria-label="Next"><svg class="icon"><use href="#i-next"/></svg></button>
        <button id="np-repeat" class="np-rep" aria-label="Repeat the queue" aria-pressed="${!!z.repeat}" title="Repeat the queue"><svg class="icon"><use href="#i-repeat"/></svg></button>
      </div>
      <div class="np-foot">
        <button class="np-zone" id="np-zone"><svg class="icon"><use href="#${zoneIcon(z.kind)}"/></svg><span>${esc(z.name)}</span></button>
        <div class="volbox" id="np-vol"></div>
      </div>
      <details class="drawer np-signal" ${store.get("np-signal", false) ? "open" : ""}>
        <summary><span class="d-title quality" style="color:${qcol}"><span class="lamp ${esc(sp.quality)}"></span>${esc(pathLabel(sp) || "Signal path")}</span><span class="d-sum">${esc(sp.output || "")}</span></summary>
        <div class="signal" style="--quality:${qcol}">
          <div class="node"><span>${esc(sp.source || t.format)}<small>Source file</small></span></div>
          ${(sp.steps || []).map((s) => `<div class="node"><span>${esc(s)}</span></div>`).join("")}
          <div class="node"><span>${esc(sp.output || z.name)}<small>${esc(z.name)}</small></span></div>
        </div>
      </details>
    </div></div>`;
  bindScrub($("#np-wave"), () => zone()?.now_playing?.duration);
  $("#np-play").onclick = () => control("toggle");
  $("#np-prev").onclick = () => control("previous");
  $("#np-next").onclick = () => control("next");
  $("#np-zone").onclick = () => openZones();
  $("#np-repeat").onclick = () => control("repeat", !zone()?.repeat);
  $("#np-cmp") && ($("#np-cmp").onclick = openCompare);
  bindSwipe(view.querySelector(".np-art"));
  const sig = view.querySelector(".np-signal");
  sig.addEventListener("toggle", () => store.set("np-signal", sig.open));
  renderVolume($("#np-vol"), z);
  await peaksFor(t.id);
  renderPosition();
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
  { id: null, name: "System", note: "Follows your device", sw: ["#1c1713", "#e3e6ea", "#f0b54a"] },
  { id: "dark", name: "Dark", note: "Warm tape oxide", sw: ["#1c1713", "#2a231d", "#ede4d6", "#f0b54a"] },
  { id: "light", name: "Light", note: "Archive grey", sw: ["#e3e6ea", "#f2f3f5", "#231c16", "#a86a00"] },
  { id: "vintage", name: "Vintage", note: "1970s keycaps", sw: ["#ddd3bf", "#77736b", "#d9541e", "#2f6f80"] },
  { id: "oled", name: "OLED Black", note: "True black", sw: ["#000000", "#161616", "#e9e6e1", "#f0b54a"] },
];
function applyTheme(id) {
  if (id) document.documentElement.dataset.theme = id; else delete document.documentElement.dataset.theme;
  store.set("theme", id);
  const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  document.querySelector('meta[name="theme-color"]').setAttribute("content", bg);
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

async function renderSettings() {
  setNav("settings");
  const cur = store.get("theme", null);
  const st = await api("/api/stats");
  const md = await api("/api/metadata/settings");
  const L = st.library, sc = st.scan, an = st.analysis;
  const mf = await api("/api/music-folders");
  view.innerHTML = `<h1 style="margin:10px 0 18px">Settings</h1>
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
  searchTimer = setTimeout(() => { location.hash = e.target.value.trim() ? `#/search/${encodeURIComponent(e.target.value.trim())}` : "#/"; }, 250);
});

async function route() {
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
  } catch (e) {
    view.innerHTML = `<div class="empty"><h2>This page didn't load</h2><p>${esc(e.message)}</p><p>Check that Tonearm Core is running, then reload.</p></div>`;
  }
  if (!page || !["now", "queue"].includes(page)) window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);

/* Back: the desktop app has no browser toolbar, so pages deeper than the
   main sections get a back button. */
let navDepth = 0;
window.addEventListener("hashchange", () => { navDepth++; updateBack(); });
function updateBack() {
  const deep = /^#\/(album|artist|work|search)\//.test(location.hash);
  const b = $("#back");
  if (b) b.hidden = !deep;
}
document.addEventListener("click", (e) => {
  if (e.target.closest("#back")) { navDepth > 0 && history.length > 1 ? history.back() : (location.hash = "#/"); }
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
  if (e.key === "/") { e.preventDefault(); $("#q").focus(); }
});
$("#t-q").addEventListener("click", (e) => { if (zone()?.compare) { e.stopPropagation(); openCompare(); } });

(async function init() {
  applyTheme(store.get("theme", null));
  try { const s = await api("/api/stats"); S.stats = s.library; S.media = s.source_media; } catch {}
  railStats();
  connect();
  route();
  updateBack();
})();
