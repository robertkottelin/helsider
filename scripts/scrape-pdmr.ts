import { readFileSync, writeFileSync, renameSync } from "node:fs";
import { refreshFromNasdaq } from "../src/lib/pdmr/nasdaq.server.ts";
import { mergeTransactions } from "../src/lib/pdmr/analytics.ts";
import { unifyIssuers } from "../src/lib/pdmr/parse.ts";
import type { SeedPayload, Transaction } from "../src/lib/pdmr/types.ts";

const DAYS = Number(process.argv[2] || 365);
const SEED_PATH = new URL("../src/data/transactions.json", import.meta.url);

const seed = JSON.parse(readFileSync(SEED_PATH, "utf8")) as SeedPayload;
const knownIds = [...new Set(seed.transactions.map((t) => String(t.disclosure_id)).filter(Boolean))];
console.log(`seed ${seed.transactions.length} txns, ${knownIds.length} ids, fetching ${DAYS}d`);

const result = await refreshFromNasdaq(DAYS, knownIds, { maxDetails: 8000, delayMs: 90 });
console.log(
  `listings=${result.listings} reused=${result.reused} fetched=${result.fetched} parsed=${result.parsed} unparsed=${result.unparsed} errors=${result.errors} truncated=${result.truncated}`,
);

const merged = unifyIssuers(
  mergeTransactions(seed.transactions as Transaction[], result.transactions),
);
const payload: SeedPayload = {
  version: 3,
  fetched_at: result.fetchedAt,
  days_fetched: DAYS,
  count: merged.length,
  transactions: merged,
};
const tmp = new URL("../src/data/transactions.json.tmp", import.meta.url);
writeFileSync(tmp, JSON.stringify(payload), "utf8");
renameSync(tmp, SEED_PATH);

const issuers = [...new Set(merged.map((t) => t.issuer))].sort((a, b) => a.localeCompare(b));
const orion = merged.filter((t) => /orion/i.test(t.issuer));
const listingCos = [...new Set(result.transactions.map((t) => t.issuer))];
console.log(
  `wrote ${merged.length} txns, orion=${orion.length} orionIssuer=${[...new Set(orion.map((t) => t.issuer))].join("|")} issuers=${issuers.length}`,
);
console.log(`orion dates ${[...new Set(orion.map((t) => t.txn_date))].sort().join(",")}`);
console.log(`sample issuers: ${issuers.slice(0, 20).join("; ")}`);
console.log(`fresh issuers this run: ${listingCos.length}`);
