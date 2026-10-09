import type { FilterState, Transaction, TxnType } from "./types";

export function applyFilters(rows: Transaction[], filters: FilterState): Transaction[] {
  return rows.filter((row) => {
    if (filters.hideOther && row.txn_type !== "BUY" && row.txn_type !== "SELL") {
      // An explicit company selection should still surface incentive / other filings
      // (e.g. Orion only reports share-based awards in the current window).
      if (!filters.companies.length || !filters.companies.includes(row.issuer)) return false;
    }
    if (filters.markets.length && !filters.markets.includes(row.market)) return false;
    if (filters.companies.length && !filters.companies.includes(row.issuer)) return false;
    if (filters.txnType !== "All" && row.txn_type !== filters.txnType) return false;
    if (filters.minValue > 0 && row.total_value < filters.minValue) return false;
    return true;
  });
}

export function parseReleaseDate(raw: string | null | undefined): Date | null {
  if (!raw) return null;
  const m = raw.trim().match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\s*([+-]\d{4}))?/);
  if (m) {
    const tz = m[3] ? `${m[3].slice(0, 3)}:${m[3].slice(3)}` : "Z";
    const d = new Date(`${m[1]}T${m[2]}${tz === "Z" ? "Z" : tz}`);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const iso = new Date(raw);
  return Number.isNaN(iso.getTime()) ? null : iso;
}

export function parseTxnDate(raw: string | null | undefined): Date | null {
  if (!raw) return null;
  const m = raw.trim().match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return parseReleaseDate(raw);
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  return Number.isNaN(d.getTime()) ? null : d;
}

export function inLastDays(row: Transaction, days: number, now = Date.now()): boolean {
  const rt = parseReleaseDate(row.release_time);
  if (rt) return now - rt.getTime() <= days * 86400000;
  const td = parseTxnDate(row.txn_date);
  if (!td) return false;
  return now - td.getTime() <= days * 86400000;
}

export function uniqueSorted(values: Array<string | undefined | null>): string[] {
  return [...new Set(values.filter((v): v is string => Boolean(v && v.trim())))].sort((a, b) =>
    a.localeCompare(b),
  );
}

export function sumByType(rows: Transaction[], type: TxnType): number {
  return rows.reduce((s, r) => (r.txn_type === type ? s + r.total_value : s), 0);
}

export function groupSum(
  rows: Transaction[],
  key: (row: Transaction) => string,
): Array<{ name: string; value: number }> {
  const map = new Map<string, number>();
  for (const row of rows) {
    const k = key(row);
    map.set(k, (map.get(k) || 0) + row.total_value);
  }
  return [...map.entries()]
    .map(([name, value]) => ({ name, value }))
    .sort((a, b) => b.value - a.value);
}

export function isoWeekKey(d: Date): string {
  const date = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  const day = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() + 4 - day);
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1));
  const week = Math.ceil(((date.getTime() - yearStart.getTime()) / 86400000 + 1) / 7);
  return `${week}-${date.getUTCFullYear()}`;
}

export function txnKey(row: Transaction): string {
  return [
    row.disclosure_id,
    row.txn_date || "",
    row.name,
    String(row.agg_volume),
    row.nature || "",
    row.venue || "",
  ].join("|");
}

export function mergeTransactions(base: Transaction[], extra: Transaction[]): Transaction[] {
  const map = new Map<string, Transaction>();
  for (const row of [...base, ...extra]) map.set(txnKey(row), row);
  return [...map.values()].sort((a, b) => {
    const ra = parseReleaseDate(a.release_time)?.getTime() ?? 0;
    const rb = parseReleaseDate(b.release_time)?.getTime() ?? 0;
    return rb - ra;
  });
}
