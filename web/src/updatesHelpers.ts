export const UPDATES_DAILY_CHECK_STORAGE_KEY = "crosstalk.updates.dailyCheck";

export interface DailyUpdateCache {
  dayKey: string;
  aheadCount: number;
  checkedAt: string;
}

export function getLocalDayKey(date: Date = new Date()): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function shouldRunDailyUpdateCheck(
  cache: DailyUpdateCache | null,
  todayKey: string = getLocalDayKey()
): boolean {
  if (!cache || typeof cache.dayKey !== "string") return true;
  return cache.dayKey !== todayKey;
}

export function readDailyUpdateCache(): DailyUpdateCache | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(UPDATES_DAILY_CHECK_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<DailyUpdateCache> | null;
    if (
      !parsed ||
      typeof parsed.dayKey !== "string" ||
      typeof parsed.aheadCount !== "number" ||
      !Number.isFinite(parsed.aheadCount)
    ) {
      return null;
    }
    return {
      dayKey: parsed.dayKey,
      aheadCount: Math.max(0, Math.floor(parsed.aheadCount)),
      checkedAt: typeof parsed.checkedAt === "string" ? parsed.checkedAt : "",
    };
  } catch {
    return null;
  }
}

export function writeDailyUpdateCache(entry: DailyUpdateCache): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      UPDATES_DAILY_CHECK_STORAGE_KEY,
      JSON.stringify({
        dayKey: entry.dayKey,
        aheadCount: Math.max(0, Math.floor(entry.aheadCount)),
        checkedAt: entry.checkedAt,
      })
    );
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}
