import { describe, expect, it } from "vitest";
import {
  ALERT_DISMISS_MAX_KEYS,
  ALERT_DISMISS_TTL_MS,
  buildAlertSyncKeys,
  isAlertDismissed,
  isInAppAlertsEnabled,
  keysMatch,
  recordAlertDismiss,
  setInAppAlertsEnabled,
  type StorageLike,
} from "./alertSync";

function createMemoryStorage(): StorageLike {
  const store = new Map<string, string>();
  return {
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => {
      store.set(key, value);
    },
  };
}

describe("buildAlertSyncKeys", () => {
  it("produces id and timestamp keys when both id and detected_at are present", () => {
    const keys = buildAlertSyncKeys(
      { id: 42, symbol: "btctry", detected_at: 1700000123.9 },
      "radar",
    );
    expect(keys).toEqual(["id:radar:42", "ts:radar:BTCTRY:1700000123"]);
  });

  it("produces event_key when id is absent", () => {
    const keys = buildAlertSyncKeys(
      { event_key: "evt-99", symbol: "ETH_TRY", triggered_at: 1700000500 },
      "rising",
    );
    expect(keys).toEqual(["ev:rising:evt-99", "ts:rising:ETH_TRY:1700000500"]);
  });

  it("falls back to message key when id, event_key, and timestamp are missing", () => {
    const keys = buildAlertSyncKeys(
      { symbol: "avaxtry", message: "  Sert hareket tespit edildi  " },
      "alarm",
    );
    expect(keys).toEqual(["msg:alarm:AVAXTRY:Sert hareket tespit edildi"]);
  });
});

describe("keysMatch", () => {
  it("returns true when at least one key overlaps", () => {
    expect(keysMatch(["id:radar:1", "ts:radar:BTC:10"], ["ts:radar:BTC:10"])).toBe(true);
  });

  it("returns false when arrays are disjoint or empty", () => {
    expect(keysMatch(["id:radar:1"], ["id:radar:2"])).toBe(false);
    expect(keysMatch([], ["id:radar:2"])).toBe(false);
  });
});

describe("recordAlertDismiss & isAlertDismissed", () => {
  it("remembers dismissed keys within TTL and expires them afterwards", () => {
    const storage = createMemoryStorage();
    const t0 = 1_700_000_000_000;
    const keys = ["id:radar:101", "ts:radar:BTCTRY:1700000"];

    recordAlertDismiss(keys, t0, storage);

    expect(isAlertDismissed(["id:radar:101"], t0 + 10_000, storage)).toBe(true);
    expect(isAlertDismissed(["ts:radar:BTCTRY:1700000"], t0 + ALERT_DISMISS_TTL_MS, storage)).toBe(true);
    expect(isAlertDismissed(["id:radar:101"], t0 + ALERT_DISMISS_TTL_MS + 1, storage)).toBe(false);
  });

  it("caps stored dismissed keys at ALERT_DISMISS_MAX_KEYS keeping newest", () => {
    const storage = createMemoryStorage();
    const base = 1_700_000_000_000;

    for (let i = 0; i < ALERT_DISMISS_MAX_KEYS + 25; i++) {
      recordAlertDismiss([`id:radar:${i}`], base + i, storage);
    }

    const latestNow = base + ALERT_DISMISS_MAX_KEYS + 25;
    expect(isAlertDismissed(["id:radar:0"], latestNow, storage)).toBe(false);
    expect(isAlertDismissed([`id:radar:${ALERT_DISMISS_MAX_KEYS + 24}`], latestNow, storage)).toBe(true);
  });
});

describe("in-app alerts preference", () => {
  it("defaults to true and persists false/true toggles", () => {
    const storage = createMemoryStorage();
    expect(isInAppAlertsEnabled(storage)).toBe(true);

    setInAppAlertsEnabled(false, storage);
    expect(isInAppAlertsEnabled(storage)).toBe(false);

    setInAppAlertsEnabled(true, storage);
    expect(isInAppAlertsEnabled(storage)).toBe(true);
  });
});
