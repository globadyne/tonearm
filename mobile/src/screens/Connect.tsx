import React, { useEffect, useState } from "react";
import { ActivityIndicator, Platform, Pressable, TextInput, View } from "react-native";
import { connectLive, normaliseAddress, probe } from "../api";
import { discover, Found } from "../discovery";
import { saveServer, setState } from "../store";
import { FONT } from "../theme";
import { Button, Faint, Icon, Muted, T, useTheme } from "../ui";

export function connectTo(url: string, name: string) {
  setState({ server: url, serverName: name, zones: {}, peaks: {} });
  saveServer(url);
  connectLive();
}

export default function Connect() {
  const t = useTheme();
  const [found, setFound] = useState<Found[] | null>(null);
  const [addr, setAddr] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const search = async () => {
    setFound(null);
    const f = await discover();
    setFound(f);
    if (f.length === 1 && Platform.OS === "web") connectTo(f[0].url, f[0].name);
  };
  useEffect(() => { search(); }, []);

  const manual = async () => {
    if (!addr.trim()) return;
    setBusy(true); setErr(null);
    const url = normaliseAddress(addr);
    const name = await probe(url);
    setBusy(false);
    if (name) connectTo(url, name);
    else setErr(`No Tonearm server answered at ${url}. Check the address and that Tonearm is running.`);
  };

  return (
    <View style={{ flex: 1, padding: 24, justifyContent: "center", gap: 18, maxWidth: 520, width: "100%", alignSelf: "center" }}>
      <T size={40} weight="title">Tonearm</T>
      <Muted size={16}>Connect to the Tonearm server on your network.</Muted>

      <View style={{ gap: 8 }}>
        <T weight="semibold">On this network</T>
        {found === null ? (
          <View style={{ flexDirection: "row", gap: 10, alignItems: "center", paddingVertical: 10 }}>
            <ActivityIndicator color={t.accent} /><Muted>Looking for Tonearm…</Muted>
          </View>
        ) : found.length ? found.map((f) => (
          <Pressable key={f.url} onPress={() => connectTo(f.url, f.name)}
            style={({ pressed }) => ({ flexDirection: "row", alignItems: "center", gap: 12, padding: 14, borderRadius: 10, backgroundColor: pressed ? t.surface2 : t.surface, borderWidth: 1, borderColor: t.line })}>
            <Icon name="server-outline" color={t.accent} />
            <View style={{ flex: 1 }}><T weight="semibold">{f.name}</T><Faint size={13}>{f.url.replace(/^https?:\/\//, "")}</Faint></View>
            <Icon name="chevron-forward" size={18} color={t.faint} />
          </Pressable>
        )) : (
          <View style={{ gap: 8 }}>
            <Muted>No server found. Make sure Tonearm is running and this phone is on the same Wi-Fi.</Muted>
            <Button label="Search again" icon="refresh" onPress={search} style={{ alignSelf: "flex-start" }} />
          </View>
        )}
      </View>

      <View style={{ gap: 8 }}>
        <T weight="semibold">Or enter its address</T>
        <View style={{ flexDirection: "row", gap: 8 }}>
          <TextInput value={addr} onChangeText={setAddr} placeholder="192.168.1.20" placeholderTextColor={t.faint}
            autoCapitalize="none" autoCorrect={false} keyboardType="url" onSubmitEditing={manual} returnKeyType="go"
            style={{ flex: 1, color: t.text, fontFamily: FONT.body, fontSize: 16, backgroundColor: t.surface, borderWidth: 1, borderColor: t.line, borderRadius: 8, paddingHorizontal: 12, paddingVertical: 10 }} />
          <Button label={busy ? "…" : "Connect"} primary onPress={manual} />
        </View>
        {err ? <T color={t.rose} size={14}>{err}</T> : <Faint size={13}>Port 8686 is used if you leave it out.</Faint>}
      </View>
    </View>
  );
}
