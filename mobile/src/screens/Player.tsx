// Now Playing, the mini player, the queue and the volume control.
import React, { useEffect, useRef, useState } from "react";
import { ActivityIndicator, FlatList, LayoutChangeEvent, Pressable, ScrollView, useWindowDimensions, View } from "react-native";
import * as Haptics from "expo-haptics";
import { api, control, peaksFor } from "../api";
import { useNav } from "../nav";
import { currentZone, useStore, Zone } from "../store";
import { qualityColor, qualityLabel } from "../theme";
import { Button, Chip, Cover, Faint, Icon, Lineage, Muted, T, time, useTheme, Waveform } from "../ui";

const tap = () => Haptics.selectionAsync().catch(() => {});

export function zoneIcon(kind?: string): any {
  return kind === "airplay" ? "tv-outline" : kind === "agent" ? "desktop-outline" : kind === "phone" ? "phone-portrait-outline" : "radio-outline";
}

const volText = (v: any, x: number | null) => x == null ? "" : v.unit === "dB" ? `${x > 0 ? "+" : ""}${x.toFixed(v.step < 1 ? 1 : 0)} dB` : `${Math.round(x)}`;

/** Volume for zones Tonearm controls (the Eversolo over DLNA, AirPlay), in the
 *  device's own terms (dB when it offers or is calibrated for it), capped by
 *  the zone's safety limit on the server. */
export function Volume({ zone }: { zone: Zone }) {
  const t = useTheme();
  const v: any = (zone as any).vol;
  const [drag, setDrag] = useState<number | null>(null);
  const w = useRef(1);
  const timer = useRef<any>(null);
  if (!v) {
    return zone.kind === "agent" ? <Faint size={13}>Volume on your DAC</Faint>
      : zone.kind === "phone" ? <Faint size={13}>Volume on the phone</Faint> : null;
  }
  const span = (v.max - v.min) || 1;
  const cur = drag ?? v.value ?? v.min;
  const pct = Math.max(0, Math.min(100, ((cur - v.min) / span) * 100));
  const snap = (x: number) => Math.round((x - v.min) / v.step) * v.step + v.min;
  const at = (px: number) => snap(v.min + Math.min(1, Math.max(0, px / w.current)) * span);
  const zc = (action: string, value: any) => api(`/api/zones/${encodeURIComponent(zone.id)}/control`, { body: { action, value } }).catch(() => {});
  const send = (x: number) => { clearTimeout(timer.current); timer.current = setTimeout(() => zc("volume_display", x), 150); };
  return (
    <View style={{ flexDirection: "row", alignItems: "center", gap: 10, flex: 1, maxWidth: 360 }}>
      <Pressable onPress={() => { tap(); zc("mute", !zone.muted); }} hitSlop={8} accessibilityLabel={zone.muted ? "Unmute" : "Mute"}>
        <Icon name={zone.muted ? "volume-mute" : "volume-medium"} size={20} color={zone.muted ? t.rose : t.muted} />
      </Pressable>
      <View style={{ flex: 1, height: 32, justifyContent: "center" }}
        onLayout={(e: LayoutChangeEvent) => (w.current = e.nativeEvent.layout.width)}
        onStartShouldSetResponder={() => true} onMoveShouldSetResponder={() => true}
        onResponderGrant={(e) => { const n = at(e.nativeEvent.locationX); setDrag(n); send(n); }}
        onResponderMove={(e) => { const n = at(e.nativeEvent.locationX); setDrag(n); send(n); }}
        onResponderRelease={() => { if (drag != null) zc("volume_display", drag); setDrag(null); }}
        accessibilityRole="adjustable" accessibilityLabel={`Volume on ${zone.name}`} accessibilityValue={{ text: volText(v, cur) }}
        accessibilityActions={[{ name: "increment" }, { name: "decrement" }]}
        onAccessibilityAction={(e) => zc("volume_step", e.nativeEvent.actionName === "increment" ? 1 : -1)}>
        <View style={{ height: 4, borderRadius: 2, backgroundColor: t.waveBg, opacity: zone.muted ? 0.5 : 1 }}>
          <View style={{ width: `${pct}%`, height: 4, borderRadius: 2, backgroundColor: t.accent }} />
        </View>
        <View pointerEvents="none" style={{ position: "absolute", left: `${pct}%`, marginLeft: -8, width: 16, height: 16, borderRadius: 8, backgroundColor: t.text }} />
      </View>
      <Muted size={13} style={{ minWidth: 56, textAlign: "right" }}>{zone.muted ? "Muted" : volText(v, cur)}</Muted>
      {/* one device step each (0.5 dB, or whatever the streamer is set to), within the safety limits */}
      {(["-", "+"] as const).map((d) => (
        <Pressable key={d} onPress={() => { tap(); zc("volume_step", d === "+" ? 1 : -1); }} hitSlop={6}
          accessibilityLabel={d === "+" ? "Volume up one step" : "Volume down one step"}
          style={({ pressed }) => ({ width: 34, height: 34, borderRadius: 17, alignItems: "center", justifyContent: "center",
            backgroundColor: pressed ? t.accent : t.text })}>
          <Icon name={d === "+" ? "add" : "remove"} size={18} color={t.bg} />
        </Pressable>
      ))}
    </View>
  );
}

export function NowPlaying() {
  const t = useTheme();
  const nav = useNav();
  const { width, height } = useWindowDimensions();
  const wide = width >= 820;
  const z = useStore((s) => currentZone(s));
  const np = z?.now_playing;
  const peaks = useStore((s) => (np ? s.peaks[np.id] : null));
  const [album, setAlbum] = useState<any | null>(null);
  const [showPath, setShowPath] = useState(false);

  useEffect(() => { if (np) peaksFor(np.id); }, [np?.id, peaks === undefined]);
  useEffect(() => {
    if (np?.album_id) api(`/api/album/${encodeURIComponent(np.album_id)}`).then(setAlbum).catch(() => setAlbum(null));
  }, [np?.album_id]);

  if (!z) return (
    <View style={{ flex: 1, alignItems: "center", justifyContent: "center", padding: 24, gap: 12 }}>
      <T size={22} weight="title">No zone selected</T>
      <Button label="Choose zone" icon="radio-outline" onPress={nav.openZones} />
    </View>
  );
  if (!np) return (
    <View style={{ flex: 1, alignItems: "center", justifyContent: "center", padding: 24, gap: 8 }}>
      <T size={22} weight="title">Nothing playing</T>
      <Muted>{z.name} is idle. Pick an album in your library.</Muted>
    </View>
  );
  const sp = z.signal_path || {};
  const qc = qualityColor(t, sp.quality);
  const playing = z.state === "playing" || z.state === "buffering";
  const dur = np.duration || 0;
  const pos = Math.min(z.position || 0, dur);
  const artSize = wide ? Math.min(420, height - 220) : Math.min(width - 72, height * 0.4, 400);

  return (
    <ScrollView contentContainerStyle={{ flexGrow: 1, padding: 20, justifyContent: "center" }}>
      <View style={{ flexDirection: wide ? "row" : "column", alignItems: "center", justifyContent: "center", gap: wide ? 48 : 18, maxWidth: 1040, width: "100%", alignSelf: "center" }}>
        <View style={{ width: artSize, shadowColor: "#000", shadowOpacity: 0.3, shadowRadius: 16, shadowOffset: { width: 0, height: 8 }, elevation: 8 }}>
          {album ? <Cover album={album} size="l" radius={6} /> : <View style={{ aspectRatio: 1, backgroundColor: t.surface2, borderRadius: 6 }} />}
        </View>
        <View style={{ width: "100%", maxWidth: 520, alignItems: "center", gap: 4 }}>
          <T size={26} weight="title" numberOfLines={2} style={{ textAlign: "center" }}>{np.title}</T>
          <Pressable onPress={() => nav.push("Artist", { name: np.album_artist || np.artist })}>
            <T size={16} numberOfLines={1}>{np.artist}</T>
          </Pressable>
          <View style={{ flexDirection: "row", gap: 12 }}>
            <Pressable onPress={() => nav.push("Album", { id: np.album_id })}><Muted size={14} numberOfLines={1}>{np.album}</Muted></Pressable>
            {album?.versions > 1 ? <Pressable onPress={() => nav.push("Work", { id: album.work_id })}><Muted size={14}>{album.versions} versions</Muted></Pressable> : null}
          </View>
          {album ? <View style={{ marginTop: 6 }}><Lineage steps={album.curation?.lineage} /></View> : null}
          {z.error ? <T color={t.rose} size={14} style={{ textAlign: "center", marginTop: 6 }}>{z.error}</T> : null}

          <View style={{ width: "100%", marginTop: 14 }}>
            <Waveform peaks={peaks} progress={dur ? pos / dur : 0} height={64}
              onSeek={(f) => { tap(); control("seek", f * dur); }} />
            <View style={{ flexDirection: "row", justifyContent: "space-between", marginTop: 4 }}>
              <Faint size={12}>{time(pos)}</Faint><Faint size={12}>{time(dur)}</Faint>
            </View>
          </View>

          <View style={{ flexDirection: "row", alignItems: "center", gap: 34, marginVertical: 8 }}>
            <Pressable onPress={() => { tap(); control("previous"); }} hitSlop={12} accessibilityLabel="Previous"><Icon name="play-skip-back" size={28} /></Pressable>
            <Pressable onPress={() => { tap(); control("toggle"); }} accessibilityLabel={playing ? "Pause" : "Play"}
              style={({ pressed }) => ({ width: 68, height: 68, borderRadius: 34, backgroundColor: t.accent, alignItems: "center", justifyContent: "center", opacity: pressed ? 0.85 : 1 })}>
              <Icon name={playing ? "pause" : "play"} size={30} color={t.onAccent} />
            </Pressable>
            <Pressable onPress={() => { tap(); control("next"); }} hitSlop={12} accessibilityLabel="Next"><Icon name="play-skip-forward" size={28} /></Pressable>
          </View>

          <View style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between", width: "100%", gap: 16, minHeight: 36 }}>
            <Pressable onPress={nav.openZones} style={{ flexDirection: "row", alignItems: "center", gap: 8, flexShrink: 1 }}>
              <Icon name={zoneIcon(z.kind)} size={20} color={t.accent} />
              <Muted size={14} numberOfLines={1} style={{ flexShrink: 1 }}>{z.name}</Muted>
            </Pressable>
            <Volume zone={z} />
          </View>

          <View style={{ width: "100%", borderTopWidth: 1, borderBottomWidth: 1, borderColor: t.line, marginTop: 10 }}>
            <Pressable onPress={() => setShowPath(!showPath)} style={{ flexDirection: "row", alignItems: "center", gap: 8, paddingVertical: 12 }}>
              <Icon name={showPath ? "chevron-down" : "chevron-forward"} size={16} color={t.muted} />
              <View style={{ width: 9, height: 9, borderRadius: 5, backgroundColor: qc }} />
              <T weight="semibold" color={qc}>{(qualityLabel(sp.quality) + (sp.verified && sp.quality === "bit-perfect" ? ", verified" : "")) || "Signal path"}</T>
              <Muted size={13} numberOfLines={1} style={{ flex: 1 }}>{sp.output || ""}</Muted>
            </Pressable>
            {showPath ? (
              <View style={{ paddingLeft: 6, paddingBottom: 12 }}>
                {[{ text: sp.source || np.format, sub: "Source file" }, ...(sp.steps || []).map((s: string) => ({ text: s })), { text: sp.output || z.name, sub: z.name }].map((n, i, arr) => (
                  <View key={i} style={{ flexDirection: "row", gap: 12 }}>
                    <View style={{ alignItems: "center", width: 12 }}>
                      <View style={{ width: 10, height: 10, borderRadius: 5, borderWidth: 2, borderColor: qc, marginTop: 5 }} />
                      {i < arr.length - 1 ? <View style={{ width: 2, flex: 1, backgroundColor: t.line }} /> : null}
                    </View>
                    <View style={{ paddingBottom: 12, flex: 1 }}>
                      <T size={14}>{n.text}</T>
                      {n.sub ? <Faint size={12}>{n.sub}</Faint> : null}
                    </View>
                  </View>
                ))}
              </View>
            ) : null}
          </View>
        </View>
      </View>
    </ScrollView>
  );
}

export function MiniPlayer() {
  const t = useTheme();
  const nav = useNav();
  const z = useStore((s) => currentZone(s));
  const np = z?.now_playing;
  const peaks = useStore((s) => (np ? s.peaks[np.id] : null));
  useEffect(() => { if (np) peaksFor(np.id); }, [np?.id]);
  if (!z || !np || nav.tab === "now") return null;
  const playing = z.state === "playing" || z.state === "buffering";
  const dur = np.duration || 0;
  return (
    <Pressable onPress={() => nav.setTab("now")} style={{ backgroundColor: t.surface, borderTopWidth: 1, borderColor: t.line }}>
      <View style={{ height: 3, backgroundColor: t.waveBg }}>
        <View style={{ width: `${dur ? Math.min(100, (z.position / dur) * 100) : 0}%`, height: 3, backgroundColor: t.accent }} />
      </View>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: 12, paddingVertical: 8 }}>
        <View style={{ width: 42 }}><Cover album={{ id: np.album_id, has_art: 1, title: np.album }} radius={3} /></View>
        <View style={{ flex: 1 }}>
          <T weight="semibold" numberOfLines={1}>{np.title}</T>
          {z.error ? <T size={13} color={t.rose} numberOfLines={1}>{z.error}</T> : <Muted size={13} numberOfLines={1}>{np.artist} — {z.name}</Muted>}
        </View>
        <Pressable onPress={() => { tap(); control("toggle"); }} hitSlop={10} accessibilityLabel={playing ? "Pause" : "Play"}
          style={{ width: 40, height: 40, borderRadius: 20, backgroundColor: t.text, alignItems: "center", justifyContent: "center" }}>
          <Icon name={playing ? "pause" : "play"} size={20} color={t.bg} />
        </Pressable>
        <Pressable onPress={() => { tap(); control("next"); }} hitSlop={10} accessibilityLabel="Next"><Icon name="play-skip-forward" size={22} /></Pressable>
      </View>
    </Pressable>
  );
}

export function Queue() {
  const t = useTheme();
  const nav = useNav();
  const z = useStore((s) => currentZone(s));
  const qkey = useStore((s) => { const zz = currentZone(s); return zz ? `${zz.id}:${zz.queue.join(",")}:${zz.index}` : ""; });
  const [q, setQ] = useState<any | null>(null);
  useEffect(() => {
    if (z) api(`/api/zones/${encodeURIComponent(z.id)}/queue`).then(setQ).catch(() => setQ(null));
  }, [qkey]);
  if (!z) return <View style={{ padding: 24, gap: 12 }}><T size={22} weight="title">No zone selected</T><Button label="Choose zone" onPress={nav.openZones} style={{ alignSelf: "flex-start" }} /></View>;
  if (!q) return <View style={{ padding: 40 }}><ActivityIndicator color={t.accent} /></View>;
  const op = (body: any) => api(`/api/zones/${encodeURIComponent(z.id)}/queue`, { body });
  return (
    <FlatList
      data={q.tracks}
      keyExtractor={(_, i) => String(i)}
      contentContainerStyle={{ padding: 16, maxWidth: 900, width: "100%", alignSelf: "center" }}
      ListHeaderComponent={
        <View style={{ flexDirection: "row", alignItems: "flex-end", marginBottom: 10 }}>
          <View style={{ flex: 1 }}><T size={30} weight="title">Queue</T><Muted size={14}>On {z.name}</Muted></View>
          {q.tracks.length ? <Button label={z.repeat ? "Repeating" : "Repeat"} icon="repeat" ghost onPress={() => control("repeat", !z.repeat)} /> : null}
          {q.tracks.length ? <Button label="Clear" ghost onPress={() => op({ op: "clear" })} /> : null}
        </View>
      }
      ListEmptyComponent={<Muted style={{ paddingVertical: 20 }}>The queue is empty. Play an album or use Add to queue.</Muted>}
      renderItem={({ item: tr, index: i }) => {
        const cur = i === q.index;
        return (
          <View style={{ flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 8, borderBottomWidth: 1, borderColor: t.line }}>
            <Pressable onPress={() => control("jump", i)} style={{ flex: 1, flexDirection: "row", gap: 10, alignItems: "center" }}>
              <View style={{ width: 42 }}><Cover album={{ id: tr.album_id, has_art: 1, title: tr.album }} radius={3} /></View>
              <View style={{ flex: 1 }}>
                <T weight={cur ? "semibold" : "body"} color={cur ? t.accent : undefined} numberOfLines={1}>{tr.title}</T>
                <Faint size={13} numberOfLines={1}>
                  <Faint size={13} onPress={() => nav.push("Artist", { name: tr.album_artist || tr.artist })}>{tr.artist}</Faint>
                  {" — "}
                  <Faint size={13} onPress={() => nav.push("Album", { id: tr.album_id })}>{tr.album}</Faint>
                </Faint>
              </View>
              <Chip format={tr.format} />
              <Faint size={13}>{time(tr.duration)}</Faint>
            </Pressable>
            {!cur ? (
              <Pressable onPress={() => op({ op: "remove", index: i })} hitSlop={8} accessibilityLabel={`Remove ${tr.title}`}>
                <Icon name="close" size={18} color={t.faint} />
              </Pressable>
            ) : <View style={{ width: 18 }} />}
          </View>
        );
      }}
    />
  );
}
