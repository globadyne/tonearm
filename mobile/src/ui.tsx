// Shared building blocks: themed text, format chips, covers, the waveform scrubber.
import React, { createContext, useContext, useMemo, useRef, useState } from "react";
import { GestureResponderEvent, LayoutChangeEvent, Pressable, StyleSheet, Text, TextProps, View, ViewStyle } from "react-native";
import { Image } from "expo-image";
import { Ionicons } from "@expo/vector-icons";
import { FONT, fmtKind, Theme, THEMES } from "./theme";
import { artUrl } from "./api";
import { useStore } from "./store";

export const ThemeCtx = createContext<Theme>(THEMES.dark);
export const useTheme = () => useContext(ThemeCtx);
export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const id = useStore((s) => s.theme);
  return <ThemeCtx.Provider value={THEMES[id] || THEMES.dark}>{children}</ThemeCtx.Provider>;
}

type TP = TextProps & { color?: string; size?: number; weight?: "body" | "medium" | "semibold" | "title" };
export function T({ color, size = 15, weight = "body", style, ...p }: TP) {
  const t = useTheme();
  return <Text {...p} style={[{ color: color || t.text, fontSize: size, fontFamily: FONT[weight] }, style]} />;
}
export const Muted = (p: TP) => { const t = useTheme(); return <T color={t.muted} {...p} />; };
export const Faint = (p: TP) => { const t = useTheme(); return <T color={t.faint} {...p} />; };

export function Icon({ name, size = 22, color }: { name: keyof typeof Ionicons.glyphMap; size?: number; color?: string }) {
  const t = useTheme();
  return <Ionicons name={name} size={size} color={color || t.text} />;
}

export function Chip({ format }: { format?: string }) {
  const t = useTheme();
  if (!format) return null;
  const k = fmtKind(format);
  const color = k === "dsd" ? t.accent : k === "hires" ? t.text : k === "lossy" ? t.rose : t.muted;
  const border = k === "dsd" ? t.accentDim : k === "hires" ? t.muted : k === "lossy" ? t.rose : t.line;
  return (
    <View style={{ borderWidth: 1, borderColor: border, borderRadius: 3, paddingHorizontal: 6, paddingVertical: 1, alignSelf: "flex-start" }}>
      <T size={12} weight="semibold" color={color}>{format}</T>
    </View>
  );
}

export function Cover({ album, size = "s", style, radius = 10 }: { album: any; size?: "s" | "l"; style?: ViewStyle; radius?: number }) {
  const t = useTheme();
  const letter = (album?.title || "?").replace(/^the\s+/i, "").charAt(0).toUpperCase();
  return (
    <View style={[{ aspectRatio: 1, width: "100%", backgroundColor: t.surface2, borderRadius: radius, overflow: "hidden" }, style]}>
      {album?.has_art ? (
        <Image source={{ uri: artUrl(album.id, size, album.art_v) }} style={StyleSheet.absoluteFill}
          contentFit="cover" transition={120} cachePolicy="disk" recyclingKey={album.id} />
      ) : (
        <View style={[StyleSheet.absoluteFill, { alignItems: "center", justifyContent: "center" }]}>
          <T size={30} weight="title" color={t.faint}>{letter}</T>
        </View>
      )}
    </View>
  );
}

export function Lineage({ steps }: { steps?: any[] }) {
  const t = useTheme();
  if (!steps || !steps.length) return null;
  return (
    <View style={{ flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
      {steps.map((s, i) => (
        <React.Fragment key={i}>
          {i > 0 && <Faint>→</Faint>}
          <View style={{ borderWidth: 1, borderColor: t.line, backgroundColor: t.surface, borderRadius: 4, paddingHorizontal: 7, paddingVertical: 2, flexDirection: "row", gap: 4, alignItems: "baseline", flexShrink: 1 }}>
            <T size={13}>{s.medium || "?"}</T>
            {s.equipment || s.notes ? <Faint size={11} numberOfLines={1} style={{ flexShrink: 1 }}>{s.equipment || s.notes}</Faint> : null}
          </View>
        </React.Fragment>
      ))}
    </View>
  );
}

export function Button({ label, icon, onPress, primary, ghost, style }: { label?: string; icon?: any; onPress?: () => void; primary?: boolean; ghost?: boolean; style?: ViewStyle }) {
  const t = useTheme();
  return (
    <Pressable onPress={onPress} accessibilityRole="button" accessibilityLabel={label}
      style={({ pressed }) => [{
        flexDirection: "row", alignItems: "center", gap: 6, paddingHorizontal: 14, paddingVertical: 9, borderRadius: 999,
        borderWidth: 1, borderColor: primary ? t.accent : t.line,
        backgroundColor: primary ? t.accent : ghost ? "transparent" : t.surface, opacity: pressed ? 0.7 : 1,
      }, style]}>
      {icon ? <Icon name={icon} size={16} color={primary ? t.onAccent : t.text} /> : null}
      {label ? <T size={14} weight={primary ? "semibold" : "medium"} color={primary ? t.onAccent : t.text}>{label}</T> : null}
    </Pressable>
  );
}

export const time = (s?: number | null) => {
  if (s == null || !isFinite(s)) return "0:00";
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
};

/** Waveform drawn from the analysed peaks; tap or drag to seek. */
export function Waveform({ peaks, progress, onSeek, height = 72, bars = 120 }: {
  peaks?: number[] | null; progress: number; onSeek?: (frac: number) => void; height?: number; bars?: number;
}) {
  const t = useTheme();
  const [w, setW] = useState(0);
  const [drag, setDrag] = useState<number | null>(null);
  const width = useRef(0);
  const vals = useMemo(() => {
    if (!peaks || !peaks.length) return null;
    const out: number[] = [];
    const step = peaks.length / bars;
    for (let i = 0; i < bars; i++) {
      let m = 0;
      for (let j = Math.floor(i * step); j < Math.max(Math.floor((i + 1) * step), Math.floor(i * step) + 1); j++) m = Math.max(m, peaks[j] || 0);
      out.push(m);
    }
    const max = Math.max(...out, 1e-6);
    return out.map((v) => Math.max(0.04, v / max));
  }, [peaks, bars]);
  const p = drag ?? progress;
  const frac = (e: GestureResponderEvent) => Math.min(1, Math.max(0, e.nativeEvent.locationX / (width.current || 1)));
  const onLayout = (e: LayoutChangeEvent) => { width.current = e.nativeEvent.layout.width; setW(e.nativeEvent.layout.width); };
  return (
    <View onLayout={onLayout} style={{ height, flexDirection: "row", alignItems: "center", gap: Math.max(1, w / bars * 0.25) }}
      accessibilityRole="adjustable" accessibilityLabel="Seek"
      onStartShouldSetResponder={() => !!onSeek} onMoveShouldSetResponder={() => !!onSeek}
      onResponderGrant={(e) => setDrag(frac(e))} onResponderMove={(e) => setDrag(frac(e))}
      onResponderRelease={(e) => { const f = frac(e); setDrag(null); onSeek?.(f); }}
      onResponderTerminate={() => setDrag(null)}>
      {(vals || new Array(bars).fill(0.08)).map((v, i) => (
        <View key={i} pointerEvents="none" style={{
          flex: 1, height: Math.max(2, v * height), borderRadius: 1,
          backgroundColor: i / bars < p ? t.accent : t.waveBg,
        }} />
      ))}
    </View>
  );
}
