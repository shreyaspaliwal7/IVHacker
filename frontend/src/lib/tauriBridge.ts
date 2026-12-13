export function isTauriRuntime(): boolean {
  return (
    typeof window !== "undefined" &&
    ("__TAURI_INTERNALS__" in window || "__TAURI__" in window)
  );
}

export function resolveApiBase(): string {
  if (import.meta.env.VITE_API_BASE) {
    return import.meta.env.VITE_API_BASE;
  }
  return isTauriRuntime() ? "http://127.0.0.1:8000" : "";
}

export function resolveWsUrl(sessionId: string, token?: string): string {
  const encoded = encodeURIComponent(sessionId);
  const qs = token ? `?token=${encodeURIComponent(token)}` : "";
  if (import.meta.env.VITE_API_BASE) {
    const base = import.meta.env.VITE_API_BASE.replace(/^http/, "ws").replace(/\/$/, "");
    return `${base}/ws/session/${encoded}${qs}`;
  }
  if (isTauriRuntime()) {
    return `ws://127.0.0.1:8000/ws/session/${encoded}${qs}`;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws/session/${encoded}${qs}`;
}

export interface ShortcutActionPayload {
  action: "trigger_ai" | "set_style" | "toggle_pin" | "scroll_up" | "scroll_down";
  style: string | null;
}

export interface OverlayRuntimeState {
  click_through: boolean;
  capture_excluded: boolean;
}

export async function getOverlayState(): Promise<OverlayRuntimeState> {
  if (!isTauriRuntime()) {
    return { click_through: false, capture_excluded: false };
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<OverlayRuntimeState>("get_overlay_state");
}

export async function toggleClickThroughCommand(): Promise<boolean> {
  if (!isTauriRuntime()) {
    return false;
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<boolean>("toggle_click_through");
}

export async function setClickThroughCommand(enabled: boolean): Promise<boolean> {
  if (!isTauriRuntime()) {
    return enabled;
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<boolean>("set_click_through", { enabled });
}

export async function reassertStealthCommand(): Promise<boolean> {
  if (!isTauriRuntime()) {
    return false;
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<boolean>("reassert_stealth");
}

export async function quitAppCommand(): Promise<void> {
  if (!isTauriRuntime()) {
    return;
  }
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke<void>("quit_app");
}

export async function subscribeTauriOverlayEvents(handlers: {
  onShortcut: (payload: ShortcutActionPayload) => void;
  onClickThroughChanged: (enabled: boolean) => void;
}): Promise<() => void> {
  if (!isTauriRuntime()) {
    return () => {};
  }
  const { listen } = await import("@tauri-apps/api/event");
  const unlistenShortcut = await listen<ShortcutActionPayload>("ivhacker://shortcut", (evt) => {
    handlers.onShortcut(evt.payload);
  });
  const unlistenClickThrough = await listen<boolean>(
    "ivhacker://click-through-changed",
    (evt) => {
      handlers.onClickThroughChanged(Boolean(evt.payload));
    },
  );
  return () => {
    unlistenShortcut();
    unlistenClickThrough();
  };
}
