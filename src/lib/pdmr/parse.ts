import type { Transaction, TxnType } from "./types";

const RE = {
  name: /(?:Name|Nimi)\s*:\s*(.+)/i,
  position: /(?:Position|Asema)\s*:\s*(.+)/i,
  issuer: /(?:Issuer|Liikkeeseenlaskija)\s*:\s*(.+)/i,
  lei: /LEI\s*:\s*([A-Z0-9]{20})/i,
  notificationType: /(?:Notification type|Ilmoituksen luonne)\s*:\s*(.+)/i,
  reference: /(?:Reference number|Viitenumero)\s*:\s*(.+)/i,
  txnDate:
    /(?:Transaction date|Liiketoimen päivämäärä)\s*:\s*(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})/i,
  venue: /(?:Venue|Kauppapaikka)\s*:\s*(.+)/i,
  instrument: /(?:Instrument type|Instrumenttityyppi)\s*:\s*(.+)/i,
  isin: /ISIN\s*:\s*([A-Z]{2}[A-Z0-9]{9,10})/,
  nature: /(?:Nature of (?:the )?transaction|Liiketoimen luonne)\s*:\s*(.+)/i,
  detail:
    /\((\d+)\)\s*:\s*(?:Volume|Volyymi)\s*:\s*([\d\s,.]+?)\s*(?:Unit price|Yksikköhinta|Price)\s*:\s*([\d\s,.]+)\s*(?:EUR)?/i,
  detailBare:
    /^(?:Volume|Volyymi)\s*:?\s*([\d\s,.]+?)\s*(?:Unit price|Yksikköhinta|Price)\s*:\s*([\d\s,.]+)\s*(?:EUR)?/i,
  aggVolume:
    /(?:Volume|Volyymi)\s*:\s*([\d\s,.]+?)\s*(?:Volume weighted average price|Keskihinta)/i,
  aggPrice: /(?:Volume weighted average price|Keskihinta)\s*:\s*([\d\s,.]+)/i,
  aggPriceStandalone: /^(?:Volume weighted average price|Keskihinta)\s*:\s*([\d\s,.]+)/i,
  txnDateLine: /^(?:Transaction date|Liiketoimen päivämäärä)\s*:/i,
  wrappedField:
    /^(Name|Nimi|Position|Asema|Issuer|Liikkeeseenlaskija|Notification type|Ilmoituksen luonne|Reference number|Viitenumero|Transaction date|Liiketoimen päivämäärä|Venue|Kauppapaikka|Instrument type|Instrumenttityyppi|ISIN|Nature of (?:the )?transaction|Liiketoimen luonne|Volume weighted average price|Keskihinta|Volume|Volyymi)\s*:\s*$/i,
};

function decodeEntities(s: string): string {
  return s
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&#x([0-9a-f]+);/gi, (_, h: string) =>
      String.fromCharCode(parseInt(h, 16)),
    )
    .replace(/&#(\d+);/g, (_, n: string) => String.fromCharCode(Number(n)));
}

export function extractTextLines(html: string): string[] {
  const marker = html.search(/id=["']view-body["']/i);
  const mfn = marker < 0 ? html.search(/class=["'][^"']*mfn-body/i) : -1;
  const body = marker < 0 && mfn < 0 ? html.search(/<body\b/i) : -1;
  const start = marker >= 0 ? marker : mfn >= 0 ? mfn : body >= 0 ? body : 0;
  let chunk = html.slice(start);
  chunk = chunk.replace(/<script[\s\S]*?<\/script>/gi, " ");
  chunk = chunk.replace(/<style[\s\S]*?<\/style>/gi, " ");
  chunk = chunk.replace(/<br\s*\/?>/gi, "\n");
  chunk = chunk.replace(/<\/(p|div|tr|li|h[1-6]|blockquote)>/gi, "\n");
  chunk = chunk.replace(/<[^>]+>/g, "");
  return decodeEntities(chunk)
    .split("\n")
    .map((line) => line.replace(/\s+/g, " ").trim())
    .filter(Boolean);
}

export function cleanNum(raw: string): number {
  let s = raw.trim().replace(/ /g, "");
  if (s.includes(",") && !s.includes(".")) {
    if ((s.match(/,/g) || []).length > 1) {
      s = s.replace(/,/g, "");
    } else {
      const parts = s.split(",");
      if (parts.length === 2 && parts[1].length === 3) s = s.replace(",", "");
      else s = s.replace(",", ".");
    }
  } else if (s.includes(",") && s.includes(".")) {
    if (s.lastIndexOf(",") > s.lastIndexOf(".")) {
      s = s.replace(/\./g, "").replace(",", ".");
    } else {
      s = s.replace(/,/g, "");
    }
  }
  const n = Number(s);
  return Number.isFinite(n) ? n : 0;
}

export function normalizeTxnDate(raw: string | null | undefined): string | null {
  const value = (raw || "").trim();
  const iso = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (iso) return value;
  const fi = value.match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/);
  if (fi) {
    const day = Number(fi[1]);
    const month = Number(fi[2]);
    const year = Number(fi[3]);
    const d = new Date(Date.UTC(year, month - 1, day));
    if (d.getUTCFullYear() !== year || d.getUTCMonth() !== month - 1 || d.getUTCDate() !== day) {
      return null;
    }
    return `${year.toString().padStart(4, "0")}-${month.toString().padStart(2, "0")}-${day.toString().padStart(2, "0")}`;
  }
  return null;
}

function joinWrappedFields(lines: string[]): string[] {
  const out: string[] = [];
  for (let i = 0; i < lines.length; i++) {
    if (RE.wrappedField.test(lines[i]) && i + 1 < lines.length) {
      out.push(`${lines[i]} ${lines[i + 1]}`);
      i += 1;
      continue;
    }
    out.push(lines[i]);
  }
  return out;
}

function splitTransactionBlocks(lines: string[]): string[][] {
  const blocks: string[][] = [];
  let current: string[] = [];
  let currentHasDate = false;
  for (const line of lines) {
    if (/^_{4,}$/.test(line)) {
      if (current.length) {
        blocks.push(current);
        current = [];
        currentHasDate = false;
      }
      continue;
    }
    if (RE.txnDateLine.test(line) && currentHasDate) {
      blocks.push(current);
      current = [line];
      continue;
    }
    if (RE.txnDateLine.test(line)) currentHasDate = true;
    current.push(line);
  }
  if (current.length) blocks.push(current);
  return blocks.length ? blocks : [lines];
}

type PersonInfo = {
  name?: string;
  position?: string;
  related_pdmr?: string;
  related_pdmr_position?: string;
  issuer?: string;
};

function extractPersonInfo(lines: string[]): PersonInfo {
  const info: PersonInfo = {};
  let section: "subject" | "pdmr" | null = null;
  for (const line of lines) {
    const ll = line.toLowerCase();
    if (ll.includes("person subject to") || ll.includes("ilmoitusvelvollinen")) {
      section = "subject";
    } else if (ll.includes("person discharging") || ll.includes("johtotehtävissä toimiva")) {
      section = "pdmr";
    }
    const mName = line.match(RE.name);
    const mPos = line.match(RE.position);
    if (section === "subject") {
      if (!info.name && mName) info.name = mName[1].replace(/\s+/g, " ").trim();
      if (!info.position && mPos) info.position = mPos[1].trim();
    }
    if (section === "pdmr") {
      if (!info.related_pdmr && mName) {
        const val = mName[1].replace(/\s+/g, " ").trim();
        if (val !== info.name) info.related_pdmr = val;
      }
      if (!info.related_pdmr_position && mPos) {
        const val = mPos[1].trim();
        if (val !== info.position) info.related_pdmr_position = val;
      }
    }
    if (!info.issuer) {
      const m = line.match(RE.issuer);
      if (m) info.issuer = m[1].trim();
    }
  }
  if (!info.name) {
    for (const line of lines) {
      const m = line.match(RE.name);
      if (m) {
        info.name = m[1].replace(/\s+/g, " ").trim();
        break;
      }
    }
  }
  if (info.related_pdmr) {
    const pos = (info.position || "").toLowerCase();
    if (["closely associated", "legal", "lähipiiri", "oikeushenkilö"].some((k) => pos.includes(k))) {
      if (info.related_pdmr_position) info.position = info.related_pdmr_position;
      info.name = `${info.name} (via ${info.related_pdmr})`;
    }
  }
  return info;
}

type SubTrade = { seq: number; volume: number; price: number };

function extractTransaction(lines: string[]): {
  txn_date?: string | null;
  venue?: string;
  instrument?: string;
  isin?: string;
  nature?: string;
  agg_volume: number;
  agg_price: number;
  reference?: string;
  details: SubTrade[];
} {
  const txn: {
    txn_date?: string | null;
    venue?: string;
    instrument?: string;
    isin?: string;
    nature?: string;
    agg_volume?: number;
    agg_price?: number;
    reference?: string;
  } = {};
  const details: SubTrade[] = [];
  let inAggregated = false;

  for (const line of lines) {
    if (!txn.txn_date) {
      const m = line.match(RE.txnDate);
      if (m) txn.txn_date = normalizeTxnDate(m[1]) || m[1];
    }
    if (!txn.venue) {
      const m = line.match(RE.venue);
      if (m) txn.venue = m[1].trim();
      else if (
        line.toLowerCase().includes("outside a trading venue") ||
        line.toLowerCase().includes("kauppapaikka ei sovellu")
      ) {
        txn.venue = "Outside a trading venue";
      }
    }
    if (!txn.instrument) {
      const m = line.match(RE.instrument);
      if (m) txn.instrument = m[1].trim();
    }
    if (!txn.isin) {
      const m = line.match(RE.isin);
      if (m) txn.isin = m[1].trim();
    }
    if (!txn.nature) {
      const m = line.match(RE.nature);
      if (m) txn.nature = m[1].trim();
    }
    if (/aggregated\s+transaction|yhdistetyt tiedot/i.test(line)) inAggregated = true;

    const detail = line.match(RE.detail);
    if (detail) {
      details.push({
        seq: Number(detail[1]),
        volume: cleanNum(detail[2]),
        price: cleanNum(detail[3]),
      });
    } else if (!inAggregated) {
      const bare = line.match(RE.detailBare);
      if (bare) {
        details.push({
          seq: details.length + 1,
          volume: cleanNum(bare[1]),
          price: cleanNum(bare[2]),
        });
      }
    }

    const av = line.match(RE.aggVolume);
    if (av) txn.agg_volume = cleanNum(av[1]);
    const ap = line.match(RE.aggPrice);
    if (ap) txn.agg_price = cleanNum(ap[1]);
    if (txn.agg_price == null) {
      const stand = line.match(RE.aggPriceStandalone);
      if (stand) txn.agg_price = cleanNum(stand[1]);
    }
    if (inAggregated && txn.agg_volume == null) {
      const volOnly = line.match(/^(?:Volume|Volyymi)\s*:\s*([\d\s,.]+)$/i);
      if (volOnly) txn.agg_volume = cleanNum(volOnly[1]);
    }
    if (!txn.reference) {
      const ref = line.match(RE.reference);
      if (ref) txn.reference = ref[1].trim();
    }
  }

  let aggVolume = txn.agg_volume ?? 0;
  let aggPrice = txn.agg_price ?? 0;
  if (!txn.agg_volume && details.length) {
    aggVolume = details.reduce((s, d) => s + d.volume, 0);
    const totalVal = details.reduce((s, d) => s + d.volume * d.price, 0);
    aggPrice = aggVolume ? totalVal / aggVolume : 0;
  }

  return {
    ...txn,
    agg_volume: aggVolume,
    agg_price: aggPrice,
    details,
  };
}

export function classify(nature: string): TxnType {
  const n = (nature || "").toUpperCase();
  if (["ACQUISITION", "HANKINTA", "PURCHASE", "SUBSCRIPTION", "MERKINTÄ"].some((k) => n.includes(k))) {
    return "BUY";
  }
  if (["DISPOSAL", "LUOVUTUS", "SALE"].some((k) => n.includes(k))) return "SELL";
  if (/\bOSTO\b/.test(n) || n.trim() === "OSTO") return "BUY";
  if (/\bMYYNTI\b/.test(n) || n.trim() === "MYYNTI") return "SELL";
  return "OTHER";
}

export type ParsedTxn = {
  name: string;
  position?: string;
  related_pdmr?: string;
  issuer?: string;
  txn_date: string | null;
  venue?: string;
  instrument?: string;
  isin?: string;
  nature?: string;
  agg_volume: number;
  agg_price: number;
  total_value: number;
  txn_type: TxnType;
};

export function parseAnnouncement(html: string): ParsedTxn[] {
  const lines = joinWrappedFields(extractTextLines(html));
  if (!lines.length) return [];
  const blocks = splitTransactionBlocks(lines);
  const person = extractPersonInfo(lines);
  const out: ParsedTxn[] = [];

  const push = (block: string[]) => {
    const txn = extractTransaction(block);
    if (!txn.nature && !txn.txn_date) return;
    const vol = txn.agg_volume || 0;
    const price = txn.agg_price || 0;
    out.push({
      name: person.name || "Unknown",
      position: person.position,
      related_pdmr: person.related_pdmr,
      issuer: person.issuer,
      txn_date: txn.txn_date ?? null,
      venue: txn.venue,
      instrument: txn.instrument,
      isin: txn.isin,
      nature: txn.nature,
      agg_volume: vol,
      agg_price: price,
      total_value: vol * price,
      txn_type: classify(txn.nature || ""),
    });
  };

  for (const block of blocks) push(block);
  if (!out.length) push(lines);
  return out;
}

function issuerScore(name: string): number {
  let n = 0;
  if (/\boyj\b/i.test(name)) n += 3;
  else if (/(corporation|plc|abp|\boy\b)/i.test(name)) n += 2;
  n += Math.min(name.length, 40) / 40;
  return n;
}

function issuerCore(name: string): string {
  return decodeEntities(name)
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(
      /\b(oyj|plc|abp|oy|ab|asa|corporation|corp|pankki|bank|public|limited|ltd|inc)\b/gi,
      " ",
    )
    .replace(/\b(the|and|of|group|finland|suomi)\b/gi, " ")
    .replace(/[^a-z0-9åäöéü]+/gi, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function pickIssuer(listing: string | undefined, parsed: string | undefined): string {
  const a = decodeEntities((listing || "").trim());
  const b = decodeEntities((parsed || "").trim());
  if (!a || a === "Unknown") return b || a || "Unknown";
  if (!b) return a;
  if (b.toLowerCase() === a.toLowerCase()) return b.length >= a.length ? b : a;
  if (b.toLowerCase().includes(a.toLowerCase()) && b.length > a.length) return b;
  if (a.toLowerCase().includes(b.toLowerCase()) && a.length > b.length) return a;
  return issuerScore(b) >= issuerScore(a) ? b : a;
}

export function issuersAlias(a: string, b: string): boolean {
  const x = decodeEntities(a).trim();
  const y = decodeEntities(b).trim();
  if (!x || !y) return false;
  if (x.toLowerCase() === y.toLowerCase()) return true;
  const shorter = x.length <= y.length ? x.toLowerCase() : y.toLowerCase();
  const longer = x.length <= y.length ? y.toLowerCase() : x.toLowerCase();
  if (longer.startsWith(shorter) && (!longer[shorter.length] || /[\s,./-]/.test(longer[shorter.length] ?? ""))) {
    return true;
  }
  const ca = issuerCore(x);
  const cb = issuerCore(y);
  return Boolean(ca && cb && ca === cb);
}

export function unifyIssuers<T extends { issuer: string }>(rows: T[]): T[] {
  const names = [...new Set(rows.map((r) => r.issuer).filter(Boolean))];
  const parent = new Map(names.map((n) => [n, n]));
  const find = (n: string): string => {
    const p = parent.get(n) || n;
    if (p !== n) {
      const root = find(p);
      parent.set(n, root);
      return root;
    }
    return n;
  };
  for (let i = 0; i < names.length; i++) {
    for (let j = i + 1; j < names.length; j++) {
      if (!issuersAlias(names[i], names[j])) continue;
      const ra = find(names[i]);
      const rb = find(names[j]);
      if (ra === rb) continue;
      const keep = issuerScore(ra) >= issuerScore(rb) ? ra : rb;
      parent.set(keep === ra ? rb : ra, keep);
    }
  }
  return rows.map((row) => {
    const decoded = decodeEntities(row.issuer);
    const next = decodeEntities(find(row.issuer));
    const issuer = next || decoded;
    return issuer === row.issuer ? row : { ...row, issuer };
  });
}

export function attachListingMeta(
  txn: ParsedTxn,
  item: {
    company?: string;
    messageUrl?: string;
    releaseTime?: string;
    disclosureId?: string | number;
    headline?: string;
    market?: string;
    language?: string;
    _query_lang?: string;
  },
): Transaction {
  const company = decodeEntities(item.company || "Unknown");
  return {
    name: txn.name,
    position: txn.position,
    related_pdmr: txn.related_pdmr,
    issuer: pickIssuer(company, txn.issuer),
    txn_date: txn.txn_date,
    venue: txn.venue,
    instrument: txn.instrument,
    isin: txn.isin,
    nature: txn.nature,
    agg_volume: txn.agg_volume,
    agg_price: txn.agg_price,
    total_value: txn.total_value,
    txn_type: txn.txn_type,
    source_url: item.messageUrl || "",
    release_time: item.releaseTime || "",
    disclosure_id: String(item.disclosureId ?? ""),
    headline: item.headline,
    market: item.market || "",
    language: item.language || item._query_lang || "",
  };
}
