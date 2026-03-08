"""
Helsinki Insider Trading Dashboard
Monitors PDMR (Managers' Transactions) from Nasdaq Helsinki.
Run: streamlit run app.py
"""

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import streamlit as st
from bs4 import BeautifulSoup

# ─── Constants ────────────────────────────────────────────────────────────────

API_URL = "https://api.news.eu.nasdaq.com/news/query.action"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/html, */*",
}
REQUEST_DELAY = 0.4  # seconds between detail-page fetches
MAX_RETRIES = 3
PAGE_SIZE = 200
MARKETS = ["Main Market, Helsinki", "First North Finland"]
CACHE_DIR = Path(__file__).parent / "data"
CACHE_FILE = CACHE_DIR / "transactions.json"
DEFAULT_DAYS = 30

# ─── Rate Limiter ─────────────────────────────────────────────────────────────


class RateLimiter:
    def __init__(self, min_interval: float = REQUEST_DELAY):
        self.min_interval = min_interval
        self._last = 0.0

    def wait(self):
        elapsed = time.time() - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last = time.time()


_limiter = RateLimiter()

# ─── Networking ───────────────────────────────────────────────────────────────


def _get(url: str, params: dict | None = None, timeout: int = 30) -> requests.Response:
    """GET with rate limiting and retry."""
    for attempt in range(MAX_RETRIES):
        try:
            _limiter.wait()
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r
        except requests.RequestException:
            if attempt == MAX_RETRIES - 1:
                raise
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("Max retries exceeded")


# ─── Listing API ──────────────────────────────────────────────────────────────


def _fetch_market_listings(market: str, days: int) -> list[dict]:
    """Paginate through a single market's announcements within `days`."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    items: list[dict] = []
    start = 0

    while True:
        params = {
            "type": "json",
            "showCompany": "true",
            "showAttachments": "true",
            "countResults": "false",
            "market": market,
            "cnscategory": "Managers' Transactions",
            "language": "en",
            "limit": str(PAGE_SIZE),
            "start": str(start),
        }
        try:
            r = _get(API_URL, params=params)
            data = r.json()
        except Exception:
            break

        page_items = data.get("results", {}).get("item", [])
        if not page_items:
            break

        for item in page_items:
            rt = _parse_release_time(item.get("releaseTime", ""))
            if rt and rt < cutoff:
                return items
            items.append(item)

        if len(page_items) < PAGE_SIZE:
            break
        start += PAGE_SIZE

    return items


def fetch_listings(days: int) -> list[dict]:
    """Fetch announcements from all Finnish markets, deduplicated."""
    all_items: list[dict] = []
    seen_ids: set[int] = set()

    for market in MARKETS:
        market_items = _fetch_market_listings(market, days)
        for item in market_items:
            did = item.get("disclosureId")
            if did not in seen_ids:
                seen_ids.add(did)
                all_items.append(item)

    # Sort by releaseTime descending
    all_items.sort(
        key=lambda x: _parse_release_time(x.get("releaseTime", "")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return all_items


def _parse_release_time(s: str) -> datetime | None:
    """Parse '2026-03-02 15:30:00 +0000' into a tz-aware datetime."""
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S %z")
    except (ValueError, AttributeError):
        return None


# ─── Detail-page parsing ─────────────────────────────────────────────────────

# Regex patterns for field extraction
_RE = {
    "name": re.compile(r"Name\s*:\s*(.+)", re.I),
    "position": re.compile(r"Position\s*:\s*(.+)", re.I),
    "issuer": re.compile(r"Issuer\s*:\s*(.+)", re.I),
    "lei": re.compile(r"LEI\s*:\s*([A-Z0-9]{20})", re.I),
    "notification_type": re.compile(r"Notification type\s*:\s*(.+)", re.I),
    "reference": re.compile(r"Reference number\s*:\s*(.+)", re.I),
    "txn_date": re.compile(r"Transaction date\s*:\s*(\d{4}-\d{2}-\d{2})"),
    "venue": re.compile(r"Venue\s*:\s*(.+)", re.I),
    "instrument": re.compile(r"Instrument type\s*:\s*(.+)", re.I),
    "isin": re.compile(r"ISIN\s*:\s*([A-Z]{2}[A-Z0-9]{9,10})"),
    "nature": re.compile(r"Nature of (?:the )?transaction\s*:\s*(.+)", re.I),
    # (1): Volume: 2391 Unit price: 6.3015 EUR
    "detail": re.compile(
        r"\((\d+)\)\s*:\s*Volume\s*:\s*([\d\s,.]+?)\s*(?:Unit price|Price)\s*:\s*([\d\s,.]+)\s*(?:EUR)?",
        re.I,
    ),
    # Volume: 3195 Unit price: 13.93 EUR  (no (N): prefix — Apetit style)
    "detail_bare": re.compile(
        r"^Volume\s*:\s*([\d\s,.]+?)\s*(?:Unit price|Price)\s*:\s*([\d\s,.]+)\s*(?:EUR)?",
        re.I,
    ),
    # "Volume: 49204 Volume weighted average price: 1.74985 EUR" (same line)
    "agg_volume": re.compile(
        r"(?:Aggregated.*?)?Volume\s*:\s*([\d\s,.]+?)\s*Volume weighted average price",
        re.I,
    ),
    "agg_price": re.compile(
        r"Volume weighted average price\s*:\s*([\d\s,.]+)", re.I
    ),
    # Fallback: standalone "Volume weighted average price:" on its own line
    "agg_price_standalone": re.compile(
        r"^Volume weighted average price\s*:\s*([\d\s,.]+)", re.I
    ),
}


def _clean_num(s: str) -> float:
    """Convert '1 234.56' or '1,234.56' or '1234,56' or '35,000,000' to float."""
    s = s.strip().replace(" ", "")
    if "," in s and "." not in s:
        # Multiple commas = thousands separators (e.g. "35,000,000")
        # Single comma could be European decimal (e.g. "1234,56")
        if s.count(",") > 1:
            s = s.replace(",", "")
        else:
            # Heuristic: if 3 digits after comma, it's a thousands separator
            parts = s.split(",")
            if len(parts) == 2 and len(parts[1]) == 3:
                s = s.replace(",", "")
            else:
                s = s.replace(",", ".")
    elif "," in s and "." in s:
        # 1,234.56 → remove comma; or 1.234,56 → comma is decimal
        if s.rindex(",") > s.rindex("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _extract_text_lines(html: str) -> list[str]:
    """Parse HTML and return a flat list of text lines."""
    soup = BeautifulSoup(html, "html.parser")
    body = soup.find("div", id="view-body")
    if not body:
        # Try mfn-body wrapper
        body = soup.find("div", class_="mfn-body")
    if not body:
        body = soup.find("body")
    if not body:
        return []

    # Replace <br> with newlines
    for br in body.find_all("br"):
        br.replace_with("\n")

    text = body.get_text("\n", strip=False)
    return [line.strip() for line in text.split("\n") if line.strip()]


def _split_transaction_blocks(lines: list[str]) -> list[list[str]]:
    """Split lines into transaction blocks on '____' dividers or 'Transaction date' repeats."""
    blocks: list[list[str]] = []
    current: list[str] = []

    for line in lines:
        if re.match(r"^_{4,}$", line):
            if current:
                blocks.append(current)
                current = []
        else:
            current.append(line)
    if current:
        blocks.append(current)

    return blocks if blocks else [lines]


def parse_announcement(html: str) -> list[dict]:
    """Parse a detail-page HTML into one or more transaction dicts."""
    lines = _extract_text_lines(html)
    if not lines:
        return []

    blocks = _split_transaction_blocks(lines)

    # Extract shared person info from the full text
    all_text = lines
    person_info = _extract_person_info(all_text)

    transactions = []
    for block in blocks:
        txn = _extract_transaction(block)
        if txn.get("nature") or txn.get("txn_date"):
            merged = {**person_info, **txn}
            # Compute total value
            vol = merged.get("agg_volume", 0.0)
            price = merged.get("agg_price", 0.0)
            merged["total_value"] = vol * price
            merged["txn_type"] = _classify(merged.get("nature", ""))
            transactions.append(merged)

    # If no transactions found from blocks, try parsing the entire text as one
    if not transactions:
        txn = _extract_transaction(lines)
        if txn.get("nature") or txn.get("txn_date"):
            merged = {**person_info, **txn}
            vol = merged.get("agg_volume", 0.0)
            price = merged.get("agg_price", 0.0)
            merged["total_value"] = vol * price
            merged["txn_type"] = _classify(merged.get("nature", ""))
            transactions.append(merged)

    return transactions


def _extract_person_info(lines: list[str]) -> dict:
    """Extract person name, position, issuer, and related PDMR from lines."""
    info: dict = {}
    section = None  # Track which section we're in

    for line in lines:
        ll = line.lower()

        # Detect section headers
        if "person subject to" in ll:
            section = "subject"
        elif "person discharging" in ll:
            section = "pdmr"

        m_name = _RE["name"].search(line)
        m_pos = _RE["position"].search(line)

        # Capture subject person (first Name/Position after "Person subject to")
        if section == "subject":
            if not info.get("name") and m_name:
                info["name"] = m_name.group(1).strip()
            if not info.get("position") and m_pos:
                info["position"] = m_pos.group(1).strip()

        # Capture related PDMR (from "Person Discharging Managerial Responsibilities")
        if section == "pdmr":
            if not info.get("related_pdmr") and m_name:
                val = m_name.group(1).strip()
                # Don't re-capture the same name
                if val != info.get("name"):
                    info["related_pdmr"] = val
            if not info.get("related_pdmr_position") and m_pos:
                val = m_pos.group(1).strip()
                if val != info.get("position"):
                    info["related_pdmr_position"] = val

        if not info.get("issuer"):
            m = _RE["issuer"].search(line)
            if m:
                info["issuer"] = m.group(1).strip()

        if not info.get("lei"):
            m = _RE["lei"].search(line)
            if m:
                info["lei"] = m.group(1).strip()

        if not info.get("notification_type"):
            m = _RE["notification_type"].search(line)
            if m:
                info["notification_type"] = m.group(1).strip()

        if not info.get("reference"):
            m = _RE["reference"].search(line)
            if m:
                info["reference"] = m.group(1).strip()

    # Fallback: if no person section detected, take first Name: match
    if not info.get("name"):
        for line in lines:
            m = _RE["name"].search(line)
            if m:
                info["name"] = m.group(1).strip()
                break

    # For legal entities: enrich the display name with the related PDMR
    if info.get("related_pdmr"):
        pos = info.get("position", "")
        if "closely associated" in pos.lower() or "legal" in pos.lower():
            # Use related PDMR's position as the display position
            if info.get("related_pdmr_position"):
                info["position"] = info["related_pdmr_position"]
            # Append related PDMR to name for clarity
            info["name"] = f"{info['name']} (via {info['related_pdmr']})"

    return info


def _extract_transaction(lines: list[str]) -> dict:
    """Extract transaction details from a block of lines."""
    txn: dict = {}
    details: list[dict] = []
    in_aggregated = False

    for line in lines:
        if not txn.get("txn_date"):
            m = _RE["txn_date"].search(line)
            if m:
                txn["txn_date"] = m.group(1)

        if not txn.get("venue"):
            m = _RE["venue"].search(line)
            if m:
                txn["venue"] = m.group(1).strip()
            elif "outside a trading venue" in line.lower():
                txn["venue"] = "Outside a trading venue"

        if not txn.get("instrument"):
            m = _RE["instrument"].search(line)
            if m:
                txn["instrument"] = m.group(1).strip()

        if not txn.get("isin"):
            m = _RE["isin"].search(line)
            if m:
                txn["isin"] = m.group(1).strip()

        if not txn.get("nature"):
            m = _RE["nature"].search(line)
            if m:
                txn["nature"] = m.group(1).strip()

        # Track when we enter the aggregated section
        if re.search(r"aggregated\s+transaction", line, re.I):
            in_aggregated = True

        # Individual trade details — with (N): prefix
        m = _RE["detail"].search(line)
        if m:
            details.append(
                {
                    "seq": int(m.group(1)),
                    "volume": _clean_num(m.group(2)),
                    "price": _clean_num(m.group(3)),
                }
            )
        elif not in_aggregated:
            # Fallback: bare "Volume: X Unit price: Y" (no (N): prefix)
            m = _RE["detail_bare"].search(line)
            if m:
                details.append(
                    {
                        "seq": len(details) + 1,
                        "volume": _clean_num(m.group(1)),
                        "price": _clean_num(m.group(2)),
                    }
                )

        # Aggregated volume + price — same-line format (take last match)
        m = _RE["agg_volume"].search(line)
        if m:
            txn["agg_volume"] = _clean_num(m.group(1))

        m = _RE["agg_price"].search(line)
        if m:
            txn["agg_price"] = _clean_num(m.group(1))

        # Fallback: standalone "Volume weighted average price: X" on its own line
        if not txn.get("agg_price"):
            m = _RE["agg_price_standalone"].search(line)
            if m:
                txn["agg_price"] = _clean_num(m.group(1))

        # Fallback: standalone "Volume: X" in aggregated section (separate lines)
        if in_aggregated and not txn.get("agg_volume"):
            m = re.match(r"^Volume\s*:\s*([\d\s,.]+)$", line, re.I)
            if m:
                txn["agg_volume"] = _clean_num(m.group(1))

        # Reference per block
        if not txn.get("reference"):
            m = _RE["reference"].search(line)
            if m:
                txn["reference"] = m.group(1).strip()

    txn["sub_trades"] = details
    txn["num_sub_trades"] = len(details)

    # If no aggregated data but we have individual trades, compute them
    if not txn.get("agg_volume") and details:
        txn["agg_volume"] = sum(d["volume"] for d in details)
        total_val = sum(d["volume"] * d["price"] for d in details)
        txn["agg_price"] = total_val / txn["agg_volume"] if txn["agg_volume"] else 0.0
    elif not txn.get("agg_volume"):
        txn["agg_volume"] = 0.0
    if not txn.get("agg_price"):
        txn["agg_price"] = 0.0

    return txn


def _classify(nature: str) -> str:
    """Map transaction nature to BUY / SELL / OTHER."""
    n = (nature or "").upper()
    if "ACQUISITION" in n:
        return "BUY"
    elif "DISPOSAL" in n:
        return "SELL"
    else:
        return "OTHER"


# ─── Data Loading ─────────────────────────────────────────────────────────────

_TODAY = datetime.now(timezone.utc).date()


def _fix_date(raw: str | None) -> pd.Timestamp | None:
    """Parse a date string, fixing YYYY-DD-MM typos (day/month swapped)."""
    if not raw or not isinstance(raw, str):
        return pd.NaT
    raw = raw.strip()

    # Extract components from YYYY-XX-YY
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", raw)
    if not m:
        return pd.NaT
    year, a, b = int(m.group(1)), int(m.group(2)), int(m.group(3))

    def _try_date(y, month, day):
        try:
            return datetime(y, month, day).date()
        except ValueError:
            return None

    std = _try_date(year, a, b)     # YYYY-MM-DD (standard)
    swp = _try_date(year, b, a)     # YYYY-DD-MM (swapped)

    # Case 1: standard parse invalid (month > 12) — must be swapped
    if std is None and swp is not None:
        return pd.Timestamp(swp)

    # Case 2: standard parses but is in the future — try swapped
    if std is not None and std > _TODAY and swp is not None and swp <= _TODAY:
        return pd.Timestamp(swp)

    # Case 3: standard parse is valid and not in future
    if std is not None:
        return pd.Timestamp(std)

    return pd.NaT


def _clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Apply type conversions and fallbacks to the raw transaction DataFrame."""
    if df.empty:
        return df
    if "txn_date" in df.columns:
        df["txn_date"] = df["txn_date"].apply(_fix_date)
    if "release_time" in df.columns:
        df["release_time"] = pd.to_datetime(
            df["release_time"], format="%Y-%m-%d %H:%M:%S %z", errors="coerce"
        )
    for col in ["agg_volume", "agg_price", "total_value"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    if "issuer" in df.columns and "source_company" in df.columns:
        df["issuer"] = df["issuer"].fillna(df["source_company"])
    elif "source_company" in df.columns:
        df["issuer"] = df["source_company"]
    return df


def _save_cache(df: pd.DataFrame, days: int):
    """Save transactions to local JSON cache."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    # Drop sub_trades (list of dicts, not JSON-friendly) and convert dates to strings
    save_df = df.copy()
    if "sub_trades" in save_df.columns:
        save_df = save_df.drop(columns=["sub_trades"])
    for col in save_df.columns:
        if pd.api.types.is_datetime64_any_dtype(save_df[col]):
            if col == "txn_date":
                # Save as YYYY-MM-DD (date only) so _fix_date can re-parse it
                save_df[col] = save_df[col].dt.strftime("%Y-%m-%d").where(save_df[col].notna(), None)
            else:
                save_df[col] = save_df[col].dt.strftime("%Y-%m-%d %H:%M:%S %z").where(save_df[col].notna(), None)
    records = save_df.where(save_df.notna(), None).to_dict(orient="records")
    payload = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "days_fetched": days,
        "count": len(records),
        "transactions": records,
    }
    CACHE_FILE.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")


def _load_cache() -> tuple[pd.DataFrame | None, dict | None]:
    """Load transactions from local JSON cache. Returns (df, metadata) or (None, None)."""
    if not CACHE_FILE.exists():
        return None, None
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        records = data.get("transactions", [])
        if not records:
            return None, None
        df = pd.DataFrame(records)
        df = _clean_dataframe(df)
        meta = {
            "fetched_at": data.get("fetched_at", ""),
            "days_fetched": data.get("days_fetched", 0),
            "count": data.get("count", len(records)),
        }
        return df, meta
    except (json.JSONDecodeError, KeyError, ValueError):
        return None, None


def _fetch_and_cache(days: int) -> pd.DataFrame:
    """Fetch from Nasdaq, parse, save to cache, return DataFrame."""
    status = st.status(f"Fetching insider transactions (last {days} days)...", expanded=True)

    with status:
        st.write(f"Fetching announcements from {len(MARKETS)} markets (Main Market + First North)...")
        listings = fetch_listings(days)
        st.write(f"Found **{len(listings)}** announcements.")

        if not listings:
            status.update(label="No announcements found", state="error")
            return pd.DataFrame()

        all_txns: list[dict] = []
        errors = 0
        progress = st.progress(0, text="Parsing announcements...")

        for i, item in enumerate(listings):
            company = item.get("company", "Unknown")
            msg_url = item.get("messageUrl", "")
            progress.progress(
                (i + 1) / len(listings),
                text=f"Parsing {i + 1}/{len(listings)}: {company}",
            )
            try:
                r = _get(msg_url)
                txns = parse_announcement(r.text)
                for txn in txns:
                    txn["source_url"] = msg_url
                    txn["release_time"] = item.get("releaseTime", "")
                    txn["source_company"] = company
                    txn["disclosure_id"] = item.get("disclosureId", "")
                    txn["headline"] = item.get("headline", "")
                    txn["market"] = item.get("market", "")
                all_txns.extend(txns)
            except Exception as e:
                errors += 1
                st.warning(f"Failed to parse: {company} — {e}")

        progress.empty()

        if errors:
            st.write(f"Completed with **{errors}** errors.")

        status.update(
            label=f"Loaded {len(all_txns)} transactions from {len(listings)} announcements",
            state="complete",
        )

    if not all_txns:
        return pd.DataFrame()

    df = pd.DataFrame(all_txns)
    df = _clean_dataframe(df)

    # Save to disk
    _save_cache(df, days)

    return df


# ─── Filtering ────────────────────────────────────────────────────────────────


def apply_filters(df: pd.DataFrame, companies, txn_type, min_value, hide_other, markets) -> pd.DataFrame:
    """Apply sidebar filters to the DataFrame."""
    if df.empty:
        return df
    filtered = df.copy()
    if hide_other:
        filtered = filtered[filtered["txn_type"].isin(["BUY", "SELL"])]
    if markets and "market" in filtered.columns:
        filtered = filtered[filtered["market"].isin(markets)]
    if companies:
        filtered = filtered[filtered["issuer"].isin(companies)]
    if txn_type != "All":
        filtered = filtered[filtered["txn_type"] == txn_type]
    if min_value > 0:
        filtered = filtered[filtered["total_value"] >= min_value]
    return filtered


# ─── Dashboard ────────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Helsinki Insider Trading",
    page_icon="\U0001F4CA",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("Helsinki Insider Trading Dashboard")
st.caption("Nasdaq Helsinki — Managers' Transactions (PDMR)")

# ── Data loading (from cache or fetch) ────────────────────────────────────────

if "df" not in st.session_state:
    cached_df, cached_meta = _load_cache()
    if cached_df is not None and not cached_df.empty:
        st.session_state["df"] = cached_df
        st.session_state["meta"] = cached_meta
    else:
        # First run — auto-fetch default days
        st.session_state["df"] = _fetch_and_cache(DEFAULT_DAYS)
        st.session_state["meta"] = {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "days_fetched": DEFAULT_DAYS,
        }

df = st.session_state["df"]
meta = st.session_state.get("meta", {})

if df.empty:
    st.warning("No transaction data found. Click 'Refresh Data' in the sidebar to fetch.")
    # Still show sidebar with refresh button
    with st.sidebar:
        st.header("Data")
        refresh_days = st.number_input("Days to fetch", min_value=1, max_value=730, value=DEFAULT_DAYS)
        if st.button("Refresh Data", type="primary"):
            st.session_state["df"] = _fetch_and_cache(refresh_days)
            st.session_state["meta"] = {
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "days_fetched": refresh_days,
            }
            st.rerun()
    st.stop()

# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    # Data info + refresh
    st.header("Data")
    fetched_at = meta.get("fetched_at", "")
    days_fetched = meta.get("days_fetched", "?")
    if fetched_at:
        try:
            ft = datetime.fromisoformat(fetched_at).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            ft = fetched_at
        st.caption(f"Last updated: **{ft} UTC**")
    st.caption(f"**{len(df)}** transactions | **{days_fetched}** days | **{df['issuer'].nunique()}** companies")

    refresh_days = st.number_input("Days to fetch", min_value=1, max_value=730, value=int(days_fetched) if isinstance(days_fetched, (int, float)) else DEFAULT_DAYS)
    if st.button("Refresh Data", type="primary"):
        st.session_state["df"] = _fetch_and_cache(refresh_days)
        st.session_state["meta"] = {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "days_fetched": refresh_days,
        }
        st.rerun()

    st.divider()

    # Filters
    st.header("Filters")

    # Market segment filter
    available_markets = sorted(df["market"].dropna().unique().tolist()) if "market" in df.columns else []
    if len(available_markets) > 1:
        selected_markets = st.multiselect(
            "Market",
            options=available_markets,
            default=available_markets,
            placeholder="All markets",
        )
        if not selected_markets:
            selected_markets = available_markets
    else:
        selected_markets = available_markets

    companies_list = sorted(df["issuer"].dropna().unique().tolist())
    selected_companies = st.multiselect(
        "Companies",
        options=companies_list,
        default=[],
        placeholder="All companies",
    )
    if not selected_companies:
        selected_companies = companies_list

    txn_type = st.radio("Transaction Type", ["All", "BUY", "SELL", "OTHER"], horizontal=True)
    hide_other = st.checkbox("Hide incentives / other (show only Buy & Sell)", value=True)
    min_value = st.number_input("Min Total Value (EUR)", min_value=0, value=0, step=1000)

# Apply filters
fdf = apply_filters(df, selected_companies, txn_type, min_value, hide_other, selected_markets)

if fdf.empty:
    st.info("No transactions match the current filters.")
    st.stop()

# ── Tabs ──────────────────────────────────────────────────────────────────────
tab1, tab2, tab2b, tab3, tab4, tab5 = st.tabs(
    [
        "Recent Transactions",
        "Last 7 Days",
        "Last 30 Days",
        "Trends",
        "Actionable Insights",
        "Company Analysis",
    ]
)

# Column rename map (shared across tabs)
col_rename = {
    "txn_date": "Date",
    "issuer": "Company",
    "name": "Person",
    "position": "Position",
    "txn_type": "Type",
    "nature": "Nature",
    "agg_volume": "Shares",
    "agg_price": "Avg Price (EUR)",
    "total_value": "Total Value (EUR)",
    "market": "Market",
    "venue": "Venue",
    "isin": "ISIN",
    "source_url": "Link",
}

# ── Tab 1: Recent Transactions ────────────────────────────────────────────────
with tab1:
    st.subheader("Recent Insider Transactions")

    display_cols = [
        "txn_date",
        "issuer",
        "name",
        "position",
        "txn_type",
        "nature",
        "agg_volume",
        "agg_price",
        "total_value",
        "market",
        "venue",
        "isin",
        "source_url",
    ]
    available_cols = [c for c in display_cols if c in fdf.columns]
    tdf = fdf[available_cols].copy()
    tdf = tdf.sort_values("txn_date", ascending=False, na_position="last")
    tdf = tdf.rename(columns=col_rename)

    def _color_type(val):
        if val == "BUY":
            return "color: #00c853; font-weight: bold"
        elif val == "SELL":
            return "color: #ff1744; font-weight: bold"
        return "color: #9e9e9e"

    styled = tdf.style.map(_color_type, subset=["Type"] if "Type" in tdf.columns else [])
    if "Total Value (EUR)" in tdf.columns:
        styled = styled.format({"Total Value (EUR)": "{:,.0f}", "Shares": "{:,.0f}", "Avg Price (EUR)": "{:,.4f}"})
    if "Date" in tdf.columns:
        styled = styled.format({"Date": lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else ""})

    st.dataframe(
        styled,
        width="stretch",
        height=600,
        column_config={
            "Link": st.column_config.LinkColumn("Link", display_text="View"),
        },
    )

    st.caption(f"Showing {len(tdf)} transactions")

def _render_insights(data: pd.DataFrame, period_label: str):
    """Render insight summary cards for a given time-filtered DataFrame."""
    if data.empty:
        st.info(f"No transactions for {period_label}.")
        return

    buys = data[data["txn_type"] == "BUY"]
    sells = data[data["txn_type"] == "SELL"]
    buy_total = buys["total_value"].sum()
    sell_total = sells["total_value"].sum()
    net_flow = buy_total - sell_total

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Total Transactions", len(data))
    col2.metric("Total Buy Volume", f"{buy_total:,.0f} EUR")
    col3.metric("Total Sell Volume", f"{sell_total:,.0f} EUR")
    if net_flow > 0:
        col4.metric("Net Flow", f"{net_flow:+,.0f} EUR", delta="Bullish", delta_color="normal")
    elif net_flow < 0:
        col4.metric("Net Flow", f"{net_flow:+,.0f} EUR", delta="-Bearish", delta_color="normal")
    else:
        col4.metric("Net Flow", f"{net_flow:+,.0f} EUR", delta="Neutral", delta_color="off")

    st.divider()

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Top Companies by Buy Volume**")
        if not buys.empty:
            top_buys = buys.groupby("issuer")["total_value"].sum().nlargest(5).reset_index()
            top_buys.columns = ["Company", "Buy Volume (EUR)"]
            st.dataframe(top_buys.style.format({"Buy Volume (EUR)": "{:,.0f}"}), width="stretch")
        else:
            st.caption("No buys this period.")

    with c2:
        st.markdown("**Top Companies by Sell Volume**")
        if not sells.empty:
            top_sells = sells.groupby("issuer")["total_value"].sum().nlargest(5).reset_index()
            top_sells.columns = ["Company", "Sell Volume (EUR)"]
            st.dataframe(top_sells.style.format({"Sell Volume (EUR)": "{:,.0f}"}), width="stretch")
        else:
            st.caption("No sells this period.")

    st.divider()
    st.markdown("**Largest Single Transactions**")
    largest = data.nlargest(5, "total_value")[
        ["txn_date", "issuer", "name", "txn_type", "agg_volume", "agg_price", "total_value"]
    ].copy()
    largest.columns = ["Date", "Company", "Person", "Type", "Shares", "Avg Price", "Total Value (EUR)"]
    st.dataframe(
        largest.style.format({"Total Value (EUR)": "{:,.0f}", "Shares": "{:,.0f}", "Avg Price": "{:,.4f}"}),
        width="stretch",
    )


# ── Tab 2: Last 7 Days ────────────────────────────────────────────────────────
with tab2:
    st.subheader("Last 7 Days")

    today = pd.Timestamp.now().normalize()
    mask_7d = fdf["txn_date"] >= (today - pd.Timedelta(days=7)) if "txn_date" in fdf.columns else pd.Series(False, index=fdf.index)
    _render_insights(fdf[mask_7d], "the last 7 days")

# ── Tab 2b: Last 30 Days ─────────────────────────────────────────────────────
with tab2b:
    st.subheader("Last 30 Days")

    today = pd.Timestamp.now().normalize()
    mask_30d = fdf["txn_date"] >= (today - pd.Timedelta(days=30)) if "txn_date" in fdf.columns else pd.Series(False, index=fdf.index)
    _render_insights(fdf[mask_30d], "the last 30 days")


# ── Tab 3: Trends ─────────────────────────────────────────────────────────────
with tab3:
    st.subheader("Insider Trading Trends")

    trade_df = fdf[fdf["txn_type"].isin(["BUY", "SELL"])].copy()

    if trade_df.empty:
        st.info("No BUY/SELL transactions to chart.")
    else:
        # Net insider flow over time
        st.markdown("#### Net Insider Flow Over Time")
        daily = trade_df.copy()
        daily["date"] = daily["txn_date"].dt.date
        is_buy = daily["txn_type"] == "BUY"
        daily["signed_value"] = daily["total_value"].where(is_buy, -daily["total_value"])
        daily_agg = daily.groupby(["date", "txn_type"])["total_value"].sum().reset_index()
        is_buy_agg = daily_agg["txn_type"] == "BUY"
        daily_agg["value_display"] = daily_agg["total_value"].where(is_buy_agg, -daily_agg["total_value"])

        fig_flow = go.Figure()
        buy_daily = daily_agg[daily_agg["txn_type"] == "BUY"]
        sell_daily = daily_agg[daily_agg["txn_type"] == "SELL"]
        fig_flow.add_trace(
            go.Bar(x=buy_daily["date"], y=buy_daily["value_display"], name="BUY", marker_color="#00c853")
        )
        fig_flow.add_trace(
            go.Bar(x=sell_daily["date"], y=sell_daily["value_display"], name="SELL", marker_color="#ff1744")
        )
        fig_flow.update_layout(
            barmode="relative",
            xaxis_title="Date",
            yaxis_title="Value (EUR)",
            height=400,
            margin=dict(t=10),
        )
        st.plotly_chart(fig_flow, width="stretch")

        # Cumulative flow
        st.markdown("#### Cumulative Net Insider Flow")
        cum_daily = daily.groupby("date")["signed_value"].sum().cumsum().reset_index()
        cum_daily.columns = ["date", "cumulative"]
        fig_cum = px.area(cum_daily, x="date", y="cumulative", color_discrete_sequence=["#1e88e5"])
        fig_cum.update_layout(
            xaxis_title="Date",
            yaxis_title="Cumulative Net Flow (EUR)",
            height=350,
            margin=dict(t=10),
        )
        st.plotly_chart(fig_cum, width="stretch")

        # Value by company
        st.markdown("#### Total Value by Company")
        company_val = (
            trade_df.groupby(["issuer", "txn_type"])["total_value"]
            .sum()
            .reset_index()
        )
        # Get top 15 companies by total value
        top_companies = (
            trade_df.groupby("issuer")["total_value"].sum().nlargest(15).index.tolist()
        )
        company_val = company_val[company_val["issuer"].isin(top_companies)]
        is_buy_cv = company_val["txn_type"] == "BUY"
        company_val["signed"] = company_val["total_value"].where(is_buy_cv, -company_val["total_value"])

        fig_company = go.Figure()
        for tt, color in [("BUY", "#00c853"), ("SELL", "#ff1744")]:
            subset = company_val[company_val["txn_type"] == tt]
            fig_company.add_trace(
                go.Bar(y=subset["issuer"], x=subset["signed"], name=tt, marker_color=color, orientation="h")
            )
        fig_company.update_layout(
            barmode="relative",
            xaxis_title="Value (EUR)",
            height=max(400, len(top_companies) * 30),
            margin=dict(l=200, t=10),
        )
        st.plotly_chart(fig_company, width="stretch")

        # Top 10 transactions
        st.markdown("#### Top 10 Largest Transactions")
        top10 = trade_df.nlargest(10, "total_value")
        fig_top = px.scatter(
            top10,
            x="txn_date",
            y="total_value",
            color="txn_type",
            size="total_value",
            hover_data=["issuer", "name", "agg_volume", "agg_price"],
            color_discrete_map={"BUY": "#00c853", "SELL": "#ff1744"},
            labels={"total_value": "Value (EUR)", "txn_date": "Date", "txn_type": "Type"},
        )
        fig_top.update_layout(height=400, margin=dict(t=10))
        st.plotly_chart(fig_top, width="stretch")


# ── Tab 4: Actionable Insights ────────────────────────────────────────────────
with tab4:
    st.subheader("Actionable Insights")

    trade_df = fdf[fdf["txn_type"].isin(["BUY", "SELL"])].copy()

    if trade_df.empty:
        st.info("No BUY/SELL transactions for analysis.")
    else:
        # Large trade alerts
        st.markdown("#### Large Trade Alerts")
        threshold = st.number_input(
            "Alert threshold (EUR)", min_value=10000, value=100000, step=10000, key="alert_threshold"
        )
        large = trade_df[trade_df["total_value"] >= threshold].sort_values("total_value", ascending=False)
        if large.empty:
            st.caption(f"No transactions above {threshold:,.0f} EUR.")
        else:
            for _, row in large.head(20).iterrows():
                icon = "\U0001F7E2" if row["txn_type"] == "BUY" else "\U0001F534"
                date_str = row["txn_date"].strftime("%Y-%m-%d") if pd.notna(row["txn_date"]) else "N/A"
                st.markdown(
                    f"{icon} **{row['issuer']}** — {row['name']} ({row['position'] if 'position' in row.index and pd.notna(row['position']) else 'N/A'}) "
                    f"**{row['txn_type']}** {row['agg_volume']:,.0f} shares @ {row['agg_price']:,.2f} EUR = "
                    f"**{row['total_value']:,.0f} EUR** on {date_str}"
                )

        st.divider()

        # Insider clusters: companies with 3+ transactions in the same week
        st.markdown("#### Insider Buying/Selling Clusters")
        st.caption("Companies with 3+ insider transactions in the same week")

        if "txn_date" in trade_df.columns:
            cluster_df = trade_df.dropna(subset=["txn_date"]).copy()
            cluster_df["week"] = (
                cluster_df["txn_date"].dt.isocalendar().week.astype(int).astype(str)
                + "-"
                + cluster_df["txn_date"].dt.year.astype(str)
            )
            clusters = cluster_df.groupby(["issuer", "week", "txn_type"]).agg(
                count=("name", "size"),
                total_val=("total_value", "sum"),
                persons=("name", lambda x: ", ".join(x.dropna().unique())),
            ).reset_index()
            clusters = clusters[clusters["count"] >= 3].sort_values("total_val", ascending=False)

            if clusters.empty:
                st.caption("No clusters detected.")
            else:
                for _, row in clusters.head(10).iterrows():
                    icon = "\U0001F7E2" if row["txn_type"] == "BUY" else "\U0001F534"
                    st.markdown(
                        f"{icon} **{row['issuer']}** — Week {row['week']}: "
                        f"**{row['count']} {row['txn_type']}s** totaling **{row['total_val']:,.0f} EUR**\n\n"
                        f"&nbsp;&nbsp;&nbsp;&nbsp;Persons: {row['persons']}"
                    )

        st.divider()

        # Most active companies
        st.markdown("#### Most Active Companies")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**By Transaction Count**")
            active_count = trade_df.groupby("issuer").size().reset_index(name="Transactions")
            active_count = active_count.sort_values("Transactions", ascending=False).head(10)
            st.dataframe(active_count, width="stretch")

        with c2:
            st.markdown("**By Total Value**")
            active_val = trade_df.groupby("issuer")["total_value"].sum().reset_index()
            active_val.columns = ["Company", "Total Value (EUR)"]
            active_val = active_val.sort_values("Total Value (EUR)", ascending=False).head(10)
            st.dataframe(
                active_val.style.format({"Total Value (EUR)": "{:,.0f}"}),
                width="stretch",
            )

        st.divider()

        # Buy/Sell ratio
        st.markdown("#### Buy/Sell Imbalance by Company")
        ratio = trade_df.groupby(["issuer", "txn_type"])["total_value"].sum().unstack(fill_value=0)
        if "BUY" not in ratio.columns:
            ratio["BUY"] = 0
        if "SELL" not in ratio.columns:
            ratio["SELL"] = 0
        ratio["net"] = ratio["BUY"] - ratio["SELL"]
        ratio["signal"] = ratio["net"].apply(lambda x: "Strong Buy" if x > 50000 else ("Strong Sell" if x < -50000 else "Neutral"))
        ratio = ratio.sort_values("net", ascending=False).reset_index()
        ratio.columns = ["Company", "Buy (EUR)", "Sell (EUR)", "Net (EUR)", "Signal"]

        def _color_signal(val):
            if val == "Strong Buy":
                return "background-color: rgba(0,200,83,0.2); color: #00c853"
            elif val == "Strong Sell":
                return "background-color: rgba(255,23,68,0.2); color: #ff1744"
            return ""

        st.dataframe(
            ratio.style.map(_color_signal, subset=["Signal"]).format(
                {"Buy (EUR)": "{:,.0f}", "Sell (EUR)": "{:,.0f}", "Net (EUR)": "{:+,.0f}"}
            ),
            width="stretch",
        )


# ── Tab 5: Company Analysis ──────────────────────────────────────────────────
with tab5:
    st.subheader("Company-Specific Analysis")

    company_list = sorted(fdf["issuer"].dropna().unique().tolist())
    if not company_list:
        st.info("No companies in dataset.")
    else:
        selected = st.selectbox("Select Company", company_list)
        cdf = fdf[fdf["issuer"] == selected].copy()

        if cdf.empty:
            st.info(f"No transactions for {selected}.")
        else:
            # Key metrics
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Total Transactions", len(cdf))
            buys_c = cdf[cdf["txn_type"] == "BUY"]
            sells_c = cdf[cdf["txn_type"] == "SELL"]
            c2.metric("Buy Transactions", len(buys_c))
            c3.metric("Sell Transactions", len(sells_c))
            net_c = buys_c["total_value"].sum() - sells_c["total_value"].sum()
            c4.metric("Net Flow", f"{net_c:+,.0f} EUR")

            st.divider()

            # Transaction timeline
            st.markdown("#### Transaction Timeline")
            trade_c = cdf[cdf["txn_type"].isin(["BUY", "SELL"])].copy()
            if not trade_c.empty:
                fig_timeline = go.Figure()
                for tt, color in [("BUY", "#00c853"), ("SELL", "#ff1744")]:
                    sub = trade_c[trade_c["txn_type"] == tt]
                    if not sub.empty:
                        fig_timeline.add_trace(
                            go.Scatter(
                                x=sub["txn_date"],
                                y=sub["total_value"],
                                mode="markers+text",
                                name=tt,
                                marker=dict(color=color, size=10),
                                text=sub["name"],
                                textposition="top center",
                                textfont=dict(size=9),
                                hovertemplate=(
                                    "<b>%{text}</b><br>"
                                    "Date: %{x}<br>"
                                    "Value: %{y:,.0f} EUR<br>"
                                    "<extra></extra>"
                                ),
                            )
                        )
                fig_timeline.update_layout(
                    yaxis_title="Value (EUR)",
                    xaxis_title="Date",
                    height=400,
                    margin=dict(t=10),
                )
                st.plotly_chart(fig_timeline, width="stretch")
            else:
                st.caption("No BUY/SELL transactions to chart.")

            # Person breakdown
            st.markdown("#### Person Breakdown")
            person_agg = (
                cdf.groupby(["name", "position", "txn_type"])
                .agg(count=("total_value", "size"), total=("total_value", "sum"))
                .reset_index()
            )
            person_agg.columns = ["Person", "Position", "Type", "Transactions", "Total Value (EUR)"]
            person_agg = person_agg.sort_values("Total Value (EUR)", ascending=False)
            st.dataframe(
                person_agg.style.format({"Total Value (EUR)": "{:,.0f}"}),
                width="stretch",
            )

            # Full transaction table
            st.markdown("#### All Transactions")
            show_cols = ["txn_date", "name", "position", "txn_type", "nature", "agg_volume", "agg_price", "total_value", "venue", "source_url"]
            show_cols = [c for c in show_cols if c in cdf.columns]
            ctable = cdf[show_cols].sort_values("txn_date", ascending=False)
            ctable = ctable.rename(columns=col_rename)
            st.dataframe(
                ctable,
                width="stretch",
                column_config={
                    "Link": st.column_config.LinkColumn("Link", display_text="View"),
                },
            )
