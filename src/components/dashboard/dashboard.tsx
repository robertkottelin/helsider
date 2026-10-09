import { useEffect, useMemo, useState } from "react";
import { Filter, RefreshCw } from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from "recharts";
import { toast, Toaster } from "sonner";
import seedJson from "@/data/transactions.json";
import {
  applyFilters,
  groupSum,
  inLastDays,
  isoWeekKey,
  mergeTransactions,
  parseTxnDate,
  sumByType,
  uniqueSorted,
} from "@/lib/pdmr/analytics";
import { refreshTransactions } from "@/lib/pdmr/refresh";
import { unifyIssuers } from "@/lib/pdmr/parse";
import type { FilterState, SeedPayload, Transaction } from "@/lib/pdmr/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { FiltersPanel } from "./filters-panel";
import { formatDay, formatEur, formatStamp, typeVariant } from "./format";
import { SimpleTable, TxnTable } from "./txn-table";

const EXTRA_KEY = "helsider:extra-v1";
const META_KEY = "helsider:meta-v1";
const seed = seedJson as SeedPayload;
const seedRows = unifyIssuers(seed.transactions);

const chartTooltip = {
  background: "var(--color-popover)",
  border: "1px solid var(--color-border)",
  borderRadius: 8,
  color: "var(--color-foreground)",
  fontSize: 12,
};

function loadStored<T>(key: string, fallback: T): T {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
}

function Metric({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <Card className="rounded-2xl">
      <CardContent className="p-4">
        <p className="text-xs tracking-wide text-muted-foreground uppercase">{label}</p>
        <p className="mt-2 font-serif text-2xl font-medium tracking-tight tabular-nums">{value}</p>
        {hint ? <p className="mt-1 text-xs text-muted-foreground">{hint}</p> : null}
      </CardContent>
    </Card>
  );
}

function netHint(net: number): string | undefined {
  if (net > 0) return "Net buying";
  if (net < 0) return "Net selling";
  return undefined;
}

export function Dashboard() {
  const [rows, setRows] = useState<Transaction[]>(seedRows);
  const [fetchedAt, setFetchedAt] = useState(seed.fetched_at);
  const [daysFetched, setDaysFetched] = useState(seed.days_fetched);
  const [fetchDays, setFetchDays] = useState(Math.max(seed.days_fetched || 0, 365));
  const [refreshing, setRefreshing] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [periodDays, setPeriodDays] = useState<7 | 30>(7);
  const [alertThreshold, setAlertThreshold] = useState(100000);
  const [company, setCompany] = useState<string>("");
  const [search, setSearch] = useState("");

  useEffect(() => {
    const extras = loadStored<Transaction[]>(EXTRA_KEY, []);
    if (extras.length) setRows(unifyIssuers(mergeTransactions(seedRows, extras)));
    const meta = loadStored<{ fetched_at?: string; days_fetched?: number }>(META_KEY, {});
    if (meta.fetched_at) setFetchedAt(meta.fetched_at);
    if (meta.days_fetched && meta.days_fetched >= (seed.days_fetched || 0)) {
      setDaysFetched(meta.days_fetched);
      setFetchDays(Math.max(meta.days_fetched, 365));
    }
  }, []);

  const markets = useMemo(() => uniqueSorted(rows.map((r) => r.market)), [rows]);
  const companies = useMemo(() => uniqueSorted(rows.map((r) => r.issuer)), [rows]);

  const [filters, setFilters] = useState<FilterState>({
    markets,
    companies: [],
    txnType: "All",
    hideOther: false,
    minValue: 0,
  });

  const filtered = useMemo(() => applyFilters(rows, filters), [rows, filters]);
  const searched = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return filtered;
    return filtered.filter(
      (r) =>
        r.issuer.toLowerCase().includes(q) ||
        r.name.toLowerCase().includes(q) ||
        (r.position || "").toLowerCase().includes(q) ||
        (r.nature || "").toLowerCase().includes(q) ||
        (r.headline || "").toLowerCase().includes(q),
    );
  }, [filtered, search]);

  const buyTotal = sumByType(filtered, "BUY");
  const sellTotal = sumByType(filtered, "SELL");
  const net = buyTotal - sellTotal;

  const periodRows = useMemo(
    () => filtered.filter((r) => inLastDays(r, periodDays)),
    [filtered, periodDays],
  );

  const tradeRows = useMemo(
    () => filtered.filter((r) => r.txn_type === "BUY" || r.txn_type === "SELL"),
    [filtered],
  );

  async function handleRefresh() {
    setRefreshing(true);
    try {
      const knownIds = [...new Set(rows.map((r) => r.disclosure_id).filter(Boolean))];
      const result = await refreshTransactions({
        data: { days: fetchDays, knownIds },
      });
      const merged = unifyIssuers(mergeTransactions(rows, result.transactions));
      setRows(merged);
      setFetchedAt(result.fetchedAt);
      setDaysFetched(result.days);
      const prev = loadStored<Transaction[]>(EXTRA_KEY, []);
      const extras = unifyIssuers(mergeTransactions(prev, result.transactions));
      window.localStorage.setItem(EXTRA_KEY, JSON.stringify(extras));
      window.localStorage.setItem(
        META_KEY,
        JSON.stringify({ fetched_at: result.fetchedAt, days_fetched: result.days }),
      );
      const msg = result.truncated
        ? `Fetched ${result.fetched} new filings (${result.parsed} trades). Refresh again for the rest.`
        : `Updated: ${result.parsed} new trades from ${result.fetched} filings.`;
      toast.success(msg);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  const metaLine = `${formatStamp(fetchedAt)} UTC · ${rows.length} trades · ${daysFetched} days · ${companies.length} issuers`;

  const filterProps = {
    markets,
    companies,
    filters,
    onChange: setFilters,
    fetchDays,
    onFetchDays: setFetchDays,
    onRefresh: handleRefresh,
    refreshing,
    metaLine,
  };

  return (
    <div className="min-h-svh bg-background">
        <header className="border-b border-border">
          <div className="mx-auto flex max-w-7xl flex-col gap-4 px-4 py-6 sm:px-6 lg:px-8">
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-xs tracking-[0.18em] text-muted-foreground uppercase">
                  Nasdaq Helsinki
                </p>
                <h1 className="mt-1 font-serif text-3xl font-medium tracking-tight md:text-4xl">
                  Insider Trading
                </h1>
                <p className="mt-2 max-w-2xl text-sm leading-relaxed text-muted-foreground">
                  Managers' Transactions from the Main Market and First North Finland, including
                  Finnish-only PDMR filings.
                </p>
              </div>
              <Button
                variant="outline"
                className="lg:hidden"
                onClick={() => setFiltersOpen(true)}
              >
                <Filter className="size-4" />
                Filters
              </Button>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{metaLine}</span>
              {refreshing ? (
                <span className="inline-flex items-center gap-1">
                  <RefreshCw className="size-3 animate-spin" />
                  Updating
                </span>
              ) : null}
            </div>
          </div>
        </header>

        <div className="mx-auto grid max-w-7xl gap-6 px-4 py-6 sm:px-6 lg:grid-cols-[280px_minmax(0,1fr)] lg:px-8">
          <aside className="hidden lg:block">
            <div className="sticky top-4 rounded-2xl border border-border bg-card p-5">
              <FiltersPanel {...filterProps} />
            </div>
          </aside>

          <main className="min-w-0">
            {filtered.length === 0 ? (
              <Card className="rounded-2xl">
                <CardContent className="p-8 text-sm text-muted-foreground">
                  No transactions match the current filters.
                </CardContent>
              </Card>
            ) : (
              <Tabs defaultValue="recent">
                <TabsList>
                  <TabsTrigger value="recent">Recent</TabsTrigger>
                  <TabsTrigger value="period">Snapshot</TabsTrigger>
                  <TabsTrigger value="trends">Trends</TabsTrigger>
                  <TabsTrigger value="insights">Insights</TabsTrigger>
                  <TabsTrigger value="company">Company</TabsTrigger>
                </TabsList>

                <TabsContent value="recent" className="flex flex-col gap-4">
                  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                    <Metric label="Transactions" value={String(filtered.length)} />
                    <Metric label="Buy volume" value={formatEur(buyTotal)} />
                    <Metric label="Sell volume" value={formatEur(sellTotal)} />
                    <Metric label="Net flow" value={formatEur(net, true)} hint={netHint(net)} />
                  </div>
                  <Input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search company or person"
                    className="max-w-md"
                  />
                  <TxnTable
                    rows={[...searched].sort((a, b) =>
                      (b.release_time || "").localeCompare(a.release_time || ""),
                    )}
                    caption={`${searched.length} matching trades, newest disclosure first`}
                  />
                </TabsContent>

                <TabsContent value="period">
                  <PeriodTab rows={periodRows} days={periodDays} onDays={setPeriodDays} />
                </TabsContent>

                <TabsContent value="trends">
                  <TrendsTab rows={tradeRows} />
                </TabsContent>

                <TabsContent value="insights">
                  <InsightsTab
                    rows={tradeRows}
                    threshold={alertThreshold}
                    onThreshold={setAlertThreshold}
                  />
                </TabsContent>

                <TabsContent value="company">
                  <CompanyTab
                    rows={filtered}
                    companies={uniqueSorted(filtered.map((r) => r.issuer))}
                    selected={company}
                    onSelect={setCompany}
                  />
                </TabsContent>
              </Tabs>
            )}
          </main>
        </div>

      <Sheet open={filtersOpen} onOpenChange={setFiltersOpen}>
        <SheetContent side="left" className="overflow-y-auto">
          <SheetHeader>
            <SheetTitle>Filters</SheetTitle>
          </SheetHeader>
          <FiltersPanel {...filterProps} />
        </SheetContent>
      </Sheet>
      <Toaster theme="dark" />
    </div>
  );
}

function PeriodTab({
  rows,
  days,
  onDays,
}: {
  rows: Transaction[];
  days: 7 | 30;
  onDays: (d: 7 | 30) => void;
}) {
  const buys = rows.filter((r) => r.txn_type === "BUY");
  const sells = rows.filter((r) => r.txn_type === "SELL");
  const buyTotal = sumByType(rows, "BUY");
  const sellTotal = sumByType(rows, "SELL");
  const net = buyTotal - sellTotal;
  const topBuys = groupSum(buys, (r) => r.issuer).slice(0, 5);
  const topSells = groupSum(sells, (r) => r.issuer).slice(0, 5);
  const largest = [...rows].sort((a, b) => b.total_value - a.total_value).slice(0, 5);

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-serif text-xl font-medium">Last {days} days</p>
        <div className="ml-auto grid grid-cols-2 rounded-lg border border-border p-1">
          {([7, 30] as const).map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => onDays(d)}
              className={`h-9 min-w-24 rounded-md px-3 text-sm font-medium ${
                days === d ? "bg-secondary text-foreground" : "text-muted-foreground"
              }`}
            >
              {d} days
            </button>
          ))}
        </div>
      </div>
      <p className="text-sm text-muted-foreground">
        Window uses disclosure time — when the market was told — not the trade date.
      </p>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Metric label="Transactions" value={String(rows.length)} />
        <Metric label="Buy volume" value={formatEur(buyTotal)} />
        <Metric label="Sell volume" value={formatEur(sellTotal)} />
        <Metric label="Net flow" value={formatEur(net, true)} hint={netHint(net)} />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <div>
          <h3 className="mb-2 text-sm font-medium">Top companies by buy volume</h3>
          <SimpleTable
            columns={[
              { key: "name", label: "Company" },
              { key: "value", label: "Buy (EUR)", align: "right" },
            ]}
            rows={topBuys.map((r) => ({ name: r.name, value: formatEur(r.value) }))}
          />
        </div>
        <div>
          <h3 className="mb-2 text-sm font-medium">Top companies by sell volume</h3>
          <SimpleTable
            columns={[
              { key: "name", label: "Company" },
              { key: "value", label: "Sell (EUR)", align: "right" },
            ]}
            rows={topSells.map((r) => ({ name: r.name, value: formatEur(r.value) }))}
          />
        </div>
      </div>
      <div>
        <h3 className="mb-2 text-sm font-medium">Largest single transactions</h3>
        <TxnTable rows={largest} />
      </div>
    </div>
  );
}

function dailySeries(rows: Transaction[]) {
  const map = new Map<string, { date: string; BUY: number; SELL: number }>();
  for (const row of rows) {
    const day = row.txn_date || formatDay(row.release_time);
    if (!day || day === "—") continue;
    const rec = map.get(day) || { date: day, BUY: 0, SELL: 0 };
    if (row.txn_type === "BUY") rec.BUY += row.total_value;
    if (row.txn_type === "SELL") rec.SELL += row.total_value;
    map.set(day, rec);
  }
  return [...map.values()].sort((a, b) => a.date.localeCompare(b.date));
}

function TrendsTab({ rows }: { rows: Transaction[] }) {
  if (!rows.length) {
    return <p className="text-sm text-muted-foreground">No buy/sell transactions to chart.</p>;
  }
  const daily = dailySeries(rows);
  const flow = daily.map((d) => ({ date: d.date.slice(5), buy: d.BUY, sell: -d.SELL }));
  let acc = 0;
  const cumulative = daily.map((d) => {
    acc += d.BUY - d.SELL;
    return { date: d.date.slice(5), cumulative: acc };
  });
  const byCompany = groupSum(rows, (r) => r.issuer).slice(0, 12);
  const companyBars = byCompany.map((c) => {
    const subset = rows.filter((r) => r.issuer === c.name);
    return {
      name: c.name.length > 22 ? `${c.name.slice(0, 20)}…` : c.name,
      buy: sumByType(subset, "BUY"),
      sell: -sumByType(subset, "SELL"),
    };
  });
  const top10 = [...rows].sort((a, b) => b.total_value - a.total_value).slice(0, 10);

  return (
    <div className="flex flex-col gap-8">
      <section>
        <h3 className="mb-3 font-serif text-lg font-medium">Net insider flow</h3>
        <div className="h-72 rounded-2xl border border-border bg-card p-3">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={flow}>
              <CartesianGrid stroke="var(--color-border)" vertical={false} />
              <XAxis dataKey="date" tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }} />
              <YAxis tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }} />
              <RechartsTooltip contentStyle={chartTooltip} />
              <Bar dataKey="buy" name="Buy" fill="var(--color-buy)" radius={[4, 4, 0, 0]} />
              <Bar dataKey="sell" name="Sell" fill="var(--color-sell)" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section>
        <h3 className="mb-3 font-serif text-lg font-medium">Cumulative net flow</h3>
        <div className="h-64 rounded-2xl border border-border bg-card p-3">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={cumulative}>
              <CartesianGrid stroke="var(--color-border)" vertical={false} />
              <XAxis dataKey="date" tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }} />
              <YAxis tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }} />
              <RechartsTooltip contentStyle={chartTooltip} />
              <Area
                type="monotone"
                dataKey="cumulative"
                name="Net"
                stroke="var(--color-ring)"
                fill="var(--color-secondary)"
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section>
        <h3 className="mb-3 font-serif text-lg font-medium">Value by company</h3>
        <div className="h-96 rounded-2xl border border-border bg-card p-3">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={companyBars} layout="vertical" margin={{ left: 16, right: 8 }}>
              <CartesianGrid stroke="var(--color-border)" horizontal={false} />
              <XAxis type="number" tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }} />
              <YAxis
                type="category"
                dataKey="name"
                width={120}
                tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }}
              />
              <RechartsTooltip contentStyle={chartTooltip} />
              <Bar dataKey="buy" name="Buy" fill="var(--color-buy)" />
              <Bar dataKey="sell" name="Sell" fill="var(--color-sell)" />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section>
        <h3 className="mb-3 font-serif text-lg font-medium">Largest trades</h3>
        <div className="h-72 rounded-2xl border border-border bg-card p-3">
          <ResponsiveContainer width="100%" height="100%">
            <ScatterChart>
              <CartesianGrid stroke="var(--color-border)" />
              <XAxis
                dataKey="x"
                type="number"
                domain={["auto", "auto"]}
                tickFormatter={(v) => new Date(v).toISOString().slice(5, 10)}
                tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }}
              />
              <YAxis
                dataKey="y"
                tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }}
              />
              <RechartsTooltip
                contentStyle={chartTooltip}
                formatter={(value) => formatEur(Number(value ?? 0))}
                labelFormatter={() => ""}
              />
              <Scatter
                name="Trades"
                data={top10.map((r) => ({
                  x: parseTxnDate(r.txn_date)?.getTime() || 0,
                  y: r.total_value,
                  type: r.txn_type,
                }))}
              >
                {top10.map((r, i) => (
                  <Cell
                    key={i}
                    fill={r.txn_type === "BUY" ? "var(--color-buy)" : "var(--color-sell)"}
                  />
                ))}
              </Scatter>
            </ScatterChart>
          </ResponsiveContainer>
        </div>
      </section>
    </div>
  );
}

function InsightsTab({
  rows,
  threshold,
  onThreshold,
}: {
  rows: Transaction[];
  threshold: number;
  onThreshold: (n: number) => void;
}) {
  if (!rows.length) {
    return <p className="text-sm text-muted-foreground">No buy/sell transactions for analysis.</p>;
  }
  const large = [...rows]
    .filter((r) => r.total_value >= threshold)
    .sort((a, b) => b.total_value - a.total_value);
  const clusters = buildClusters(rows);
  const byCount = new Map<string, number>();
  for (const r of rows) byCount.set(r.issuer, (byCount.get(r.issuer) || 0) + 1);
  const activeCount = [...byCount.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10)
    .map(([name, n]) => ({ name, n }));
  const activeVal = groupSum(rows, (r) => r.issuer).slice(0, 10);

  const ratioMap = new Map<string, { buy: number; sell: number }>();
  for (const r of rows) {
    const rec = ratioMap.get(r.issuer) || { buy: 0, sell: 0 };
    if (r.txn_type === "BUY") rec.buy += r.total_value;
    if (r.txn_type === "SELL") rec.sell += r.total_value;
    ratioMap.set(r.issuer, rec);
  }
  const ratios = [...ratioMap.entries()]
    .map(([name, v]) => {
      const net = v.buy - v.sell;
      const signal = net > 50000 ? "Strong Buy" : net < -50000 ? "Strong Sell" : "Neutral";
      return { name, buy: v.buy, sell: v.sell, net, signal };
    })
    .sort((a, b) => b.net - a.net);

  return (
    <div className="flex flex-col gap-8">
      <section>
        <h3 className="mb-2 font-serif text-lg font-medium">Large trade alerts</h3>
        <div className="mb-3 max-w-xs">
          <Label htmlFor="alert-threshold">Alert threshold (EUR)</Label>
          <Input
            id="alert-threshold"
            type="number"
            min={10000}
            step={10000}
            value={threshold}
            onChange={(e) => onThreshold(Math.max(0, Number(e.target.value) || 0))}
            className="mt-1"
          />
        </div>
        {large.length ? (
          <TxnTable rows={large.slice(0, 20)} caption={`${large.length} trades above ${formatEur(threshold)}`} />
        ) : (
          <p className="text-sm text-muted-foreground">No transactions above {formatEur(threshold)}.</p>
        )}
      </section>

      <section>
        <h3 className="mb-1 font-serif text-lg font-medium">Insider clusters</h3>
        <p className="mb-3 text-sm text-muted-foreground">
          Companies with three or more insider trades in the same week.
        </p>
        {clusters.length ? (
          <div className="flex flex-col gap-2">
            {clusters.slice(0, 10).map((c) => (
              <div key={`${c.issuer}-${c.week}-${c.type}`} className="rounded-xl border border-border bg-card px-4 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={typeVariant(c.type)}>{c.type}</Badge>
                  <span className="font-medium">{c.issuer}</span>
                  <span className="text-xs text-muted-foreground">Week {c.week}</span>
                </div>
                <p className="mt-1 text-sm text-muted-foreground">
                  {c.count} trades totaling {formatEur(c.total)} · {c.persons}
                </p>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">No clusters detected.</p>
        )}
      </section>

      <div className="grid gap-4 md:grid-cols-2">
        <div>
          <h3 className="mb-2 text-sm font-medium">Most active by count</h3>
          <SimpleTable
            columns={[
              { key: "name", label: "Company" },
              { key: "n", label: "Trades", align: "right" },
            ]}
            rows={activeCount.map((r) => ({ name: r.name, n: r.n }))}
          />
        </div>
        <div>
          <h3 className="mb-2 text-sm font-medium">Most active by value</h3>
          <SimpleTable
            columns={[
              { key: "name", label: "Company" },
              { key: "value", label: "Total (EUR)", align: "right" },
            ]}
            rows={activeVal.map((r) => ({ name: r.name, value: formatEur(r.value) }))}
          />
        </div>
      </div>

      <section>
        <h3 className="mb-2 font-serif text-lg font-medium">Buy / sell imbalance</h3>
        <SimpleTable
          columns={[
            { key: "name", label: "Company" },
            { key: "buy", label: "Buy", align: "right" },
            { key: "sell", label: "Sell", align: "right" },
            { key: "net", label: "Net", align: "right" },
            { key: "signal", label: "Signal" },
          ]}
          rows={ratios.map((r) => ({
            name: r.name,
            buy: formatEur(r.buy),
            sell: formatEur(r.sell),
            net: formatEur(r.net, true),
            signal: (
              <Badge
                variant={
                  r.signal === "Strong Buy" ? "buy" : r.signal === "Strong Sell" ? "sell" : "other"
                }
              >
                {r.signal}
              </Badge>
            ),
          }))}
        />
      </section>
    </div>
  );
}

function buildClusters(rows: Transaction[]) {
  const map = new Map<
    string,
    { issuer: string; week: string; type: "BUY" | "SELL"; count: number; total: number; persons: Set<string> }
  >();
  for (const row of rows) {
    if (row.txn_type !== "BUY" && row.txn_type !== "SELL") continue;
    const d = parseTxnDate(row.txn_date);
    if (!d) continue;
    const week = isoWeekKey(d);
    const key = `${row.issuer}|${week}|${row.txn_type}`;
    const rec = map.get(key) || {
      issuer: row.issuer,
      week,
      type: row.txn_type,
      count: 0,
      total: 0,
      persons: new Set<string>(),
    };
    rec.count += 1;
    rec.total += row.total_value;
    rec.persons.add(row.name);
    map.set(key, rec);
  }
  return [...map.values()]
    .filter((c) => c.count >= 3)
    .sort((a, b) => b.total - a.total)
    .map((c) => ({ ...c, persons: [...c.persons].join(", ") }));
}

function CompanyTab({
  rows,
  companies,
  selected,
  onSelect,
}: {
  rows: Transaction[];
  companies: string[];
  selected: string;
  onSelect: (v: string) => void;
}) {
  const current = selected && companies.includes(selected) ? selected : companies[0] || "";
  const cdf = rows.filter((r) => r.issuer === current);
  const buys = cdf.filter((r) => r.txn_type === "BUY");
  const sells = cdf.filter((r) => r.txn_type === "SELL");
  const others = cdf.filter((r) => r.txn_type === "OTHER");
  const personMap = new Map<
    string,
    { person: string; position: string; type: string; n: number; total: number }
  >();
  for (const r of cdf) {
    const key = `${r.name}|${r.position || ""}|${r.txn_type}`;
    const rec = personMap.get(key) || {
      person: r.name,
      position: r.position || "—",
      type: r.txn_type,
      n: 0,
      total: 0,
    };
    rec.n += 1;
    rec.total += r.total_value;
    personMap.set(key, rec);
  }
  const persons = [...personMap.values()].sort((a, b) => b.total - a.total);
  const scatter = cdf
    .filter((r) => r.txn_type === "BUY" || r.txn_type === "SELL")
    .map((r) => ({
      x: parseTxnDate(r.txn_date)?.getTime() || 0,
      y: r.total_value,
      type: r.txn_type,
      name: r.name,
    }));

  if (!companies.length) {
    return <p className="text-sm text-muted-foreground">No companies in the current filter.</p>;
  }

  return (
    <div className="flex flex-col gap-5">
      <div className="max-w-lg">
        <Label>Company</Label>
        <Select value={current} onValueChange={onSelect}>
          <SelectTrigger className="mt-1">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {companies.map((c) => (
              <SelectItem key={c} value={c}>
                {c}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Metric label="Transactions" value={String(cdf.length)} />
        <Metric label="Buys" value={String(buys.length)} />
        <Metric label="Sells" value={String(sells.length)} />
        <Metric label="Other / awards" value={String(others.length)} />
      </div>
      <section>
        <h3 className="mb-3 font-serif text-lg font-medium">Timeline</h3>
        {scatter.length ? (
          <div className="h-72 rounded-2xl border border-border bg-card p-3">
            <ResponsiveContainer width="100%" height="100%">
              <ScatterChart>
                <CartesianGrid stroke="var(--color-border)" />
                <XAxis
                  dataKey="x"
                  type="number"
                  domain={["auto", "auto"]}
                  tickFormatter={(v) => new Date(v).toISOString().slice(0, 10)}
                  tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }}
                />
                <YAxis dataKey="y" tick={{ fill: "var(--color-muted-foreground)", fontSize: 11 }} />
                <RechartsTooltip
                  contentStyle={chartTooltip}
                  formatter={(value) => formatEur(Number(value ?? 0))}
                />
                <Scatter data={scatter}>
                  {scatter.map((p, i) => (
                    <Cell
                      key={i}
                      fill={p.type === "BUY" ? "var(--color-buy)" : "var(--color-sell)"}
                    />
                  ))}
                </Scatter>
              </ScatterChart>
            </ResponsiveContainer>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">No buy/sell transactions to chart.</p>
        )}
      </section>
      <section>
        <h3 className="mb-2 font-serif text-lg font-medium">Person breakdown</h3>
        <SimpleTable
          columns={[
            { key: "person", label: "Person" },
            { key: "position", label: "Position" },
            { key: "type", label: "Type" },
            { key: "n", label: "Trades", align: "right" },
            { key: "total", label: "Value", align: "right" },
          ]}
          rows={persons.map((p) => ({
            person: p.person,
            position: p.position,
            type: <Badge variant={typeVariant(p.type as "BUY" | "SELL" | "OTHER")}>{p.type}</Badge>,
            n: p.n,
            total: formatEur(p.total),
          }))}
        />
      </section>
      <section>
        <h3 className="mb-2 font-serif text-lg font-medium">All transactions</h3>
        <TxnTable
          rows={[...cdf].sort((a, b) => (b.release_time || "").localeCompare(a.release_time || ""))}
        />
      </section>
    </div>
  );
}
