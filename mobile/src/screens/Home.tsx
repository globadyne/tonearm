// Home: a synopsis of everything going on. Active zones, what's new, what
// you've played lately, and the library at a glance.
import React, { useEffect, useState } from "react";
import { Pressable, ScrollView, View } from "react-native";
import { api, selectZone } from "../api";
import { useNav } from "../nav";
import { useStore, Zone } from "../store";
import { Cover, Faint, Icon, Muted, T, useTheme } from "../ui";
import { Shelf } from "./Library";
import { zoneIcon } from "./Player";

const greeting = () => {
  const h = new Date().getHours();
  return h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
};

function ZoneRow({ z }: { z: Zone }) {
  const t = useTheme();
  const nav = useNav();
  const np = z.now_playing!;
  const dur = np.duration || 0;
  const playing = z.state === "playing";
  return (
    <Pressable onPress={() => { selectZone(z.id); nav.setTab("now"); }}
      style={({ pressed }) => ({ backgroundColor: pressed ? t.surface2 : t.surface, borderRadius: 18, padding: 12, gap: 10, borderWidth: 1, borderColor: t.line })}>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
        <Icon name={zoneIcon(z.kind)} size={16} color={t.accent} />
        <T size={13} weight="semibold" style={{ flex: 1 }}>{z.name}</T>
        <Faint size={12}>{playing ? "Playing" : "Paused"}</Faint>
      </View>
      <View style={{ flexDirection: "row", gap: 12, alignItems: "center" }}>
        <View style={{ width: 56 }}><Cover album={{ id: np.album_id, has_art: 1, title: np.album }} /></View>
        <View style={{ flex: 1, gap: 2 }}>
          <T weight="semibold" numberOfLines={1}>{np.title}</T>
          <Muted size={13} numberOfLines={1}>{np.artist} — {np.album}</Muted>
          <View style={{ height: 3, backgroundColor: t.waveBg, borderRadius: 2, marginTop: 6, overflow: "hidden" }}>
            <View style={{ width: `${dur ? Math.min(100, (z.position / dur) * 100) : 0}%`, height: 3, backgroundColor: t.accent }} />
          </View>
        </View>
        <Pressable hitSlop={10} accessibilityLabel={`${playing ? "Pause" : "Play"} on ${z.name}`}
          onPress={() => api(`/api/zones/${encodeURIComponent(z.id)}/control`, { body: { action: "toggle" } }).catch(() => {})}
          style={{ width: 40, height: 40, borderRadius: 20, backgroundColor: t.accent, alignItems: "center", justifyContent: "center" }}>
          <Icon name={playing ? "pause" : "play"} size={18} color={t.onAccent} />
        </Pressable>
      </View>
    </Pressable>
  );
}

function Tile({ n, label, onPress }: { n: number; label: string; onPress: () => void }) {
  const t = useTheme();
  return (
    <Pressable onPress={onPress} style={({ pressed }) => ({ width: "31%", minWidth: 100, flexGrow: 1, padding: 12, borderRadius: 18, backgroundColor: pressed ? t.surface2 : t.surface, borderWidth: 1, borderColor: t.line })}>
      <T size={26} weight="title">{(n || 0).toLocaleString()}</T>
      <Muted size={12}>{label}</Muted>
    </Pressable>
  );
}

export default function Home() {
  const t = useTheme();
  const nav = useNav();
  const zones = useStore((s) => s.zones);
  const libVer = useStore((s) => s.libraryVersion);
  const [h, setH] = useState<any | null>(null);
  const active = Object.values(zones).filter((z) => z.now_playing && z.state !== "stopped")
    .sort((a, b) => Number(b.state === "playing") - Number(a.state === "playing") || a.name.localeCompare(b.name));
  const activeKey = active.map((z) => z.id + z.now_playing?.album_id).join();
  useEffect(() => { api("/api/home").then(setH).catch(() => {}); }, [libVer, activeKey]);
  const playing = active.filter((z) => z.state === "playing").length;
  const w = h?.week;
  const syn = [
    playing ? `${playing} ${playing === 1 ? "zone" : "zones"} playing` : active.length ? "Paused" : "Nothing playing",
    w ? (w.added ? `${w.added} new this week${w.new_versions ? `, ${w.new_versions} new versions` : ""}` : "No new albums this week") : null,
    w?.hours ? `${w.hours} h listened` : null,
  ].filter(Boolean).join(" · ");
  const L = h?.library || {};
  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 28, gap: 22, maxWidth: 1000, width: "100%", alignSelf: "center" }}>
      <View style={{ flexDirection: "row", alignItems: "flex-start", gap: 10 }}>
        <View style={{ flex: 1, gap: 4 }}>
          <T size={32} weight="title">{greeting()}</T>
          <Muted size={15}>{syn}</Muted>
          {h?.scan?.running ? <Faint size={13}>Scanning your music: {h.scan.scanned.toLocaleString()} files checked</Faint> : null}
        </View>
        <Pressable onPress={nav.openZones} hitSlop={8} accessibilityLabel="Zones"><Icon name="radio-outline" color={t.accent} /></Pressable>
        <Pressable onPress={nav.openSettings} hitSlop={8} accessibilityLabel="Settings"><Icon name="settings-outline" /></Pressable>
      </View>

      <View style={{ gap: 10 }}>
        <T size={21} weight="title">Active zones</T>
        {active.length ? active.map((z) => <ZoneRow key={z.id} z={z} />) : (
          <Pressable onPress={nav.openZones} style={{ padding: 14, borderRadius: 18, borderWidth: 1, borderStyle: "dashed", borderColor: t.line }}>
            <T>Nothing is playing right now.</T>
            <Faint size={13}>{Object.values(zones).filter((z) => z.online).length} zones ready. Tap to choose one.</Faint>
          </Pressable>
        )}
      </View>

      {h ? <Shelf title="New versions" albums={h.new_versions} onMore={() => nav.setTab("versions")} /> : null}
      {h ? <Shelf title="Recently added" albums={h.added} onMore={() => nav.setTab("library")} /> : null}
      {h ? <Shelf title="Recently played" albums={h.played} /> : null}

      {h ? (
        <View style={{ gap: 10 }}>
          <T size={21} weight="title">Your library</T>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 10 }}>
            <Tile n={L.albums} label="albums" onPress={() => nav.setTab("library")} />
            <Tile n={L.works} label="works" onPress={() => nav.setTab("library")} />
            <Tile n={L.multi_version_works} label="with versions" onPress={() => nav.setTab("versions")} />
            <Tile n={L.artists} label="artists" onPress={() => nav.setTab("library")} />
            <Tile n={L.dsd_tracks} label="DSD tracks" onPress={() => nav.setTab("library")} />
            <Tile n={Math.round((L.seconds || 0) / 3600)} label="hours" onPress={() => nav.setTab("library")} />
          </View>
        </View>
      ) : null}
    </ScrollView>
  );
}
