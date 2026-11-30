// A small tab + stack navigator: four tabs, each with its own history.
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { BackHandler } from "react-native";

export type Tab = "home" | "library" | "versions" | "queue" | "now";
export type Route = { name: string; params?: any; key: number };

type Nav = {
  tab: Tab;
  stack: Route[];
  setTab: (t: Tab) => void;
  push: (name: string, params?: any) => void;
  back: () => boolean;
  openZones: () => void;
  openSettings: () => void;
};

const NavCtx = createContext<Nav | null>(null);
export const useNav = () => useContext(NavCtx)!;

let keySeq = 1;
const ROOT: Record<Tab, string> = { home: "Home", library: "Library", versions: "VersionsIndex", queue: "Queue", now: "NowPlaying" };

export function NavProvider({ children, openZones, openSettings }: {
  children: React.ReactNode; openZones: () => void; openSettings: () => void;
}) {
  const [tab, setTabState] = useState<Tab>("home");
  const [stacks, setStacks] = useState<Record<Tab, Route[]>>({
    home: [{ name: ROOT.home, key: 0 }], library: [{ name: ROOT.library, key: 0 }], versions: [{ name: ROOT.versions, key: 0 }],
    queue: [{ name: ROOT.queue, key: 0 }], now: [{ name: ROOT.now, key: 0 }],
  });
  const setTab = useCallback((t: Tab) => {
    // tapping the current tab again returns to its first page
    setTabState((cur) => {
      if (cur === t) setStacks((s) => ({ ...s, [t]: s[t].slice(0, 1) }));
      return t;
    });
  }, []);
  const push = useCallback((name: string, params?: any) => {
    // pages about albums and versions open in the tab you're on (Now Playing hands off to Library)
    setTabState((cur) => {
      const target: Tab = cur === "now" || cur === "queue" ? "library" : cur;   // Home keeps its own history
      setStacks((s) => ({ ...s, [target]: [...s[target], { name, params, key: keySeq++ }] }));
      return target;
    });
  }, []);
  const back = useCallback(() => {
    let handled = false;
    setStacks((s) => {
      if (s[tab].length > 1) {
        handled = true;
        return { ...s, [tab]: s[tab].slice(0, -1) };
      }
      return s;
    });
    return handled || stacks[tab].length > 1;
  }, [tab, stacks]);

  useEffect(() => {
    const sub = BackHandler.addEventListener("hardwareBackPress", () => back());
    return () => sub.remove();
  }, [back]);

  const value = useMemo(() => ({ tab, stack: stacks[tab], setTab, push, back, openZones, openSettings }),
    [tab, stacks, setTab, push, back, openZones, openSettings]);
  return <NavCtx.Provider value={value}>{children}</NavCtx.Provider>;
}
