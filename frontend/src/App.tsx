import { useEffect, useState } from "react";
import { isTauriRuntime } from "./lib/tauriBridge";
import { Dashboard, type DashboardSection } from "./pages/Dashboard";
import { LiveSession } from "./pages/LiveSession";
import { Overlay } from "./pages/Overlay";

type RouteView =
  | { kind: "overlay" }
  | { kind: "live"; sessionId: string; token: string }
  | { kind: "dashboard"; section: DashboardSection };

function resolveRouteFromLocation(): RouteView {
  if (isTauriRuntime()) {
    return { kind: "overlay" };
  }
  if (typeof window === "undefined") {
    return { kind: "dashboard", section: "settings" };
  }
  const params = new URLSearchParams(window.location.search);
  const path = window.location.pathname;
  const lowerPath = path.toLowerCase();
  const hash = window.location.hash.toLowerCase();

  const liveMatch = path.match(/^\/live\/([^/]+)$/i);
  if (liveMatch) {
    return {
      kind: "live",
      sessionId: decodeURIComponent(liveMatch[1]),
      token: params.get("token") ?? "",
    };
  }

  if (params.get("mode") === "overlay" || lowerPath === "/overlay" || hash === "#/overlay") {
    return { kind: "overlay" };
  }
  if (lowerPath === "/data" || hash === "#/data") {
    return { kind: "dashboard", section: "data" };
  }
  if (lowerPath === "/sessions" || hash === "#/sessions") {
    return { kind: "dashboard", section: "sessions" };
  }
  if (lowerPath === "/workspaces" || hash === "#/workspaces") {
    return { kind: "dashboard", section: "workspaces" };
  }
  if (lowerPath === "/memory" || hash === "#/memory") {
    return { kind: "dashboard", section: "memory" };
  }
  return { kind: "dashboard", section: "settings" };
}

export default function App() {
  const [route, setRoute] = useState<RouteView>(resolveRouteFromLocation);

  useEffect(() => {
    if (isTauriRuntime()) return;
    const onPopState = () => setRoute(resolveRouteFromLocation());
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  if (route.kind === "live") {
    return <LiveSession sessionId={route.sessionId} token={route.token} />;
  }

  if (route.kind === "overlay") {
    return (
      <Overlay
        onExitOverlay={() => {
          if (!isTauriRuntime()) {
            window.history.pushState({}, "", "/settings");
          }
          setRoute({ kind: "dashboard", section: "settings" });
        }}
      />
    );
  }

  return (
    <Dashboard
      initialSection={route.section}
      onOpenOverlay={() => {
        if (!isTauriRuntime()) {
          window.history.pushState({}, "", "/overlay");
        }
        setRoute({ kind: "overlay" });
      }}
    />
  );
}
