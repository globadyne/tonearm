// Finding Tonearm on the network. The server announces itself over Bonjour/mDNS
// as _tonearm._tcp. On the web build there is no mDNS, so the page's own server
// is used (the web build is served by Tonearm itself).
import { Platform } from "react-native";
import { probe } from "./api";

export type Found = { name: string; url: string };

export async function discover(timeoutMs = 4000): Promise<Found[]> {
  if (Platform.OS === "web") {
    const origin = typeof window !== "undefined" ? window.location.origin : "";
    const name = origin ? await probe(origin) : null;
    return name ? [{ name, url: origin }] : [];
  }
  let Zeroconf: any;
  try {
    Zeroconf = require("react-native-zeroconf").default;
  } catch {
    return [];
  }
  return new Promise((resolve) => {
    const zc = new Zeroconf();
    const found = new Map<string, Found>();
    const done = () => {
      try { zc.stop(); zc.removeDeviceListeners(); } catch {}
      resolve([...found.values()]);
    };
    zc.on("resolved", (svc: any) => {
      const ip = (svc.addresses || []).find((a: string) => /^\d+\.\d+\.\d+\.\d+$/.test(a)) || svc.host;
      if (!ip) return;
      const url = `http://${ip}:${svc.port || 8686}`;
      found.set(url, { name: svc.txt?.name || svc.name?.replace(/^Tonearm on /, "") || ip, url });
    });
    zc.on("error", () => {});
    try {
      zc.scan("tonearm", "tcp", "local.");
    } catch {
      return resolve([]);
    }
    setTimeout(done, timeoutMs);
  });
}
