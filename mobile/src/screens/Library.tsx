import React, { useEffect, useMemo, useState } from "react";
import { ActivityIndicator, FlatList, Pressable, ScrollView, TextInput, useWindowDimensions, View } from "react-native";
import { api } from "../api";
import { useNav } from "../nav";
import { useStore } from "../store";
import { FONT } from "../theme";
import { Chip, Cover, Faint, Icon, Muted, T, time, useTheme } from "../ui";

const SORTS = [
  { id: "artist", label: "Artist" },
  { id: "added", label: "Recent" },
  { id: "year", label: "Year" },
];

export function useColumns(min = 150) {
  const { width } = useWindowDimensions();
  const inner = Math.min(width, 1200) - 32;
  return Math.max(2, Math.floor((inner + 14) / (min + 14)));
}

export function AlbumCard({ a, width, why }: { a: any; width: number; why?: string }) {
  const t = useTheme();
  const nav = useNav();
  const src = a.source_media ? String(a.source_media).split(" → ").pop() : null;
  return (
    <Pressable onPress={() => nav.push("Album", { id: a.id })} style={({ pressed }) => ({ width, opacity: pressed ? 0.75 : 1 })}
      accessibilityRole="button" accessibilityLabel={`${a.title} by ${a.album_artist}`}>
      <View>
        <Cover album={a} />
        {a.versions > 1 ? (
          <View style={{ position: "absolute", right: 6, bottom: 6, backgroundColor: "rgba(20,16,12,.82)", borderRadius: 3, paddingHorizontal: 6, paddingVertical: 1 }}>
            <T size={11} weight="semibold" color="#ede4d6">{a.versions} versions</T>
          </View>
        ) : null}
      </View>
      <T weight="semibold" numberOfLines={2} style={{ marginTop: 7, lineHeight: 19 }}>{a.title}</T>
      <Pressable onPress={() => nav.push("Artist", { name: a.album_artist })} hitSlop={4}>
        <Muted size={13} numberOfLines={1}>{a.album_artist}</Muted>
      </Pressable>
      <View style={{ flexDirection: "row", gap: 6, alignItems: "center", marginTop: 4, flexWrap: "wrap" }}>
        <Chip format={a.best_format} />
        {a.edition ? <Faint size={12} numberOfLines={1} style={{ flexShrink: 1 }}>{a.edition}</Faint> : src ? <Faint size={12}>{src}</Faint> : null}
        {a.year ? <Faint size={12}>{a.year}</Faint> : null}
      </View>
      {why ? <T size={12} color={t.accent} numberOfLines={1} style={{ marginTop: 2 }}>{why}</T> : null}
    </Pressable>
  );
}

function Shelf({ title, albums, onMore }: { title: string; albums: any[]; onMore?: () => void }) {
  const t = useTheme();
  if (!albums?.length) return null;
  return (
    <View style={{ gap: 8 }}>
      <View style={{ flexDirection: "row", alignItems: "baseline", gap: 12 }}>
        <T size={21} weight="title">{title}</T>
        {onMore ? <Pressable onPress={onMore} hitSlop={8}><Muted size={13}>See all</Muted></Pressable> : null}
      </View>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 12, paddingRight: 16 }}
        style={{ marginRight: -16 }}>
        {albums.map((a) => <AlbumCard key={a.id} a={a} width={132} />)}
      </ScrollView>
    </View>
  );
}

export default function Library() {
  const t = useTheme();
  const nav = useNav();
  const libVer = useStore((s) => s.libraryVersion);
  const cols = useColumns();
  const { width } = useWindowDimensions();
  const cardW = (Math.min(width, 1200) - 32 - 14 * (cols - 1)) / cols;
  const [sort, setSort] = useState("artist");
  const [albums, setAlbums] = useState<any[] | null>(null);
  const [q, setQ] = useState("");
  const [results, setResults] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [home, setHome] = useState<{ played: any[]; added: any[] } | null>(null);
  const playingKey = useStore((s) => { const z = s.zoneId ? s.zones[s.zoneId] : null; return z?.now_playing?.album_id || ""; });
  useEffect(() => { api("/api/home").then(setHome).catch(() => {}); }, [libVer, playingKey]);

  useEffect(() => {
    api(`/api/albums?sort=${sort}&group=true`).then(setAlbums).catch((e) => setErr(e.message));
  }, [sort, libVer]);

  useEffect(() => {
    if (!q.trim()) { setResults(null); return; }
    const h = setTimeout(() => api(`/api/search?q=${encodeURIComponent(q.trim())}`).then(setResults).catch(() => {}), 220);
    return () => clearTimeout(h);
  }, [q]);

  const data = results ? results.albums : albums;
  const header = (
    <View style={{ gap: 12, paddingBottom: 14 }}>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 10 }}>
        <T size={30} weight="title" style={{ flex: 1 }}>Library</T>
        <Pressable onPress={nav.openZones} hitSlop={8} accessibilityLabel="Choose zone"><Icon name="radio-outline" color={t.accent} /></Pressable>
        <Pressable onPress={nav.openSettings} hitSlop={8} accessibilityLabel="Settings"><Icon name="settings-outline" /></Pressable>
      </View>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8, backgroundColor: t.surface, borderWidth: 1, borderColor: t.line, borderRadius: 999, paddingHorizontal: 14 }}>
        <Icon name="search" size={18} color={t.faint} />
        <TextInput value={q} onChangeText={setQ} placeholder="Albums, artists, catalog no., engineer…" placeholderTextColor={t.faint}
          autoCorrect={false} clearButtonMode="while-editing" returnKeyType="search"
          style={{ flex: 1, color: t.text, fontFamily: FONT.body, fontSize: 15, paddingVertical: 9 }} />
        {q ? <Pressable onPress={() => setQ("")} hitSlop={8}><Icon name="close-circle" size={18} color={t.faint} /></Pressable> : null}
      </View>
      {!results && home && (home.played.length || home.added.length) ? (
        <View style={{ gap: 18, marginTop: 4 }}>
          <Shelf title="Recently played" albums={home.played} />
          <Shelf title="Recently added" albums={home.added} onMore={() => setSort("added")} />
          <T size={21} weight="title">All albums</T>
        </View>
      ) : null}
      {!results ? (
        <View style={{ flexDirection: "row", gap: 6 }}>
          {SORTS.map((s) => (
            <Pressable key={s.id} onPress={() => setSort(s.id)}
              style={{ paddingHorizontal: 12, paddingVertical: 5, borderRadius: 16, borderWidth: 1, borderColor: sort === s.id ? t.text : t.line, backgroundColor: sort === s.id ? t.surface2 : "transparent" }}>
              <T size={13} weight="medium" color={sort === s.id ? t.text : t.muted}>{s.label}</T>
            </Pressable>
          ))}
          {albums ? <Faint size={13} style={{ marginLeft: "auto", alignSelf: "center" }}>{albums.length} {albums.length === 1 ? "album" : "albums"}</Faint> : null}
        </View>
      ) : results.tracks?.length ? (
        <View style={{ gap: 2 }}>
          <Muted size={13} weight="semibold">Tracks</Muted>
          {results.tracks.slice(0, 6).map((tr: any) => (
            <Pressable key={tr.id} onPress={() => nav.push("Album", { id: tr.album_id })} style={{ paddingVertical: 6 }}>
              <T numberOfLines={1}>{tr.title}</T>
              <Faint size={13} numberOfLines={1}>{tr.artist} · {tr.album} · {time(tr.duration)}</Faint>
            </Pressable>
          ))}
          <Muted size={13} weight="semibold" style={{ marginTop: 8 }}>Albums</Muted>
        </View>
      ) : null}
    </View>
  );

  if (err) return <View style={{ padding: 24 }}><T color={t.rose}>{err}</T></View>;
  if (!data) return <View style={{ padding: 40 }}><ActivityIndicator color={t.accent} /></View>;
  return (
    <FlatList
      key={cols}
      data={data}
      numColumns={cols}
      keyExtractor={(a) => a.id}
      ListHeaderComponent={header}
      columnWrapperStyle={{ gap: 14 }}
      contentContainerStyle={{ padding: 16, paddingBottom: 24, gap: 18, maxWidth: 1200, width: "100%", alignSelf: "center" }}
      renderItem={({ item }) => <AlbumCard a={item} width={cardW} why={item.why} />}
      initialNumToRender={18}
      windowSize={7}
      removeClippedSubviews
      ListEmptyComponent={<Muted style={{ paddingVertical: 30 }}>{results ? "Nothing matches." : "No albums yet. Add music folders in Tonearm's settings on your computer."}</Muted>}
    />
  );
}
