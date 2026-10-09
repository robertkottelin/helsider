import { useMemo, useState } from "react";
import { ChevronsUpDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Separator } from "@/components/ui/separator";
import type { FilterState } from "@/lib/pdmr/types";

export function FiltersPanel({
  markets,
  companies,
  filters,
  onChange,
  fetchDays,
  onFetchDays,
  onRefresh,
  refreshing,
  metaLine,
}: {
  markets: string[];
  companies: string[];
  filters: FilterState;
  onChange: (next: FilterState) => void;
  fetchDays: number;
  onFetchDays: (days: number) => void;
  onRefresh: () => void;
  refreshing: boolean;
  metaLine: string;
}) {
  const [query, setQuery] = useState("");
  const visibleCompanies = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return companies;
    return companies.filter((c) => c.toLowerCase().includes(q));
  }, [companies, query]);

  const selectedLabel =
    filters.companies.length === 0
      ? "All companies"
      : filters.companies.length === 1
        ? filters.companies[0]
        : `${filters.companies.length} companies`;

  return (
    <div className="flex flex-col gap-5">
      <div>
        <h2 className="font-serif text-base font-medium">Data</h2>
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{metaLine}</p>
        <div className="mt-3 grid grid-cols-[1fr_auto] gap-2">
          <div>
            <Label htmlFor="fetch-days">Days to fetch</Label>
            <Input
              id="fetch-days"
              type="number"
              min={1}
              max={730}
              value={fetchDays}
              onChange={(e) => onFetchDays(Number(e.target.value) || 30)}
              className="mt-1"
            />
          </div>
          <Button className="self-end" onClick={onRefresh} disabled={refreshing}>
            {refreshing ? "Refreshing" : "Refresh"}
          </Button>
        </div>
      </div>

      <Separator />

      <div className="flex flex-col gap-4">
        <h2 className="font-serif text-base font-medium">Filters</h2>

        {markets.length > 1 ? (
          <fieldset className="flex flex-col gap-2">
            <Label>Market</Label>
            {markets.map((market) => {
              const checked = filters.markets.includes(market);
              return (
                <label key={market} className="flex min-h-10 items-center gap-2 text-sm">
                  <Checkbox
                    checked={checked}
                    onCheckedChange={(value) => {
                      const next = value
                        ? [...filters.markets, market]
                        : filters.markets.filter((m) => m !== market);
                      onChange({ ...filters, markets: next.length ? next : markets });
                    }}
                  />
                  <span>{market.replace("Main Market, Helsinki", "Main Market")}</span>
                </label>
              );
            })}
          </fieldset>
        ) : null}

        <div>
          <Label>Companies</Label>
          <Popover>
            <PopoverTrigger asChild>
              <Button variant="outline" className="mt-1 w-full justify-between font-normal">
                <span className="truncate">{selectedLabel}</span>
                <ChevronsUpDown className="size-4 opacity-60" />
              </Button>
            </PopoverTrigger>
            <PopoverContent className="w-80 p-2">
              <Input
                placeholder="Search issuers"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                className="mb-2"
              />
              <div className="mb-2 flex gap-2">
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => onChange({ ...filters, companies: [] })}
                >
                  All
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => onChange({ ...filters, companies: [] })}
                >
                  Clear
                </Button>
              </div>
              <ScrollArea className="h-64">
                <div className="flex flex-col gap-1 pr-2">
                  {visibleCompanies.map((company) => {
                    const checked = filters.companies.includes(company);
                    return (
                      <label key={company} className="flex min-h-9 items-center gap-2 text-sm">
                        <Checkbox
                          checked={checked}
                          onCheckedChange={(value) => {
                            const next = value
                              ? [...filters.companies, company]
                              : filters.companies.filter((c) => c !== company);
                            onChange({ ...filters, companies: next });
                          }}
                        />
                        <span className="leading-snug">{company}</span>
                      </label>
                    );
                  })}
                </div>
              </ScrollArea>
            </PopoverContent>
          </Popover>
        </div>

        <fieldset>
          <Label>Transaction type</Label>
          <div className="mt-2 grid grid-cols-2 gap-1 rounded-lg border border-border p-1 sm:grid-cols-4">
            {(["All", "BUY", "SELL", "OTHER"] as const).map((opt) => (
              <button
                key={opt}
                type="button"
                onClick={() => onChange({ ...filters, txnType: opt })}
                className={`h-9 rounded-md text-sm font-medium ${
                  filters.txnType === opt
                    ? "bg-secondary text-foreground"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                {opt === "All" ? "All" : opt === "BUY" ? "Buy" : opt === "SELL" ? "Sell" : "Other"}
              </button>
            ))}
          </div>
        </fieldset>

        <label className="flex min-h-10 items-start gap-2 text-sm">
          <Checkbox
            checked={filters.hideOther}
            onCheckedChange={(value) => onChange({ ...filters, hideOther: Boolean(value) })}
            className="mt-0.5"
          />
          <span>Hide incentives, awards, and other non-market trades</span>
        </label>

        <div>
          <Label htmlFor="min-value">Minimum value (EUR)</Label>
          <Input
            id="min-value"
            type="number"
            min={0}
            step={1000}
            value={filters.minValue}
            onChange={(e) => onChange({ ...filters, minValue: Math.max(0, Number(e.target.value) || 0) })}
            className="mt-1"
          />
        </div>
      </div>
    </div>
  );
}
