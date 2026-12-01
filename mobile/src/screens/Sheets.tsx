// Zone picker and settings, shown as bottom sheets.
import React from "react";
import { Modal, Pressable, ScrollView, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { api, control, disconnectLive, selectZone } from "../api";
import { lockScreenEnabled, phonePlayerEnabled, phonePlayerSupported, setLockScreenEnabled, setPhonePlayerEnabled } from "../phonePlayer";
import { currentZone, saveServer, saveTheme, setState, useStore, Zone } from "../store";
import { THEMES } from "../theme";
import { Cover, Faint, Icon, Muted, T, useTheme } from "../ui";
import { Volume, zoneIcon } from "./Player";

function Sheet({ visible, onClose, title, children }: { visible: boolean; onClose: () => void; title: string; children: React.ReactNode }) {
  const t = useTheme();
  const inset = useSafeAreaInsets();
  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <Pressable style={{ flex: 1, backgroundColor: "rgba(0,0,0,.45)" }} onPress={onClose} accessibilityLabel="Close" />
      <View style={{ backgroundColor: t.surface, borderTopLeftRadius: 14, borderTopRightRadius: 14, maxHeight: "80%", paddingBottom: inset.bottom + 12, borderTopWidth: 1, borderColor: t.line }}>
        <View style={{ alignItems: "center", paddingTop: 8 }}><View style={{ width: 36, height: 4, borderRadius: 2, backgroundColor: t.line }} /></View>
        <View style={{ flexDirection: "row", alignItems: "center", paddingHorizontal: 18, paddingVertical: 10 }}>
          <T size={22} weight="title" style={{ flex: 1 }}>{title}</T>
          <Pressable onPress={onClose} hitSlop={10} accessibilityLabel="Close"><Icon name="close" color={t.muted} /></Pressable>
        </View>
        <ScrollView contentContainerStyle={{ paddingHorizontal: 12, paddingBottom: 8 }}>{children}</ScrollView>
      </View>
    </Modal>
  );
}

function zoneSubtitle(z: Zone) {
  const pw = (z as any).power;
  if (pw?.state === "waking") return "Turning on…";
  if (!z.online) return pw?.can_on ? "Off: press play to turn it on" : "Offline";
  if (z.error) return z.error;
  const parts: string[] = [];
  if (z.kind === "upnp") parts.push(z.details?.model || "DLNA renderer", z.native_dsd ? "native DSD" : "PCM only");
  if (z.kind === "airplay") parts.push("AirPlay, up to 16/44.1");
  if (z.kind === "phone") parts.push("Phone: headphones or Bluetooth");
  if (z.kind === "agent") {
    const d = z.details?.dsd_rates;
    parts.push("Tonearm Agent", d?.length ? `native DSD up to DSD${Math.round(Math.max(...d) / 44100)}` : "bit-perfect");
  }
  if (z.now_playing && z.state !== "stopped") {
    // what's playing comes first: this list doubles as the house overview
    return `${z.state === "playing" ? "Playing" : "Paused"}: ${z.now_playing.title} — ${z.now_playing.artist}`;
  }
  return parts.join(", ");
}

export function ZoneSheet({ visible, onClose }: { visible: boolean; onClose: () => void }) {
  const t = useTheme();
  const zones = useStore((s) => s.zones);
  const cur = useStore((s) => currentZone(s));
  const mine = useStore((s) => s.phoneZoneId);
  const list = Object.values(zones).sort((a, b) => Number(b.online) - Number(a.online) || a.name.localeCompare(b.name));
  return (
    <Sheet visible={visible} onClose={onClose} title="Zones">
      {list.length ? list.map((z) => {
        const sel = cur?.id === z.id;
        return (
          <Pressable key={z.id} onPress={() => { selectZone(z.id); onClose(); }} accessibilityRole="radio" accessibilityState={{ checked: sel }}
            style={({ pressed }) => ({ flexDirection: "row", alignItems: "center", gap: 12, padding: 12, borderRadius: 10, backgroundColor: sel || pressed ? t.surface2 : "transparent", opacity: z.online || (z as any).power?.can_on ? 1 : 0.6 })}>
            <Icon name={zoneIcon(z.kind)} color={sel ? t.accent : t.text} />
            <View style={{ flex: 1 }}>
              <T weight="semibold">{z.name}{z.id === mine ? " (this phone)" : ""}</T>
              <T size={13} color={!z.online || z.error ? t.rose : t.faint} numberOfLines={2}>{zoneSubtitle(z)}</T>
            </View>
            {z.now_playing && z.state !== "stopped" ? (
              <>
                <View style={{ width: 40 }}><Cover album={{ id: z.now_playing.album_id, has_art: 1, title: z.now_playing.album }} radius={3} /></View>
                <Pressable hitSlop={10} accessibilityLabel={`${z.state === "playing" ? "Pause" : "Play"} on ${z.name}`}
                  onPress={() => api(`/api/zones/${encodeURIComponent(z.id)}/control`, { body: { action: "toggle" } }).catch(() => {})}
                  style={{ width: 34, height: 34, borderRadius: 17, backgroundColor: t.accent, alignItems: "center", justifyContent: "center" }}>
                  <Icon name={z.state === "playing" ? "pause" : "play"} size={16} color={t.onAccent} />
                </Pressable>
              </>
            ) : null}
            {!z.online && (z as any).power?.can_on && (z as any).power?.state !== "waking" ? (
              <Pressable hitSlop={10} accessibilityLabel={`Turn on ${z.name}`}
                onPress={() => api(`/api/zones/${encodeURIComponent(z.id)}/power`, { body: { action: "on" } }).catch(() => {})}
                style={{ width: 34, height: 34, borderRadius: 17, borderWidth: 1, borderColor: t.accent, alignItems: "center", justifyContent: "center" }}>
                <Icon name="power" size={16} color={t.accent} />
              </Pressable>
            ) : null}
            {sel ? <Icon name="checkmark" color={t.accent} /> : null}
          </Pressable>
        );
      }) : <Muted style={{ padding: 12 }}>No zones yet. Tonearm finds DLNA renderers, Apple TVs and Tonearm players on your network.</Muted>}
      {cur && (cur as any).vol ? (
        <View style={{ padding: 12, gap: 8 }}>
          <Faint size={13}>Volume on {cur.name}</Faint>
          <Volume zone={cur} />
        </View>
      ) : null}
      {cur?.kind === "agent" && cur.details?.devices?.length ? (
        <View style={{ padding: 12, gap: 6 }}>
          <Faint size={13}>Output device on {cur.name}</Faint>
          {cur.details.devices.map((d: any) => (
            <Pressable key={d.id} onPress={() => control("device", d.id)} style={{ flexDirection: "row", gap: 8, alignItems: "center", paddingVertical: 6 }}>
              <Icon name={cur.details.device === d.id ? "radio-button-on" : "radio-button-off"} size={18} color={cur.details.device === d.id ? t.accent : t.faint} />
              <T size={14} style={{ flex: 1 }}>{d.name}</T>
            </Pressable>
          ))}
        </View>
      ) : null}
    </Sheet>
  );
}

export function SettingsSheet({ visible, onClose }: { visible: boolean; onClose: () => void }) {
  const t = useTheme();
  const [asPlayer, setAsPlayer] = React.useState(true);
  const [lockScreen, setLockScreen] = React.useState(true);
  React.useEffect(() => { phonePlayerEnabled().then(setAsPlayer); lockScreenEnabled().then(setLockScreen); }, [visible]);
  const server = useStore((s) => s.server);
  const name = useStore((s) => s.serverName);
  const connected = useStore((s) => s.connected);
  const theme = useStore((s) => s.theme);
  return (
    <Sheet visible={visible} onClose={onClose} title="Settings">
      <View style={{ padding: 12, gap: 6 }}>
        <Faint size={13}>Server</Faint>
        <T weight="semibold">{name || "Tonearm"}</T>
        <Muted size={13}>{server?.replace(/^https?:\/\//, "")} · {connected ? "connected" : "reconnecting…"}</Muted>
        <Pressable onPress={() => { disconnectLive(); saveServer(null); setState({ server: null, serverName: null, zones: {} }); onClose(); }}
          style={{ alignSelf: "flex-start", marginTop: 6, paddingVertical: 8, paddingHorizontal: 12, borderRadius: 8, borderWidth: 1, borderColor: t.line }}>
          <T size={14}>Change server</T>
        </Pressable>
      </View>
      {phonePlayerSupported ? (
        <Pressable onPress={() => { const v = !asPlayer; setAsPlayer(v); setPhonePlayerEnabled(v); }}
          accessibilityRole="switch" accessibilityState={{ checked: asPlayer }}
          style={{ flexDirection: "row", alignItems: "center", gap: 12, padding: 12 }}>
          <Icon name={asPlayer ? "checkbox" : "square-outline"} color={asPlayer ? t.accent : t.faint} />
          <View style={{ flex: 1 }}>
            <T weight="semibold">Use this phone as a player</T>
            <Muted size={13}>Offer this phone in "Play on", for headphones and Bluetooth.</Muted>
          </View>
        </Pressable>
      ) : null}
      {phonePlayerSupported ? (
        <Pressable onPress={() => { const v = !lockScreen; setLockScreen(v); setLockScreenEnabled(v); }}
          accessibilityRole="switch" accessibilityState={{ checked: lockScreen }}
          style={{ flexDirection: "row", alignItems: "center", gap: 12, padding: 12 }}>
          <Icon name={lockScreen ? "checkbox" : "square-outline"} color={lockScreen ? t.accent : t.faint} />
          <View style={{ flex: 1 }}>
            <T weight="semibold">Lock screen and volume buttons</T>
            <Muted size={13}>Control the selected zone from the lock screen, and step its volume with the phone's buttons.</Muted>
          </View>
        </Pressable>
      ) : null}
      <View style={{ padding: 12, gap: 8 }}>
        <Faint size={13}>Appearance</Faint>
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 10 }}>
          {Object.values(THEMES).map((th) => (
            <Pressable key={th.id} onPress={() => { setState({ theme: th.id }); saveTheme(th.id); }} accessibilityRole="radio" accessibilityState={{ checked: theme === th.id }}
              style={{ width: 140, padding: 8, gap: 6, borderRadius: 10, borderWidth: 2, borderColor: theme === th.id ? t.accent : t.line, backgroundColor: t.bg }}>
              <View style={{ flexDirection: "row", height: 32, borderRadius: 6, overflow: "hidden" }}>
                {[th.bg, th.surface, th.text, th.accent].map((c, i) => <View key={i} style={{ flex: 1, backgroundColor: c }} />)}
              </View>
              <T size={14} weight="semibold">{th.name}</T>
            </Pressable>
          ))}
        </View>
      </View>
      <Faint size={12} style={{ padding: 12 }}>Library folders, metadata sources and provenance editing are in Tonearm on your computer.</Faint>
    </Sheet>
  );
}
