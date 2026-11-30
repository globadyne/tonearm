import React, { useEffect, useState } from "react";
import { ActivityIndicator, FlatList, Pressable, useWindowDimensions, View } from "react-native";
import { api } from "../api";
import { useNav } from "../nav";
import { Icon, Muted, T, useTheme } from "../ui";
import { AlbumCard, useColumns } from "./Library";

/** Every album by one artist (all versions), newest first by original year. */
export default function Artist({ name }: { name: string }) {
  const t = useTheme();
  const nav = useNav();
  const cols = useColumns();
  const { width } = useWindowDimensions();
  const cardW = (Math.min(width, 1200) - 32 - 14 * (cols - 1)) / cols;
  const [albums, setAlbums] = useState<any[] | null>(null);
  const [title, setTitle] = useState(name);
  useEffect(() => {
    api(`/api/albums?sort=year&artist=${encodeURIComponent(name)}`).then(setAlbums).catch(() => setAlbums([]));
    api(`/api/artist/${encodeURIComponent(name)}`).then((a) => a?.name && setTitle(a.name)).catch(() => {});
  }, [name]);
  if (!albums) return <View style={{ padding: 40 }}><ActivityIndicator color={t.accent} /></View>;
  const works = new Set(albums.map((a) => a.work_id)).size;
  return (
    <FlatList
      key={cols}
      data={albums}
      numColumns={cols}
      keyExtractor={(a) => a.id}
      columnWrapperStyle={{ gap: 14 }}
      contentContainerStyle={{ padding: 16, gap: 18, maxWidth: 1200, width: "100%", alignSelf: "center" }}
      ListHeaderComponent={
        <View style={{ gap: 4, marginBottom: 6 }}>
          <Pressable onPress={nav.back} hitSlop={10} style={{ flexDirection: "row", alignItems: "center", gap: 2, alignSelf: "flex-start", marginBottom: 8 }}>
            <Icon name="chevron-back" size={20} color={t.accent} /><T color={t.accent}>Back</T>
          </Pressable>
          <T size={32} weight="title">{title}</T>
          <Muted>{works} {works === 1 ? "album" : "albums"}{albums.length > works ? `, ${albums.length} versions` : ""}</Muted>
        </View>
      }
      renderItem={({ item }) => <AlbumCard a={item} width={cardW} />}
    />
  );
}
