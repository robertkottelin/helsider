export type TxnType = "BUY" | "SELL" | "OTHER";

export type Transaction = {
  name: string;
  position?: string;
  related_pdmr?: string;
  issuer: string;
  txn_date: string | null;
  venue?: string;
  instrument?: string;
  isin?: string;
  nature?: string;
  agg_volume: number;
  agg_price: number;
  total_value: number;
  txn_type: TxnType;
  source_url: string;
  release_time: string;
  disclosure_id: string;
  headline?: string;
  market: string;
  language?: string;
};

export type SeedPayload = {
  version: number;
  fetched_at: string;
  days_fetched: number;
  count: number;
  transactions: Transaction[];
};

export type FilterState = {
  markets: string[];
  companies: string[];
  txnType: "All" | "BUY" | "SELL" | "OTHER";
  hideOther: boolean;
  minValue: number;
};

export type RefreshResult = {
  transactions: Transaction[];
  listings: number;
  reused: number;
  fetched: number;
  parsed: number;
  unparsed: number;
  errors: number;
  truncated: boolean;
  days: number;
  fetchedAt: string;
};
