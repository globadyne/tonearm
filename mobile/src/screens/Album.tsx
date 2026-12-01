import React, { useEffect, useState } from "react";
import { ActivityIndicator, Alert, Platform, Pressable, ScrollView, useWindowDimensions, View } from "react-native";
import { api, play, queueOp } from "../api";
import { useNav } from "../nav";
import { currentZone, useStore } from "../store";
import { Button, Chip, Cover, Faint, Icon, Lineage, Muted, T, time, useTheme } from "../ui";

export function toast(msg: string) {
  if (Platform.OS === "web") { (globalThis as any).__toast?.(msg); return; }
  (globalThis as any).__toast ? (globalThis as any).__toast(msg) : Alert.alert(msg);
}

function Section({ title, summary, children }: { title: string; summary?: string; children: React.ReactNode }) {
  const t = useTheme();
  const [open, setOpen] = useState(false);
  return (
    <View style={{ borderTopWidth: 1, borderColor: t.line }}>
      <Pressable onPress={() => setOpen(!open)} style={{ flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 13 }}
        accessibilityRole="button" accessibilityState={{ expanded: open }}>
        <Icon name={open ? "chevron-down" : "chevron-forward"} size={16} color={t.muted} />
        <T size={17} weight="title">{title}</T>
        {summary ? <Muted size={13} numberOfLines={1} style={{ flex: 1 }}>{summary}</Muted> : null}
      </Pressable>
      {open ? <View style={{ paddingBottom: 16, gap: 12 }}>{children}</View> : null}
    </View>
  );
}

function Field({ label, value }: { label: string; value?: any }) {
  if (value == null || value === "" || value === false) return null;
  return (
    <View style={{ flexDirection: "row", gap: 12 }}>
      <Faint size={13} style={{ width: 118 }}>{label}</Faint>
      <T size={14} style={{ flex: 1 }}>{value === true ? "Yes" : String(value)}</T>
    </View>
  );
}

export default function Album({ id }: { id: string }) {
  const t = useTheme();
  const nav = useNav();
  const { width } = useWindowDimensions();
  const wide = width >= 720;
  const playingId = useStore((s) => currentZone(s)?.now_playing?.id);
  const [a, setA] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api(`/api/album/${encodeURIComponent(id)}`).then(setA).catch((e) => setErr(e.message)); }, [id]);

  const run = (fn: () => Promise<any>, done?: string) => fn().then(() => done && toast(done)).catch((e) => toast(e.message));
  if (err) return <View style={{ padding: 24 }}><T color={t.rose}>{err}</T></View>;
  if (!a) return <View style={{ padding: 40 }}><ActivityIndicator color={t.accent} /></View>;

  const c = a.curation || {};
  const discs = new Set(a.tracks.map((x: any) => x.disc_no)).size > 1;
  const mixed = new Set(a.tracks.map((x: any) => x.format)).size > 1;
  const provSummary = [c.source_media, c.mastering?.engineer && `mastered by ${c.mastering.engineer}`, c.pressing?.catalog, c.transfer?.by && `transfer by ${c.transfer.by}`].filter(Boolean).join(" · ");
  let lastDisc: any = null;

  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 28, maxWidth: 1000, width: "100%", alignSelf: "center" }}>
      <Pressable onPress={nav.back} hitSlop={10} style={{ flexDirection: "row", alignItems: "center", gap: 2, marginBottom: 10, alignSelf: "flex-start" }}>
        <Icon name="chevron-back" size={20} color={t.accent} /><T color={t.accent}>Back</T>
      </Pressable>
      <View style={{ flexDirection: wide ? "row" : "column", gap: wide ? 22 : 14, alignItems: wide ? "flex-end" : "stretch" }}>
        <View style={{ width: wide ? 220 : "62%", alignSelf: wide ? "auto" : "center" }}><Cover album={a} size="l" /></View>
        <View style={{ flex: wide ? 1 : undefined, gap: 6 }}>
          <T size={28} weight="title" style={{ lineHeight: 30 }}>{a.title}</T>
          <Pressable onPress={() => nav.push("Artist", { name: a.album_artist })} style={{ alignSelf: "flex-start" }}>
            <T size={17} color={t.accent}>{a.album_artist}</T>
          </Pressable>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 12, alignItems: "center", marginTop: 4 }}>
            <Chip format={a.best_format} />
            {a.year ? <T size={14}>{a.year}{a.original_year && a.original_year !== a.year ? <Faint size={14}> (orig. {a.original_year})</Faint> : null}</T> : null}
            {a.label ? <T size={14}>{a.label}{a.catalog ? <Faint size={14}> {a.catalog}</Faint> : null}</T> : null}
            {a.dr != null ? <T size={14}>DR{a.dr}</T> : null}
            <Muted size={14}>{a.track_count} {a.track_count === 1 ? "track" : "tracks"}, {time(a.duration)}</Muted>
          </View>
          {a.edition ? <Muted size={14}>{a.edition}</Muted> : null}
          <View style={{ marginTop: 4 }}><Lineage steps={c.lineage} /></View>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 10 }}>
            <Button label="Play" icon="play" primary onPress={() => run(() => play({ album_id: a.id }))} />
            <Button label="Play next" onPress={() => run(() => queueOp({ op: "next", album_id: a.id }), "Playing next")} />
            <Button label="Add to queue" onPress={() => run(() => queueOp({ op: "add", album_id: a.id }), "Added to queue")} />
            {a.versions > 1 ? <Button label={`${a.versions} versions`} icon="git-compare-outline" onPress={() => nav.push("Work", { id: a.work_id })} /> : null}
          </View>
        </View>
      </View>

      <View style={{ marginTop: 18, marginBottom: 20 }}>
        {a.tracks.map((tr: any, i: number) => {
          const head = discs && tr.disc_no !== lastDisc ? (lastDisc = tr.disc_no, <Faint key={`d${tr.disc_no}`} size={13} style={{ paddingTop: 14, paddingBottom: 4 }}>Disc {tr.disc_no}</Faint>) : null;
          const now = tr.id === playingId;
          return (
            <React.Fragment key={tr.id}>
              {head}
              <Pressable onPress={() => run(() => play({ album_id: a.id, index: i }))}
                style={({ pressed }) => ({ flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 10, borderBottomWidth: 1, borderColor: t.line, backgroundColor: pressed ? t.surface : "transparent" })}>
                <Faint style={{ width: 26, textAlign: "right" }} color={now ? t.accent : undefined}>{now ? "▶" : tr.track_no ?? ""}</Faint>
                <View style={{ flex: 1 }}>
                  <T weight="medium" color={now ? t.accent : undefined} numberOfLines={2}>{tr.title}</T>
                  {tr.artist !== a.album_artist ? <Muted size={13} numberOfLines={1}>{tr.artist}</Muted> : null}
                </View>
                {mixed ? <Chip format={tr.format} /> : null}
                {tr.dr != null && wide ? <Faint size={13}>DR{tr.dr}</Faint> : null}
                <Muted size={14} style={{ minWidth: 40, textAlign: "right" }}>{time(tr.duration)}</Muted>
              </Pressable>
            </React.Fragment>
          );
        })}
      </View>

      <Section title="Provenance" summary={provSummary || "No details yet"}>
        <Field label="Source" value={c.source_media} />
        <Field label="Mastering" value={[c.mastering?.engineer, c.mastering?.year].filter(Boolean).join(", ")} />
        <Field label="Mastering notes" value={c.mastering?.notes} />
        <Field label="Label" value={c.pressing?.label} />
        <Field label="Catalog no." value={c.pressing?.catalog} />
        <Field label="Country, year" value={[c.pressing?.country, c.pressing?.year].filter(Boolean).join(", ")} />
        <Field label="Matrix / runout" value={c.pressing?.matrix} />
        <Field label="Pressing plant" value={c.pressing?.plant} />
        <Field label="Transferred by" value={[c.transfer?.by, c.transfer?.date].filter(Boolean).join(", ")} />
        <Field label="Playback chain" value={c.transfer?.playback} />
        <Field label="ADC" value={c.transfer?.adc} />
        <Field label="Processing" value={c.transfer?.processing} />
        <Field label="Flat transfer" value={c.transfer?.untouched} />
        <Field label="Notes" value={c.notes} />
        <Field label="Reference" value={c.reference} />
        <Faint size={13}>Edit provenance in Tonearm on your computer.</Faint>
      </Section>
      <View style={{ borderBottomWidth: 1, borderColor: t.line }}>
        <Section title="Files and location" summary={(() => { const n = (a.folders || "").split("\n").filter(Boolean).length; return `${n} ${n === 1 ? "folder" : "folders"}`; })()}>
          {(a.folders || "").split("\n").filter(Boolean).map((f: string) => <Muted key={f} size={13} selectable>{f}</Muted>)}
        </Section>
      </View>
    </ScrollView>
  );
}
