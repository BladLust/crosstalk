import type { Language } from "./i18n";

export interface CalendarCell {
  dateStr: string;
  day: number;
  inMonth: boolean;
}

export interface HighlightSegment {
  text: string;
  match: boolean;
}

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

export function formatIsoDateParts(year: number, monthIndex: number, day: number): string {
  return `${year}-${pad2(monthIndex + 1)}-${pad2(day)}`;
}

export function parseIsoDate(isoDate: string | null | undefined): {
  year: number;
  monthIndex: number;
  day: number;
} | null {
  if (!isoDate) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  return { year, monthIndex: month - 1, day };
}

export function shiftYearMonth(
  year: number,
  monthIndex: number,
  deltaMonths: number
): { year: number; monthIndex: number } {
  const total = year * 12 + monthIndex + deltaMonths;
  const nextYear = Math.floor(total / 12);
  const nextMonth = ((total % 12) + 12) % 12;
  return { year: nextYear, monthIndex: nextMonth };
}

export function getLocalTodayIso(now: Date = new Date()): string {
  return formatIsoDateParts(now.getFullYear(), now.getMonth(), now.getDate());
}

/**
 * Build a Sun..Sat monthly calendar grid (5 or 6 rows, 35 or 42 cells) using pure UTC math
 * so DST transitions never duplicate or skip a date.
 */
export function buildCalendarMonthGrid(year: number, monthIndex: number): CalendarCell[] {
  const firstDow = new Date(Date.UTC(year, monthIndex, 1)).getUTCDay(); // 0 = Sun .. 6 = Sat
  const daysInMonth = new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate();
  const prevMonth = shiftYearMonth(year, monthIndex, -1);
  const daysInPrevMonth = new Date(Date.UTC(prevMonth.year, prevMonth.monthIndex + 1, 0)).getUTCDate();
  const nextMonth = shiftYearMonth(year, monthIndex, 1);

  const cells: CalendarCell[] = [];

  for (let i = firstDow - 1; i >= 0; i--) {
    const day = daysInPrevMonth - i;
    cells.push({
      dateStr: formatIsoDateParts(prevMonth.year, prevMonth.monthIndex, day),
      day,
      inMonth: false,
    });
  }

  for (let day = 1; day <= daysInMonth; day++) {
    cells.push({
      dateStr: formatIsoDateParts(year, monthIndex, day),
      day,
      inMonth: true,
    });
  }

  const totalCells = cells.length <= 35 ? 35 : 42;
  let nextDay = 1;
  while (cells.length < totalCells) {
    cells.push({
      dateStr: formatIsoDateParts(nextMonth.year, nextMonth.monthIndex, nextDay),
      day: nextDay,
      inMonth: false,
    });
    nextDay += 1;
  }

  return cells;
}

const EN_MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

export function formatMonthTitle(year: number, monthIndex: number, lang: Language): string {
  if (lang === "en") {
    return `${EN_MONTHS[monthIndex] || ""} ${year}`.trim();
  }
  return `${year} 年 ${monthIndex + 1} 月`;
}

export function weekdayLabels(lang: Language): readonly string[] {
  return lang === "en"
    ? ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
    : ["日", "一", "二", "三", "四", "五", "六"];
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function splitHighlightSegments(text: string, terms: string[]): HighlightSegment[] {
  if (!text) return [];
  const cleaned = Array.from(
    new Set(
      terms
        .map((t) => t.trim())
        .filter((t) => t.length > 0)
    )
  ).sort((a, b) => b.length - a.length);
  if (cleaned.length === 0) return [{ text, match: false }];

  const re = new RegExp(`(${cleaned.map(escapeRegExp).join("|")})`, "gi");
  const out: HighlightSegment[] = [];
  let last = 0;
  for (const m of text.matchAll(re)) {
    const idx = m.index ?? -1;
    if (idx < 0 || m[0].length === 0) continue;
    if (idx > last) {
      out.push({ text: text.slice(last, idx), match: false });
    }
    out.push({ text: m[0], match: true });
    last = idx + m[0].length;
  }
  if (last < text.length) {
    out.push({ text: text.slice(last), match: false });
  }
  return out;
}
