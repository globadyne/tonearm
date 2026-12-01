import React, { useCallback, useEffect, useRef, useState } from "react";
import { Animated, Pressable, View } from "react-native";
import { StatusBar } from "expo-status-bar";
import { SafeAreaProvider, SafeAreaView, useSafeAreaInsets } from "react-native-safe-area-context";
import { useFonts, Barlow_400Regular, Barlow_500Medium, Barlow_600SemiBold } from "@expo-google-fonts/barlow";
import { BarlowCondensed_600SemiBold } from "@expo-google-fonts/barlow-condensed";
import { connectLive, probe } from "./src/api";
import { startPhonePlayer } from "./src/phonePlayer";
import { NavProvider, Tab, useNav } from "./src/nav";
import { getState, loadSaved, setState, useStore } from "./src/store";
import { Icon, T, ThemeProvider, useTheme } from "./src/ui";
import Connect from "./src/screens/Connect";
import Library from "./src/screens/Library";
import Album from "./src/screens/Album";
import { VersionsIndex, Work } from "./src/screens/Versions";
import Artist from "./src/screens/Artist";
import Home from "./src/screens/Home";
import { MiniPlayer, NowPlaying, Queue } from "./src/screens/Player";
import { SettingsSheet, ZoneSheet } from "./src/screens/Sheets";

const TABS: { id: Tab; label: string; icon: any }[] = [
  { id: "home", label: "Home", icon: "home-outline" },
  { id: "library", label: "Library", icon: "albums-outline" },
  { id: "versions", label: "Versions", icon: "git-compare-outline" },
  { id: "queue", label: "Queue", icon: "list-outline" },
  { id: "now", label: "Playing", icon: "disc-outline" },
];

function Screen() {
  const nav = useNav();
  const r = nav.stack[nav.stack.length - 1];
  switch (r.name) {
    case "Home": return <Home />;
    case "Library": return <Library />;
    case "Album": return <Album key={r.key} id={r.params.id} />;
    case "VersionsIndex": return <VersionsIndex />;
    case "Work": return <Work key={r.key} id={r.params.id} />;
    case "Artist": return <Artist key={r.key} name={r.params.name} />;
    case "Queue": return <Queue />;
    case "NowPlaying": return <NowPlaying />;
    default: return null;
  }
}

function TabBar() {
  const t = useTheme();
  const nav = useNav();
  const inset = useSafeAreaInsets();
  return (
    <View style={{ flexDirection: "row", backgroundColor: t.surface, borderTopWidth: 1, borderColor: t.line, paddingBottom: inset.bottom }}>
      {TABS.map((tab) => {
        const on = nav.tab === tab.id;
        return (
          <Pressable key={tab.id} onPress={() => nav.setTab(tab.id)} accessibilityRole="tab" accessibilityState={{ selected: on }}
            style={{ flex: 1, alignItems: "center", paddingTop: 8, paddingBottom: 6, gap: 2 }}>
            <Icon name={tab.icon} size={22} color={on ? t.accent : t.muted} />
            <T size={11} weight="medium" color={on ? t.text : t.muted}>{tab.label}</T>
          </Pressable>
        );
      })}
    </View>
  );
}

function Toast() {
  const t = useTheme();
  const [msg, setMsg] = useState<string | null>(null);
  const op = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    (globalThis as any).__toast = (m: string) => {
      setMsg(m);
      Animated.sequence([
        Animated.timing(op, { toValue: 1, duration: 150, useNativeDriver: true }),
        Animated.delay(1800),
        Animated.timing(op, { toValue: 0, duration: 250, useNativeDriver: true }),
      ]).start();
    };
  }, [op]);
  if (!msg) return null;
  return (
    <Animated.View pointerEvents="none" style={{ position: "absolute", left: 0, right: 0, bottom: 140, alignItems: "center", opacity: op }}>
      <View style={{ backgroundColor: t.text, paddingHorizontal: 14, paddingVertical: 9, borderRadius: 999, maxWidth: "90%" }}>
        <T color={t.bg} weight="medium">{msg}</T>
      </View>
    </Animated.View>
  );
}

function Offline() {
  const t = useTheme();
  const connected = useStore((s) => s.connected);
  const server = useStore((s) => s.server);
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (connected) { setLate(false); return; }
    const h = setTimeout(() => setLate(true), 2500);   // brief reconnects don't flash a banner
    return () => clearTimeout(h);
  }, [connected]);
  if (connected || !late) return null;
  return (
    <View style={{ flexDirection: "row", alignItems: "center", gap: 10, backgroundColor: t.surface2, paddingHorizontal: 14, paddingVertical: 8 }}>
      <Icon name="cloud-offline-outline" size={18} color={t.rose} />
      <T size={13} style={{ flex: 1 }}>Can't reach Tonearm at {server?.replace(/^https?:\/\//, "")}. Retrying…</T>
      <Pressable onPress={() => setState({ server: null })} hitSlop={8}><T size={13} color={t.accent}>Change</T></Pressable>
    </View>
  );
}

function Main() {
  const t = useTheme();
  const server = useStore((s) => s.server);
  useEffect(() => { if (server) startPhonePlayer(); }, [server]);
  const [zonesOpen, setZonesOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const openZones = useCallback(() => setZonesOpen(true), []);
  const openSettings = useCallback(() => setSettingsOpen(true), []);
  return (
    <SafeAreaView edges={["top", "left", "right"]} style={{ flex: 1, backgroundColor: t.bg }}>
      <StatusBar style={t.dark ? "light" : "dark"} />
      {!server ? <Connect /> : (
        <NavProvider openZones={openZones} openSettings={openSettings}>
          <Offline />
          <View style={{ flex: 1 }}><Screen /></View>
          <MiniPlayer />
          <TabBar />
          <ZoneSheet visible={zonesOpen} onClose={() => setZonesOpen(false)} />
          <SettingsSheet visible={settingsOpen} onClose={() => setSettingsOpen(false)} />
          <Toast />
        </NavProvider>
      )}
    </SafeAreaView>
  );
}

export default function App() {
  const [fonts] = useFonts({ Barlow_400Regular, Barlow_500Medium, Barlow_600SemiBold, BarlowCondensed_600SemiBold });
  const [ready, setReady] = useState(false);
  useEffect(() => {
    (async () => {
      await loadSaved();
      const s = getState().server;
      if (s) {
        // reconnect to the saved server; if it moved, go back to the connect screen
        const name = await probe(s, 3000);
        setState({ serverName: name });
        connectLive();      // keeps retrying if the server is asleep or restarting
      }
      setReady(true);
    })();
  }, []);
  if (!fonts || !ready) return <View style={{ flex: 1, backgroundColor: "#1c1713" }} />;
  return (
    <SafeAreaProvider>
      <ThemeProvider><Main /></ThemeProvider>
    </SafeAreaProvider>
  );
}
