/**
 * Çoklu sekme / pencere arası bildirim kapatma senkronizasyonu.
 *
 * Bir pencerede kapatılan `RadarAlertModal` bildirimi, `BroadcastChannel` ve
 * `localStorage` (`storage` olayı + TTL) üzerinden diğer açık pencerelere
 * iletilir ve kapatılan bildirimin yeniden açılmasını engeller.
 */

export const ALERT_DISMISS_CHANNEL = "scalper-radar-alert-dismiss";
export const ALERT_DISMISS_STORAGE_KEY = "scalper_dismissed_alerts_v1";
export const ALERT_DISMISS_TTL_MS = 15 * 60 * 1000;
export const ALERT_DISMISS_MAX_KEYS = 200;

export type StorageLike = Pick<Storage, "getItem" | "setItem">;

export type AlertKeyInput = {
  id?: string | number;
  event_key?: string | number;
  symbol?: string;
  detected_at?: number | string | null;
  triggered_at?: number | string | null;
  message?: string;
  reason?: string;
  title?: string;
};

/**
 * İki farklı sekmenin aynı WS/REST bildirimini ortak anahtarla eşleştirebilmesi
 * için deterministik anahtar listesi üretir (rastgele fallback ID atanmadan ÖNCE çağrılmalı).
 */
export function buildAlertSyncKeys(raw: AlertKeyInput, kind: string): string[] {
  const keys: string[] = [];
  const k = String(kind || "radar");
  const sym = String(raw.symbol ?? "").toUpperCase();

  if (raw.id != null && raw.id !== "") {
    keys.push(`id:${k}:${String(raw.id)}`);
  }
  if (raw.event_key != null && raw.event_key !== "") {
    keys.push(`ev:${k}:${String(raw.event_key)}`);
  }

  const ts = Number(raw.detected_at ?? raw.triggered_at);
  if (Number.isFinite(ts) && ts > 0) {
    keys.push(`ts:${k}:${sym}:${Math.floor(ts)}`);
  }

  if (keys.length === 0) {
    const text = String(raw.message || raw.reason || raw.title || "").trim().slice(0, 120);
    keys.push(`msg:${k}:${sym}:${text}`);
  }

  return Array.from(new Set(keys));
}

export function keysMatch(a: readonly string[], b: readonly string[]): boolean {
  if (!a.length || !b.length) return false;
  const set = new Set(b);
  return a.some((key) => set.has(key));
}

export function pruneDismissedMap(
  map: Record<string, number>,
  nowMs: number,
): Record<string, number> {
  const valid: Array<[string, number]> = [];
  for (const [key, ts] of Object.entries(map)) {
    if (typeof ts === "number" && Number.isFinite(ts) && nowMs - ts <= ALERT_DISMISS_TTL_MS) {
      valid.push([key, ts]);
    }
  }
  if (valid.length > ALERT_DISMISS_MAX_KEYS) {
    valid.sort((a, b) => b[1] - a[1]);
    valid.length = ALERT_DISMISS_MAX_KEYS;
  }
  const out: Record<string, number> = {};
  for (const [key, ts] of valid) out[key] = ts;
  return out;
}

function defaultStorage(): StorageLike | null {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null;
  }
}

function readDismissedMap(storage: StorageLike | null, nowMs: number): Record<string, number> {
  if (!storage) return {};
  try {
    const raw = storage.getItem(ALERT_DISMISS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    return pruneDismissedMap(parsed as Record<string, number>, nowMs);
  } catch {
    return {};
  }
}

export function isAlertDismissed(
  keys: readonly string[],
  nowMs = Date.now(),
  storage: StorageLike | null = defaultStorage(),
): boolean {
  if (!keys.length) return false;
  const map = readDismissedMap(storage, nowMs);
  return keys.some((key) => key in map);
}

export function recordAlertDismiss(
  keys: readonly string[],
  nowMs = Date.now(),
  storage: StorageLike | null = defaultStorage(),
): Record<string, number> {
  const next = readDismissedMap(storage, nowMs);
  for (const key of keys) {
    if (key) next[key] = nowMs;
  }
  const pruned = pruneDismissedMap(next, nowMs);
  if (storage) {
    try {
      storage.setItem(ALERT_DISMISS_STORAGE_KEY, JSON.stringify(pruned));
    } catch {
      /* gizli mod veya kota doluysa sessiz geç */
    }
  }
  return pruned;
}

export function broadcastAlertDismiss(keys: readonly string[], nowMs = Date.now()): void {
  if (!keys.length) return;
  recordAlertDismiss(keys, nowMs);
  if (typeof BroadcastChannel === "undefined") return;
  try {
    const ch = new BroadcastChannel(ALERT_DISMISS_CHANNEL);
    ch.postMessage({ type: "dismiss", keys: [...keys], at: nowMs });
    ch.close();
  } catch {
    /* BroadcastChannel desteklenmiyorsa storage olayı devralır */
  }
}

export function subscribeAlertDismiss(onDismiss: (keys: string[]) => void): () => void {
  let ch: BroadcastChannel | null = null;
  if (typeof BroadcastChannel !== "undefined") {
    try {
      ch = new BroadcastChannel(ALERT_DISMISS_CHANNEL);
      ch.onmessage = (event: MessageEvent) => {
        const data = event?.data;
        if (data?.type === "dismiss" && Array.isArray(data.keys) && data.keys.length > 0) {
          onDismiss(data.keys.map(String));
        }
      };
    } catch {
      ch = null;
    }
  }

  const onStorage = (event: StorageEvent) => {
    if (event.key !== ALERT_DISMISS_STORAGE_KEY || !event.newValue) return;
    try {
      const parsed = JSON.parse(event.newValue);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return;
      const pruned = pruneDismissedMap(parsed as Record<string, number>, Date.now());
      const keys = Object.keys(pruned);
      if (keys.length > 0) onDismiss(keys);
    } catch {
      /* bozuk JSON'ı yoksay */
    }
  };

  if (typeof window !== "undefined") {
    window.addEventListener("storage", onStorage);
  }

  return () => {
    if (ch) {
      try { ch.close(); } catch { /* sessiz geç */ }
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("storage", onStorage);
    }
  };
}

export const IN_APP_ALERTS_ENABLED_KEY = "scalper_in_app_alerts_enabled_v1";
export const IN_APP_ALERTS_EVENT = "scalper-in-app-alerts-pref";

export function isInAppAlertsEnabled(storage: StorageLike | null = defaultStorage()): boolean {
  if (!storage) return true;
  try {
    const raw = storage.getItem(IN_APP_ALERTS_ENABLED_KEY);
    if (raw === "0" || raw === "false") return false;
    return true;
  } catch {
    return true;
  }
}

export function setInAppAlertsEnabled(
  enabled: boolean,
  storage: StorageLike | null = defaultStorage(),
): void {
  if (storage) {
    try {
      storage.setItem(IN_APP_ALERTS_ENABLED_KEY, enabled ? "1" : "0");
    } catch {
      /* gizli mod veya kota doluysa sessiz geç */
    }
  }
  if (typeof window !== "undefined") {
    try {
      window.dispatchEvent(new CustomEvent(IN_APP_ALERTS_EVENT, { detail: { enabled } }));
    } catch {
      /* sessiz geç */
    }
  }
  if (typeof BroadcastChannel !== "undefined") {
    try {
      const ch = new BroadcastChannel(ALERT_DISMISS_CHANNEL);
      ch.postMessage({ type: "pref", enabled });
      ch.close();
    } catch {
      /* BroadcastChannel desteklenmiyorsa storage olayı devralır */
    }
  }
}

export function subscribeInAppAlertsEnabled(onChange: (enabled: boolean) => void): () => void {
  let ch: BroadcastChannel | null = null;
  if (typeof BroadcastChannel !== "undefined") {
    try {
      ch = new BroadcastChannel(ALERT_DISMISS_CHANNEL);
      ch.onmessage = (event: MessageEvent) => {
        const data = event?.data;
        if (data?.type === "pref" && typeof data.enabled === "boolean") {
          onChange(data.enabled);
        }
      };
    } catch {
      ch = null;
    }
  }

  const onCustom = (event: Event) => {
    const detail = (event as CustomEvent<{ enabled?: boolean }>)?.detail;
    if (typeof detail?.enabled === "boolean") {
      onChange(detail.enabled);
    }
  };

  const onStorage = (event: StorageEvent) => {
    if (event.key !== IN_APP_ALERTS_ENABLED_KEY) return;
    onChange(event.newValue !== "0" && event.newValue !== "false");
  };

  if (typeof window !== "undefined") {
    window.addEventListener(IN_APP_ALERTS_EVENT, onCustom);
    window.addEventListener("storage", onStorage);
  }

  return () => {
    if (ch) {
      try { ch.close(); } catch { /* sessiz geç */ }
    }
    if (typeof window !== "undefined") {
      window.removeEventListener(IN_APP_ALERTS_EVENT, onCustom);
      window.removeEventListener("storage", onStorage);
    }
  };
}
