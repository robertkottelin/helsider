import { parseReleaseDate, parseTxnDate } from "@/lib/pdmr/analytics";
import type { TxnType } from "@/lib/pdmr/types";

const eur0 = new Intl.NumberFormat("en-GB", {
  maximumFractionDigits: 0,
  minimumFractionDigits: 0,
});
const eur4 = new Intl.NumberFormat("en-GB", {
  maximumFractionDigits: 4,
  minimumFractionDigits: 2,
});
const num0 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });

export function formatEur(value: number, signed = false): string {
  const body = `${eur0.format(Math.abs(value))} EUR`;
  if (!signed) return body;
  if (value > 0) return `+${body}`;
  if (value < 0) return `−${body}`;
  return body;
}

export function formatPrice(value: number): string {
  return eur4.format(value);
}

export function formatShares(value: number): string {
  return num0.format(value);
}

export function formatDay(raw: string | null | undefined): string {
  const d = parseTxnDate(raw);
  if (!d) return "—";
  return d.toISOString().slice(0, 10);
}

export function formatStamp(raw: string | null | undefined): string {
  const d = parseReleaseDate(raw);
  if (!d) return formatDay(raw);
  const iso = d.toISOString();
  return `${iso.slice(0, 10)} ${iso.slice(11, 16)}`;
}

export function typeVariant(type: TxnType): "buy" | "sell" | "other" {
  if (type === "BUY") return "buy";
  if (type === "SELL") return "sell";
  return "other";
}
