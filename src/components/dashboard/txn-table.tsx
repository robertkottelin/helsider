import { useMemo, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, ExternalLink } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { Transaction } from "@/lib/pdmr/types";
import { formatDay, formatEur, formatPrice, formatShares, formatStamp, typeVariant } from "./format";

const PAGE_SIZE = 40;

type Column = {
  id: string;
  label: string;
  align?: "left" | "right";
  hideOnMobile?: boolean;
  render: (row: Transaction) => ReactNode;
};

const columns: Column[] = [
  {
    id: "disclosed",
    label: "Disclosed",
    hideOnMobile: true,
    render: (row) => (
      <span className="font-mono text-xs tabular-nums text-muted-foreground">
        {formatStamp(row.release_time)}
      </span>
    ),
  },
  {
    id: "traded",
    label: "Traded",
    render: (row) => (
      <span className="font-mono text-xs tabular-nums">{formatDay(row.txn_date)}</span>
    ),
  },
  { id: "company", label: "Company", render: (row) => row.issuer },
  {
    id: "person",
    label: "Person",
    hideOnMobile: true,
    render: (row) => (
      <span>
        {row.name}
        {row.position ? (
          <span className="mt-0.5 block text-xs text-muted-foreground">{row.position}</span>
        ) : null}
      </span>
    ),
  },
  {
    id: "type",
    label: "Type",
    render: (row) => <Badge variant={typeVariant(row.txn_type)}>{row.txn_type}</Badge>,
  },
  {
    id: "nature",
    label: "Nature",
    hideOnMobile: true,
    render: (row) => (
      <span className="block max-w-48 text-xs leading-snug text-muted-foreground">
        {row.nature || "—"}
      </span>
    ),
  },
  {
    id: "shares",
    label: "Shares",
    align: "right",
    hideOnMobile: true,
    render: (row) => <span className="tabular-nums">{formatShares(row.agg_volume)}</span>,
  },
  {
    id: "price",
    label: "Avg price",
    align: "right",
    hideOnMobile: true,
    render: (row) => <span className="tabular-nums">{formatPrice(row.agg_price)}</span>,
  },
  {
    id: "value",
    label: "Value",
    align: "right",
    render: (row) => <span className="tabular-nums font-medium">{formatEur(row.total_value)}</span>,
  },
  {
    id: "link",
    label: "",
    render: (row) =>
      row.source_url ? (
        <a
          href={row.source_url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
        >
          Filing
          <ExternalLink className="size-3" />
        </a>
      ) : null,
  },
];

export function TxnTable({
  rows,
  caption,
}: {
  rows: Transaction[];
  caption?: string;
}) {
  const [page, setPage] = useState(0);
  const pageCount = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount - 1);
  const slice = useMemo(
    () => rows.slice(safePage * PAGE_SIZE, safePage * PAGE_SIZE + PAGE_SIZE),
    [rows, safePage],
  );

  if (!rows.length) {
    return <p className="text-sm text-muted-foreground">No rows.</p>;
  }

  return (
    <div className="overflow-hidden rounded-xl border border-border">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[860px] border-collapse text-sm">
          <thead className="bg-secondary/70">
            <tr>
              {columns.map((col) => (
                <th
                  key={col.id}
                  className={`px-3 py-2.5 text-left text-xs font-medium tracking-wide text-muted-foreground ${
                    col.align === "right" ? "text-right" : ""
                  } ${col.hideOnMobile ? "hidden md:table-cell" : ""}`}
                >
                  {col.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {slice.map((row, i) => (
              <tr key={`${row.disclosure_id}-${i}`} className="border-t border-border/80">
                {columns.map((col) => (
                  <td
                    key={col.id}
                    className={`px-3 py-2.5 align-top ${col.align === "right" ? "text-right" : ""} ${
                      col.hideOnMobile ? "hidden md:table-cell" : ""
                    }`}
                  >
                    {col.render(row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex items-center justify-between gap-3 border-t border-border px-3 py-2">
        <p className="text-xs text-muted-foreground">
          {caption ?? `${rows.length} transactions`}
          {rows.length > PAGE_SIZE
            ? ` · ${safePage * PAGE_SIZE + 1}–${Math.min(rows.length, (safePage + 1) * PAGE_SIZE)}`
            : ""}
        </p>
        {pageCount > 1 ? (
          <div className="flex items-center gap-1">
            <Button
              variant="ghost"
              size="icon"
              className="size-8"
              disabled={safePage === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              aria-label="Previous page"
            >
              <ChevronLeft className="size-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="size-8"
              disabled={safePage >= pageCount - 1}
              onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
              aria-label="Next page"
            >
              <ChevronRight className="size-4" />
            </Button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

export function SimpleTable({
  columns: cols,
  rows,
}: {
  columns: Array<{ key: string; label: string; align?: "left" | "right" }>;
  rows: Array<Record<string, ReactNode>>;
}) {
  if (!rows.length) return <p className="text-sm text-muted-foreground">No rows.</p>;
  return (
    <div className="overflow-hidden rounded-xl border border-border">
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead className="bg-secondary/70">
            <tr>
              {cols.map((col) => (
                <th
                  key={col.key}
                  className={`px-3 py-2.5 text-left text-xs font-medium tracking-wide text-muted-foreground ${
                    col.align === "right" ? "text-right" : ""
                  }`}
                >
                  {col.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i} className="border-t border-border/80">
                {cols.map((col) => (
                  <td
                    key={col.key}
                    className={`px-3 py-2.5 ${col.align === "right" ? "text-right tabular-nums" : ""}`}
                  >
                    {row[col.key]}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
