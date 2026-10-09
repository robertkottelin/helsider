import { attachListingMeta, parseAnnouncement } from "./parse";
import type { RefreshResult, Transaction } from "./types";

const API_URL = "https://api.news.eu.nasdaq.com/news/query.action";
const PAGE_SIZE = 200;
const MARKETS = ["Main Market, Helsinki", "First North Finland"];
const FINNISH_MARKETS = new Set(MARKETS);
// Dual-listed Finnish issuers that Nasdaq often tags as Stockholm on PDMR filings.
const DUAL_LISTED_FI = [
  "sampo",
  "nordea",
  "nokia",
  "telia",
  "stora enso",
  "ssab",
  "elisa",
  "fortum",
  "neste",
  "upm-kymmene",
  "upm",
  "orion",
];
const SOURCE_QUERIES = [
  { language: "en", cnscategory: "Managers' Transactions" },
  { language: "fi", cnscategory: "Johtohenkilöiden liiketoimet" },
];
const HEADERS = {
  "User-Agent":
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
  Accept: "application/json, text/html, */*",
};
const MAX_RETRIES = 3;
const REQUEST_DELAY_MS = 140;
const MAX_DETAIL_FETCH = 40;

export type ListingItem = {
  company?: string;
  messageUrl?: string;
  releaseTime?: string;
  disclosureId?: string | number;
  headline?: string;
  market?: string;
  language?: string;
  _query_lang?: string;
};

function sleep(ms: number) {
  return new Promise((r) => setTimeout(r, ms));
}

let lastRequest = 0;
let minDelay = REQUEST_DELAY_MS;
async function rateWait() {
  const elapsed = Date.now() - lastRequest;
  if (elapsed < minDelay) await sleep(minDelay - elapsed);
  lastRequest = Date.now();
}

async function nasdaqGet(url: string, params?: Record<string, string>): Promise<Response> {
  const full = params ? `${url}?${new URLSearchParams(params).toString()}` : url;
  let lastErr: unknown;
  for (let attempt = 0; attempt < MAX_RETRIES; attempt++) {
    try {
      await rateWait();
      const res = await fetch(full, { headers: HEADERS });
      if (res.status === 429) {
        await sleep(5000 * (attempt + 1));
        continue;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return res;
    } catch (err) {
      lastErr = err;
      if (attempt === MAX_RETRIES - 1) throw err;
      await sleep(2000 * (attempt + 1));
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error("Max retries exceeded");
}

function parseReleaseTime(s: string): Date | null {
  const m = (s || "").trim().match(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) ([+-]\d{4})$/);
  if (!m) return null;
  const tz = `${m[3].slice(0, 3)}:${m[3].slice(3)}`;
  const d = new Date(`${m[1]}T${m[2]}${tz}`);
  return Number.isNaN(d.getTime()) ? null : d;
}

const HEADLINE_NOISE =
  /managers['’]?\s*transactions|johtohenkilöiden liiketoimet|johdon liiketoimet|yhtiötiedote|pörssitiedote|stock exchange release/gi;

function listingFingerprint(item: ListingItem): [string, number | null, string] {
  const company = (item.company || "").trim().toLowerCase();
  const rt = parseReleaseTime(item.releaseTime || "");
  const minute = rt ? Math.floor(rt.getTime() / 60000) : null;
  let tail = item.headline || "";
  for (const sep of [" – ", " - ", ": ", " ("]) {
    const parts = tail.split(sep);
    if (parts.length > 1) {
      tail = parts[parts.length - 1] ?? tail;
      break;
    }
  }
  tail = tail.replace(HEADLINE_NOISE, "");
  tail = tail.replace(/[^0-9a-zA-ZåäöÅÄÖéÉüÜ]+/g, " ").trim().toLowerCase();
  return [company, minute, tail];
}

function tailsRelated(a: string, b: string): boolean {
  if (!a || !b) return false;
  if (a === b || a.includes(b) || b.includes(a)) return true;
  const ta = new Set(a.split(/\s+/));
  const tb = new Set(b.split(/\s+/));
  for (const t of ta) {
    if (t.length >= 4 && tb.has(t)) return true;
  }
  for (const token of [...ta, ...tb]) {
    if (token.length < 6) continue;
    const other = ta.has(token) ? b : a;
    if (other.includes(token.slice(0, 6))) return true;
  }
  return false;
}

function dedupeListings(items: ListingItem[]): ListingItem[] {
  const enFps = new Set<string>();
  const enExact = new Set<string>();
  const enTails = new Map<string, string[]>();
  for (const item of items) {
    const lang = item.language || item._query_lang;
    if (lang !== "en") continue;
    const fp = listingFingerprint(item);
    enFps.add(fp.join("|"));
    enExact.add(`${(item.company || "").trim().toLowerCase()}|${item.releaseTime || ""}`);
    const key = `${fp[0]}|${fp[1]}`;
    const list = enTails.get(key) || [];
    list.push(fp[2]);
    enTails.set(key, list);
  }
  const out: ListingItem[] = [];
  const seen = new Set<string>();
  for (const item of items) {
    const did = String(item.disclosureId ?? "");
    if (seen.has(did)) continue;
    const lang = item.language || item._query_lang;
    if (lang === "fi") {
      const fp = listingFingerprint(item);
      if (fp[2] && enFps.has(fp.join("|"))) continue;
      const tails = enTails.get(`${fp[0]}|${fp[1]}`) || [];
      if (tails.some((t) => tailsRelated(fp[2], t))) continue;
      if (!fp[2]) {
        const key = `${(item.company || "").trim().toLowerCase()}|${item.releaseTime || ""}`;
        if (enExact.has(key)) continue;
      }
    }
    seen.add(did);
    out.push(item);
  }
  return out;
}

async function fetchMarketListings(
  market: string,
  days: number,
  language: string,
  cnscategory: string,
): Promise<ListingItem[]> {
  const cutoff = Date.now() - days * 86400000;
  const items: ListingItem[] = [];
  let start = 0;
  while (true) {
    const res = await nasdaqGet(API_URL, {
      type: "json",
      showCompany: "true",
      showAttachments: "true",
      countResults: "false",
      market,
      cnscategory,
      language,
      limit: String(PAGE_SIZE),
      start: String(start),
    });
    const data = (await res.json()) as { results?: { item?: ListingItem | ListingItem[] } };
    let pageItems = data.results?.item ?? [];
    if (!Array.isArray(pageItems)) pageItems = pageItems ? [pageItems] : [];
    if (!pageItems.length) break;

    let pageHadRecent = false;
    for (const item of pageItems) {
      const rt = parseReleaseTime(item.releaseTime || "");
      if (rt && rt.getTime() < cutoff) continue;
      items.push({ ...item, _query_lang: language });
      pageHadRecent = true;
    }
    if (pageItems.length < PAGE_SIZE) break;
    const lastRt = parseReleaseTime(pageItems[pageItems.length - 1]?.releaseTime || "");
    if ((lastRt && lastRt.getTime() < cutoff) || !pageHadRecent) break;
    start += PAGE_SIZE;
  }
  return items;
}

function companyKey(name: string | undefined): string {
  return (name || "").trim().toLowerCase();
}

function isDualListedFinnish(company: string): boolean {
  const c = companyKey(company);
  return DUAL_LISTED_FI.some((k) => c === k || c.startsWith(`${k} `) || c.startsWith(`${k},`));
}

function keepFinnishListing(item: ListingItem, finnishCompanies: Set<string>): boolean {
  if (!item.market || FINNISH_MARKETS.has(item.market)) return true;
  const company = companyKey(item.company);
  return finnishCompanies.has(company) || isDualListedFinnish(item.company || "");
}

function asFinnishMarket(item: ListingItem): ListingItem {
  if (item.market && FINNISH_MARKETS.has(item.market)) return item;
  if (item.market === "Main Market, Stockholm") {
    return { ...item, market: "Main Market, Helsinki" };
  }
  if ((item.market || "").includes("First North")) {
    return { ...item, market: "First North Finland" };
  }
  return item;
}

export async function fetchListings(days: number): Promise<ListingItem[]> {
  const all: ListingItem[] = [];
  const seen = new Set<string>();
  for (const market of MARKETS) {
    for (const query of SOURCE_QUERIES) {
      try {
        const marketItems = await fetchMarketListings(market, days, query.language, query.cnscategory);
        for (const item of marketItems) {
          const did = String(item.disclosureId ?? "");
          if (seen.has(did)) continue;
          seen.add(did);
          all.push(item);
        }
      } catch {
        // Keep going if one market/language fails.
      }
    }
  }
  const finnishCompanies = new Set(
    all.filter((item) => !item.market || FINNISH_MARKETS.has(item.market)).map((item) => companyKey(item.company)),
  );
  const filtered = all.filter((item) => keepFinnishListing(item, finnishCompanies)).map(asFinnishMarket);
  const deduped = dedupeListings(filtered);
  deduped.sort((a, b) => {
    const ra = parseReleaseTime(a.releaseTime || "")?.getTime() ?? 0;
    const rb = parseReleaseTime(b.releaseTime || "")?.getTime() ?? 0;
    return rb - ra;
  });
  return deduped;
}

export type RefreshOptions = {
  maxDetails?: number;
  delayMs?: number;
  reparseKnown?: boolean;
};

export async function refreshFromNasdaq(
  days: number,
  knownIds: string[],
  options?: RefreshOptions,
): Promise<RefreshResult> {
  if (options?.delayMs) minDelay = options.delayMs;
  const listings = await fetchListings(days);
  const have = new Set(knownIds.map(String));
  const toFetch = options?.reparseKnown
    ? listings.filter((item) => item.messageUrl)
    : listings.filter((item) => !have.has(String(item.disclosureId ?? "")));
  const reused = listings.length - toFetch.length;
  const cap = options?.maxDetails ?? MAX_DETAIL_FETCH;
  const truncated = toFetch.length > cap;
  const batch = toFetch.slice(0, cap);

  const transactions: Transaction[] = [];
  let errors = 0;
  let unparsed = 0;
  let done = 0;

  let cursor = 0;
  const workers = Math.min(3, Math.max(1, batch.length));
  await Promise.all(
    Array.from({ length: workers }, async () => {
      while (cursor < batch.length) {
        const item = batch[cursor++];
        if (!item.messageUrl) {
          unparsed += 1;
          done += 1;
          continue;
        }
        try {
          const res = await nasdaqGet(item.messageUrl);
          const html = await res.text();
          const parsed = parseAnnouncement(html);
          if (!parsed.length) unparsed += 1;
          for (const txn of parsed) transactions.push(attachListingMeta(txn, item));
        } catch {
          errors += 1;
        }
        done += 1;
        if (done % 25 === 0 || done === batch.length) {
          console.log(`pdmr details ${done}/${batch.length} parsed=${transactions.length} unparsed=${unparsed} errors=${errors}`);
        }
      }
    }),
  );

  return {
    transactions,
    listings: listings.length,
    reused,
    fetched: batch.length,
    parsed: transactions.length,
    unparsed,
    errors,
    truncated,
    days,
    fetchedAt: new Date().toISOString(),
  };
}
