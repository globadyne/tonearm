import React, { useEffect, useState } from "react";
import { ActivityIndicator, FlatList, Pressable, ScrollView, useWindowDimensions, View } from "react-native";
import { api, play } from "../api";
import { useNav } from "../nav";
import { useStore } from "../store";
import { Button, Chip, Cover, Faint, Icon, Lineage, Muted, T, useTheme } from "../ui";
import { toast } from "./Album";

export function VersionsIndex() {
  const t = useTheme();
  const nav = useNav();
  const libVer = useStore((s) => s.libraryVersion);
  const [works, setWorks] = useState<any[][] | null>(null);
  useEffect(() => {
    api<any[]>("/api/albums?fmt=multi&sort=artist").then((albums) => {
      const m = new Map<string, any[]>();
      for (const a of albums) { if (!m.has(a.work_id)) m.set(a.work_id, []); m.get(a.work_id)!.push(a); }
      setWorks([...m.values()]);
    }).catch(() => setWorks([]));
  }, [libVer]);
  if (!works) return <View style={{ padding: 40 }}><ActivityIndicator color={t.accent} /></View>;
  return (
    <FlatList
      data={works}
      keyExtractor={(vs) => vs[0].work_id}
      contentContainerStyle={{ padding: 16, maxWidth: 900, width: "100%", alignSelf: "center" }}
      ListHeaderComponent={
        <View style={{ marginBottom: 12, gap: 4 }}>
          <T size={30} weight="title">Versions</T>
          <Muted>Albums you have in more than one version: masterings, media, transfers or formats.</Muted>
        </View>
      }
      ListEmptyComponent={<Muted style={{ paddingVertical: 20 }}>No album has more than one version yet.</Muted>}
      renderItem={({ item: vs }) => {
        const pref = vs.find((v) => v.preferred) || vs[0];
        return (
          <Pressable onPress={() => nav.push("Work", { id: pref.work_id })}
            style={({ pressed }) => ({ flexDirection: "row", gap: 12, alignItems: "center", paddingVertical: 10, borderBottomWidth: 1, borderColor: t.line, opacity: pressed ? 0.7 : 1 })}>
            <View style={{ width: 52 }}><Cover album={pref} radius={3} /></View>
            <View style={{ flex: 1, gap: 3 }}>
              <T weight="semibold" numberOfLines={1}>{pref.title.replace(/\s*[\(\[][^\)\]]*[\)\]]\s*$/, "")}</T>
              <Muted size={13} numberOfLines={1}>{pref.album_artist}</Muted>
              <View style={{ flexDirection: "row", gap: 5, flexWrap: "wrap" }}>{vs.map((v) => <Chip key={v.id} format={v.best_format} />)}</View>
            </View>
            <Faint>{vs.length}</Faint>
            <Icon name="chevron-forward" size={16} color={t.faint} />
          </Pressable>
        );
      }}
    />
  );
}

const versionName = (v: any) => v.edition || [v.curation?.source_media, v.catalog || v.year].filter(Boolean).join(" ") || v.best_format;

function speedText(cmp: any) {
  if (!cmp || cmp.speed_pct == null) return null;
  const s = cmp.speed_pct;
  if (Math.abs(s) < 0.05) return "Same speed and pitch";
  return `${Math.abs(s).toFixed(2)}% ${s < 0 ? "slower" : "faster"}, ${cmp.cents > 0 ? "+" : ""}${Math.round(cmp.cents)} cents`;
}

export function Work({ id }: { id: string }) {
  const t = useTheme();
  const nav = useNav();
  const { width } = useWindowDimensions();
  const cols = width >= 760 ? 2 : 1;
  const [w, setW] = useState<any | null>(null);
  const [ref, setRef] = useState<string | null>(null);
  useEffect(() => { api(`/api/versions/${encodeURIComponent(id)}${ref ? `?reference=${encodeURIComponent(ref)}` : ""}`).then(setW).catch(() => {}); }, [id, ref]);
  if (!w) return <View style={{ padding: 40 }}><ActivityIndicator color={t.accent} /></View>;
  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 28, maxWidth: 1000, width: "100%", alignSelf: "center", gap: 12 }}>
      <Pressable onPress={nav.back} hitSlop={10} style={{ flexDirection: "row", alignItems: "center", gap: 2, alignSelf: "flex-start" }}>
        <Icon name="chevron-back" size={20} color={t.accent} /><T color={t.accent}>Back</T>
      </Pressable>
      <View>
        <T size={28} weight="title">{w.title}</T>
        <Muted size={15}>{w.album_artist} · {w.versions.length} versions</Muted>
      </View>
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 12 }}>
        {w.versions.map((v: any) => {
          const cmp = v.compare || {};
          const sp = v.is_reference ? null : speedText(cmp);
          const flag = cmp.speed_pct != null && Math.abs(cmp.speed_pct) >= 0.3;
          return (
            <View key={v.id} style={{ width: cols === 2 ? "48.8%" : "100%", backgroundColor: t.surface, borderWidth: 1, borderColor: v.preferred ? t.accentDim : t.line, borderRadius: 10, padding: 12, gap: 8 }}>
              <Pressable onPress={() => nav.push("Album", { id: v.id })} style={{ flexDirection: "row", gap: 12, alignItems: "center" }}>
                <View style={{ width: 64 }}><Cover album={v} radius={3} /></View>
                <View style={{ flex: 1, gap: 3 }}>
                  <T weight="semibold" numberOfLines={2}>{versionName(v)}</T>
                  <View style={{ flexDirection: "row", gap: 8, alignItems: "center" }}>
                    <Chip format={v.best_format} />
                    {v.dr != null ? <Faint size={13}>DR{v.dr}</Faint> : null}
                    {v.preferred ? <T size={12} weight="semibold" color={t.accent}>Preferred</T> : null}
                  </View>
                </View>
              </Pressable>
              <Lineage steps={v.curation?.lineage} />
              <View style={{ gap: 3 }}>
                {v.label || v.catalog ? <Muted size={13}>{[v.label, v.catalog, v.country, v.year].filter(Boolean).join(" · ")}</Muted> : null}
                {v.curation?.mastering?.engineer ? <Muted size={13}>Mastered by {v.curation.mastering.engineer}</Muted> : null}
                {cmp.a4_hz ? <Muted size={13}>Tuning A = {cmp.a4_hz} Hz{cmp.lead_in != null ? ` · lead-in ${cmp.lead_in}s` : ""}</Muted> : null}
                {v.is_reference ? <Faint size={13}>Reference for comparisons</Faint>
                  : sp ? <T size={13} color={flag ? t.rose : t.text}>{sp} vs reference</T> : null}
              </View>
              <View style={{ flexDirection: "row", gap: 8 }}>
                <Button label="Play" icon="play" primary onPress={() => play({ album_id: v.id }).catch((e) => toast(e.message))} />
                {!v.is_reference ? <Button label="Compare against this" ghost onPress={() => setRef(v.id)} /> : null}
              </View>
            </View>
          );
        })}
      </View>
    </ScrollView>
  );
}
