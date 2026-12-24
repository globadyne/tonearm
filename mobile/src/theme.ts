// The same four looks as the web app, as tokens.
export type Theme = {
  id: string; name: string; dark: boolean;
  bg: string; surface: string; surface2: string; line: string;
  text: string; muted: string; faint: string;
  accent: string; accentDim: string; rose: string; paper: string;
  waveBg: string; onAccent: string;
};

export const THEMES: Record<string, Theme> = {
  dark: {
    id: "dark", name: "Dark", dark: true,
    bg: "#1c1713", surface: "#2a231d", surface2: "#352c25", line: "#463a30",
    text: "#ede4d6", muted: "#a8998a", faint: "#76685b",
    accent: "#f0b54a", accentDim: "#8a6a33", rose: "#d4877e", paper: "#ede4d6",
    waveBg: "#4a3e33", onAccent: "#1c1713",
  },
  light: {
    id: "light", name: "Light", dark: false,
    bg: "#e3e6ea", surface: "#f2f3f5", surface2: "#d9dde2", line: "#c3c8cf",
    text: "#231c16", muted: "#5d5148", faint: "#887b70",
    accent: "#a86a00", accentDim: "#d9b980", rose: "#a8463c", paper: "#f7f4ee",
    waveBg: "#c3c0bb", onAccent: "#ffffff",
  },
  vintage: {
    id: "vintage", name: "Vintage", dark: false,
    bg: "#ddd3bf", surface: "#ebe4d4", surface2: "#cfc5b0", line: "#b7ad98",
    text: "#2e2a25", muted: "#645c51", faint: "#8a8173",
    accent: "#d9541e", accentDim: "#e3a07d", rose: "#2f6f80", paper: "#f4efe3",
    waveBg: "#b9b09d", onAccent: "#fbf6ea",
  },
  oled: {
    id: "oled", name: "OLED Black", dark: true,
    bg: "#000000", surface: "#0b0b0b", surface2: "#161616", line: "#262626",
    text: "#e9e6e1", muted: "#9a958d", faint: "#67635d",
    accent: "#f0b54a", accentDim: "#7a5c26", rose: "#d4877e", paper: "#e9e6e1",
    waveBg: "#2b2b2b", onAccent: "#000000",
  },
};

export const FONT = {
  body: "Barlow_400Regular",
  medium: "Barlow_500Medium",
  semibold: "Barlow_600SemiBold",
  title: "BarlowCondensed_600SemiBold",
};

export const qualityColor = (t: Theme, q?: string) =>
  q === "bit-perfect" ? t.accent : q === "lossless" ? t.paper : q === "converted" ? t.rose : q === "upsampled" ? t.accent : t.faint;

export const qualityLabel = (q?: string) =>
  ({ "bit-perfect": "Bit-perfect", lossless: "Lossless", converted: "Converted", upsampled: "Upsampled", eq: "EQ", compare: "Comparing" } as Record<string, string>)[q || ""] || "";

export const fmtKind = (f?: string) =>
  !f ? "plain" : f.startsWith("DS") ? "dsd" : /MP3|AAC|Vorbis|Opus/.test(f) ? "lossy" : /16\/(44\.1|48)$/.test(f) ? "plain" : "hires";
