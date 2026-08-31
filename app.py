"""
Helsinki Insider Trading Dashboard
Monitors PDMR (Managers' Transactions) from Nasdaq Helsinki.
Run: streamlit run app.py
"""

import html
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
# Finnish-only filings use a different CNS category and have no English counterpart.
SOURCE_QUERIES = [
    {"language": "en", "cnscategory": "Managers' Transactions"},
    {"language": "fi", "cnscategory": "Johtohenkilöiden liiketoimet"},
]
CACHE_DIR = Path(__file__).parent / "data"
CACHE_FILE = CACHE_DIR / "transactions.json"
CACHE_VERSION = 3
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


def _fetch_market_listings(market: str, days: int, language: str, cnscategory: str) -> list[dict]:
    """Paginate through a single market/language/category within `days`."""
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
            "cnscategory": cnscategory,
            "language": language,
            "limit": str(PAGE_SIZE),
            "start": str(start),
        }
        r = _get(API_URL, params=params)
        data = r.json()

        page_items = data.get("results", {}).get("item", [])
        if isinstance(page_items, dict):
            page_items = [page_items]
        if not page_items:
            break

        page_had_recent = False
        for item in page_items:
            # The market filter is fuzzy: dual-listed issuers leak other venues.
            if item.get("market") and item.get("market") != market:
                continue
            rt = _parse_release_time(item.get("releaseTime", ""))
            if rt and rt < cutoff:
                continue
            item["_query_lang"] = language
            items.append(item)
            page_had_recent = True

        if len(page_items) < PAGE_SIZE:
            break
        last_rt = _parse_release_time(page_items[-1].get("releaseTime", ""))
        if (last_rt and last_rt < cutoff) or not page_had_recent:
            break
        start += PAGE_SIZE

    return items


_HEADLINE_NOISE = re.compile(
    r"(?i)managers['\u2019]?\s*transactions|johtohenkilöiden liiketoimet|"
    r"johdon liiketoimet|yhtiötiedote|pörssitiedote|stock exchange release"
)


def _listing_fingerprint(item: dict) -> tuple:
    """Identify EN/FI pairs of the same filing (company + minute + headline tail)."""
    company = (item.get("company") or "").strip().lower()
    rt = _parse_release_time(item.get("releaseTime", ""))
    minute = rt.replace(second=0, microsecond=0) if rt else None
    headline = item.get("headline") or ""
    tail = headline
    for sep in (" – ", " - ", ": ", " ("):
        parts = headline.split(sep)
        if len(parts) > 1:
            tail = parts[-1]
            break
    tail = _HEADLINE_NOISE.sub("", tail)
    tail = re.sub(r"[^0-9a-zA-ZåäöÅÄÖéÉüÜ]+", " ", tail).strip().lower()
    return (company, minute, tail)


def _tails_related(a: str, b: str) -> bool:
    """True when EN/FI headline tails describe the same person/entity."""
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    ta, tb = set(a.split()), set(b.split())
    if {t for t in ta & tb if len(t) >= 4}:
        return True
    for token in ta | tb:
        if len(token) < 6:
            continue
        other = b if token in ta else a
        if token[:6] in other:
            return True
    return False


def _dedupe_listings(items: list[dict]) -> list[dict]:
    """Keep English when an EN/FI pair exists; keep Finnish-only filings."""
    en_fps: set[tuple] = set()
    en_exact: set[tuple] = set()
    en_tails: dict[tuple, list[str]] = {}
    for item in items:
        lang = item.get("language") or item.get("_query_lang")
        if lang != "en":
            continue
        fp = _listing_fingerprint(item)
        en_fps.add(fp)
        en_exact.add(((item.get("company") or "").strip().lower(), item.get("releaseTime")))
        en_tails.setdefault((fp[0], fp[1]), []).append(fp[2])

    out: list[dict] = []
    seen_ids: set = set()
    for item in items:
        did = item.get("disclosureId")
        if did in seen_ids:
            continue
        lang = item.get("language") or item.get("_query_lang")
        if lang == "fi":
            fp = _listing_fingerprint(item)
            if fp[2] and fp in en_fps:
                continue
            if any(_tails_related(fp[2], tail) for tail in en_tails.get((fp[0], fp[1]), [])):
                continue
            if not fp[2]:
                key = ((item.get("company") or "").strip().lower(), item.get("releaseTime"))
                if key in en_exact:
                    continue
        seen_ids.add(did)
        out.append(item)
    return out


def fetch_listings(days: int) -> list[dict]:
    """Fetch announcements from all Finnish markets, both languages, deduplicated."""
    all_items: list[dict] = []
    seen_ids: set = set()

    for market in MARKETS:
        for query in SOURCE_QUERIES:
            try:
                market_items = _fetch_market_listings(
                    market, days, query["language"], query["cnscategory"]
                )
            except Exception:
                continue
            for item in market_items:
                did = item.get("disclosureId")
                if did in seen_ids:
                    continue
                seen_ids.add(did)
                all_items.append(item)

    all_items = _dedupe_listings(all_items)
    all_items.sort(
        key=lambda x: _parse_release_time(x.get("releaseTime", ""))
        or datetime.min.replace(tzinfo=timezone.utc),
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

# Regex patterns for field extraction (English + Finnish MAR templates)
_RE = {
    "name": re.compile(r"(?:Name|Nimi)\s*:\s*(.+)", re.I),
    "position": re.compile(r"(?:Position|Asema)\s*:\s*(.+)", re.I),
    "issuer": re.compile(r"(?:Issuer|Liikkeeseenlaskija)\s*:\s*(.+)", re.I),
    "lei": re.compile(r"LEI\s*:\s*([A-Z0-9]{20})", re.I),
    "notification_type": re.compile(r"(?:Notification type|Ilmoituksen luonne)\s*:\s*(.+)", re.I),
    "reference": re.compile(r"(?:Reference number|Viitenumero)\s*:\s*(.+)", re.I),
    "txn_date": re.compile(
        r"(?:Transaction date|Liiketoimen päivämäärä)\s*:\s*"
        r"(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})"
    ),
    "venue": re.compile(r"(?:Venue|Kauppapaikka)\s*:\s*(.+)", re.I),
    "instrument": re.compile(r"(?:Instrument type|Instrumenttityyppi)\s*:\s*(.+)", re.I),
    "isin": re.compile(r"ISIN\s*:\s*([A-Z]{2}[A-Z0-9]{9,10})"),
    "nature": re.compile(
        r"(?:Nature of (?:the )?transaction|Liiketoimen luonne)\s*:\s*(.+)", re.I
    ),
    # (1): Volume: 2391 Unit price: 6.3015 EUR  /  (1): Volyymi: 4 500 Yksikköhinta: 2.86 EUR
    "detail": re.compile(
        r"\((\d+)\)\s*:\s*(?:Volume|Volyymi)\s*:\s*([\d\s,.]+?)\s*"
        r"(?:Unit price|Yksikköhinta|Price)\s*:\s*([\d\s,.]+)\s*(?:EUR)?",
        re.I,
    ),
    # Volume: 3195 Unit price: 13.93 EUR  (no (N): prefix)
    # Volyymi 500 Yksikköhinta: 14.1 EUR   (Saga Furs style, optional colon)
    "detail_bare": re.compile(
        r"^(?:Volume|Volyymi)\s*:?\s*([\d\s,.]+?)\s*"
        r"(?:Unit price|Yksikköhinta|Price)\s*:\s*([\d\s,.]+)\s*(?:EUR)?",
        re.I,
    ),
    # Aggregated volume + VWAP / keskihinta on the same line
    "agg_volume": re.compile(
        r"(?:Volume|Volyymi)\s*:\s*([\d\s,.]+?)\s*"
        r"(?:Volume weighted average price|Keskihinta)",
        re.I,
    ),
    "agg_price": re.compile(
        r"(?:Volume weighted average price|Keskihinta)\s*:\s*([\d\s,.]+)", re.I
    ),
    "agg_price_standalone": re.compile(
        r"^(?:Volume weighted average price|Keskihinta)\s*:\s*([\d\s,.]+)", re.I
    ),
    "txn_date_line": re.compile(
        r"^(?:Transaction date|Liiketoimen päivämäärä)\s*:", re.I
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


def _normalize_txn_date(raw: str) -> str | None:
    """Normalize ISO or Finnish D.M.YYYY dates to YYYY-MM-DD."""
    raw = (raw or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", raw)
    if m:
        return raw
    m = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$", raw)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            datetime(year, month, day)
        except ValueError:
            return None
        return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def _split_transaction_blocks(lines: list[str]) -> list[list[str]]:
    """Split lines into transaction blocks on '____' dividers or repeated trade dates."""
    blocks: list[list[str]] = []
    current: list[str] = []
    current_has_date = False

    for line in lines:
        if re.match(r"^_{4,}$", line):
            if current:
                blocks.append(current)
                current = []
                current_has_date = False
            continue
        if _RE["txn_date_line"].match(line) and current_has_date:
            blocks.append(current)
            current = [line]
            continue
        if _RE["txn_date_line"].match(line):
            current_has_date = True
        current.append(line)
    if current:
        blocks.append(current)

    return blocks if blocks else [lines]


_WRAPPED_FIELD = re.compile(
    r"^(Name|Nimi|Position|Asema|Issuer|Liikkeeseenlaskija|Notification type|"
    r"Ilmoituksen luonne|Reference number|Viitenumero|Transaction date|"
    r"Liiketoimen päivämäärä|Venue|Kauppapaikka|Instrument type|Instrumenttityyppi|"
    r"ISIN|Nature of (?:the )?transaction|Liiketoimen luonne|"
    r"Volume weighted average price|Keskihinta|Volume|Volyymi)\s*:\s*$",
    re.I,
)


def _join_wrapped_fields(lines: list[str]) -> list[str]:
    """Join 'Label:' on one line with the value on the next (HTML wrapping)."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if _WRAPPED_FIELD.match(lines[i]) and i + 1 < len(lines):
            out.append(f"{lines[i]} {lines[i + 1]}")
            i += 2
            continue
        out.append(lines[i])
        i += 1
    return out


def parse_announcement(html: str) -> list[dict]:
    """Parse a detail-page HTML into one or more transaction dicts."""
    lines = _join_wrapped_fields(_extract_text_lines(html))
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

        # Detect section headers (EN + FI)
        if "person subject to" in ll or "ilmoitusvelvollinen" in ll:
            section = "subject"
        elif "person discharging" in ll or "johtotehtävissä toimiva" in ll:
            section = "pdmr"

        m_name = _RE["name"].search(line)
        m_pos = _RE["position"].search(line)

        # Capture subject person (first Name/Position after "Person subject to")
        if section == "subject":
            if not info.get("name") and m_name:
                info["name"] = re.sub(r"\s+", " ", m_name.group(1).strip())
            if not info.get("position") and m_pos:
                info["position"] = m_pos.group(1).strip()

        # Capture related PDMR (from "Person Discharging Managerial Responsibilities")
        if section == "pdmr":
            if not info.get("related_pdmr") and m_name:
                val = m_name.group(1).strip()
                # Don't re-capture the same name
                val = re.sub(r"\s+", " ", val)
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
                info["name"] = re.sub(r"\s+", " ", m.group(1).strip())
                break

    # For legal entities: enrich the display name with the related PDMR
    if info.get("related_pdmr"):
        pos = info.get("position", "")
        if any(
            k in pos.lower()
            for k in ("closely associated", "legal", "lähipiiri", "oikeushenkilö")
        ):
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
                txn["txn_date"] = _normalize_txn_date(m.group(1)) or m.group(1)

        if not txn.get("venue"):
            m = _RE["venue"].search(line)
            if m:
                txn["venue"] = m.group(1).strip()
            elif "outside a trading venue" in line.lower() or "kauppapaikka ei sovellu" in line.lower():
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
        if re.search(r"aggregated\s+transaction|yhdistetyt tiedot", line, re.I):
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
            m = re.match(r"^(?:Volume|Volyymi)\s*:\s*([\d\s,.]+)$", line, re.I)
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
    """Map transaction nature to BUY / SELL / OTHER (English + Finnish MAR wording)."""
    n = (nature or "").upper()
    if any(k in n for k in ("ACQUISITION", "HANKINTA", "PURCHASE", "SUBSCRIPTION", "MERKINTÄ")):
        return "BUY"
    if any(k in n for k in ("DISPOSAL", "LUOVUTUS", "SALE")):
        return "SELL"
    # Bare OSTO/MYYNTI after the multi-letter keywords so we don't false-positive.
    if re.search(r"\bOSTO\b", n) or n.strip() == "OSTO":
        return "BUY"
    if re.search(r"\bMYYNTI\b", n) or n.strip() == "MYYNTI":
        return "SELL"
    return "OTHER"


# ─── Data Loading ─────────────────────────────────────────────────────────────

_TODAY = datetime.now(timezone.utc).date()


def _fix_date(raw: str | None) -> pd.Timestamp | None:
    """Parse a date string, fixing YYYY-DD-MM typos (day/month swapped)."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return pd.NaT
    if isinstance(raw, pd.Timestamp):
        return pd.NaT if pd.isna(raw) else raw
    if not isinstance(raw, str):
        try:
            ts = pd.Timestamp(raw)
            return pd.NaT if pd.isna(ts) else ts
        except (ValueError, TypeError):
            return pd.NaT
    raw = raw.strip()

    # Finnish D.M.YYYY (e.g. 26.8.2026)
    m_fi = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$", raw)
    if m_fi:
        day, month, year = int(m_fi.group(1)), int(m_fi.group(2)), int(m_fi.group(3))
        try:
            return pd.Timestamp(datetime(year, month, day).date())
        except ValueError:
            return pd.NaT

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
        "version": CACHE_VERSION,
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
        if data.get("version") != CACHE_VERSION:
            return None, None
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


def _attach_listing_meta(txn: dict, item: dict) -> dict:
    """Stamp listing metadata onto a parsed transaction."""
    company = item.get("company", "Unknown")
    txn["source_url"] = item.get("messageUrl", "")
    txn["release_time"] = item.get("releaseTime", "")
    txn["source_company"] = company
    txn["disclosure_id"] = item.get("disclosureId", "")
    txn["headline"] = item.get("headline", "")
    txn["market"] = item.get("market", "")
    txn["language"] = item.get("language") or item.get("_query_lang") or ""
    # Listing company name is stable across EN/FI versions of the same issuer.
    if company and company != "Unknown":
        txn["issuer"] = company
    return txn


def _fetch_and_cache(days: int, existing_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """Fetch from Nasdaq, parse, save to cache, return DataFrame.

    Reuses already-parsed disclosure IDs from `existing_df` so refresh only
    downloads new announcements.
    """
    status = st.status(f"Fetching insider transactions (last {days} days)...", expanded=True)

    with status:
        st.write(
            f"Fetching announcements from {len(MARKETS)} markets "
            "(Helsinki Main Market + First North Finland, English and Finnish)..."
        )
        listings = fetch_listings(days)
        st.write(f"Found **{len(listings)}** unique announcements.")

        if not listings:
            status.update(label="No announcements found", state="error")
            return pd.DataFrame()

        have_ids: set[str] = set()
        if existing_df is not None and not existing_df.empty and "disclosure_id" in existing_df.columns:
            have_ids = set(existing_df["disclosure_id"].dropna().astype(str))

        to_fetch = [item for item in listings if str(item.get("disclosureId", "")) not in have_ids]
        reused = len(listings) - len(to_fetch)
        if reused:
            st.write(f"Reusing **{reused}** already-parsed announcements; fetching **{len(to_fetch)}** new.")

        all_txns: list[dict] = []
        errors = 0
        unparsed = 0

        if to_fetch:
            progress = st.progress(0, text="Parsing announcements...")
            for i, item in enumerate(to_fetch):
                company = item.get("company", "Unknown")
                msg_url = item.get("messageUrl", "")
                progress.progress(
                    (i + 1) / len(to_fetch),
                    text=f"Parsing {i + 1}/{len(to_fetch)}: {company}",
                )
                try:
                    r = _get(msg_url)
                    txns = parse_announcement(r.text)
                    if not txns:
                        unparsed += 1
                    for txn in txns:
                        all_txns.append(_attach_listing_meta(txn, item))
                except Exception as e:
                    errors += 1
                    st.warning(f"Failed to parse: {company} — {e}")
            progress.empty()

        if errors:
            st.write(f"Completed with **{errors}** fetch errors.")
        if unparsed:
            st.write(f"**{unparsed}** announcements produced no parseable trades.")

        new_df = pd.DataFrame(all_txns) if all_txns else pd.DataFrame()

        listing_ids = {str(item.get("disclosureId", "")) for item in listings}
        frames = []
        if existing_df is not None and not existing_df.empty and "disclosure_id" in existing_df.columns:
            keep = existing_df[existing_df["disclosure_id"].astype(str).isin(listing_ids)]
            if not keep.empty:
                frames.append(keep)
        if not new_df.empty:
            frames.append(new_df)

        if not frames:
            status.update(label="No transactions parsed", state="error")
            return pd.DataFrame()

        df = pd.concat(frames, ignore_index=True)
        subset = [c for c in ["disclosure_id", "txn_date", "name", "agg_volume", "nature", "venue"] if c in df.columns]
        if subset:
            df = df.drop_duplicates(subset=subset, keep="last")
        # Collapse EN/FI pairs of the same trade that slipped listing-level dedupe.
        if "language" in df.columns:
            df = df.sort_values("language", key=lambda s: s.ne("en"), kind="stable")
        content_subset = [c for c in ["issuer", "name", "txn_date", "agg_volume", "nature", "venue"] if c in df.columns]
        if content_subset:
            df = df.drop_duplicates(subset=content_subset, keep="first")
        df = _clean_dataframe(df)

        status.update(
            label=f"Loaded {len(df)} transactions from {len(listings)} announcements",
            state="complete",
        )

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


def _period_mask(data: pd.DataFrame, days: int) -> pd.Series:
    """Mask rows disclosed (preferred) or traded within the last `days` days."""
    now_utc = pd.Timestamp.now(tz="UTC")
    if "release_time" in data.columns and data["release_time"].notna().any():
        rt = data["release_time"]
        if getattr(rt.dtype, "tz", None) is None:
            cutoff = now_utc.tz_localize(None) - pd.Timedelta(days=days)
        else:
            cutoff = now_utc - pd.Timedelta(days=days)
        return rt >= cutoff
    cutoff = now_utc.tz_localize(None).normalize() - pd.Timedelta(days=days)
    if "txn_date" not in data.columns:
        return pd.Series(False, index=data.index)
    return data["txn_date"] >= cutoff


# ─── Dashboard ────────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Helsinki Insider Trading",
    page_icon="\U0001F4CA",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("Helsinki Insider Trading Dashboard")
st.caption(
    "Nasdaq Helsinki Main Market and First North Finland — Managers' Transactions (PDMR). "
    "Includes Finnish-only filings."
)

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
            st.session_state["df"] = _fetch_and_cache(refresh_days, existing_df=st.session_state.get("df"))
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
        st.session_state["df"] = _fetch_and_cache(refresh_days, existing_df=df)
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

    txn_type = st.radio("Transaction Type", ["All", "BUY", "SELL"], horizontal=True)
    hide_other = st.checkbox("Hide incentives / other (show only Buy & Sell)", value=True)
    min_value = st.number_input("Min Total Value (EUR)", min_value=0, value=0, step=1000)

# Apply filters
fdf = apply_filters(df, selected_companies, txn_type, min_value, hide_other, selected_markets)

if fdf.empty:
    st.info("No transactions match the current filters.")
    st.stop()

# ── Tabs ──────────────────────────────────────────────────────────────────────
tab1, tab2, tab3, tab4, tab5 = st.tabs(
    [
        "Recent Transactions",
        "Period Snapshot",
        "Trends",
        "Actionable Insights",
        "Company Analysis",
    ]
)

# Column rename map (shared across tabs)
col_rename = {
    "txn_date": "Traded",
    "release_time": "Disclosed",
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


def _fmt_date(val) -> str:
    if pd.isna(val):
        return ""
    ts = pd.Timestamp(val)
    if ts.tz is not None or ts.hour or ts.minute:
        return ts.strftime("%Y-%m-%d %H:%M")
    return ts.strftime("%Y-%m-%d")


_MONEY_COLS = {
    "Total Value (EUR)",
    "Buy Volume (EUR)",
    "Sell Volume (EUR)",
    "Buy (EUR)",
    "Sell (EUR)",
}
_TYPE_COLORS = {"BUY": "#00c853", "SELL": "#ff1744", "OTHER": "#9e9e9e"}


def _is_na(val) -> bool:
    if val is None:
        return True
    try:
        return bool(pd.isna(val))
    except (ValueError, TypeError):
        return False


def _table_cell(col: str, val) -> str:
    """Format one cell as HTML. Avoids pyarrow (blocked by Windows App Control)."""
    if _is_na(val):
        return ""

    if col in ("Traded", "Disclosed"):
        return html.escape(_fmt_date(val))
    if col in _MONEY_COLS:
        try:
            return f"{float(val):,.0f}"
        except (TypeError, ValueError):
            return html.escape(str(val))
    if col == "Net (EUR)":
        try:
            return f"{float(val):+,.0f}"
        except (TypeError, ValueError):
            return html.escape(str(val))
    if col == "Shares":
        try:
            return f"{float(val):,.0f}"
        except (TypeError, ValueError):
            return html.escape(str(val))
    if col in ("Avg Price (EUR)", "Avg Price"):
        try:
            return f"{float(val):,.4f}"
        except (TypeError, ValueError):
            return html.escape(str(val))
    if col == "Type":
        color = _TYPE_COLORS.get(str(val), "#9e9e9e")
        return f'<span style="color:{color};font-weight:700">{html.escape(str(val))}</span>'
    if col == "Signal":
        if val == "Strong Buy":
            return (
                '<span style="background:rgba(0,200,83,0.2);color:#00c853;'
                'padding:2px 8px;border-radius:4px">Strong Buy</span>'
            )
        if val == "Strong Sell":
            return (
                '<span style="background:rgba(255,23,68,0.2);color:#ff1744;'
                'padding:2px 8px;border-radius:4px">Strong Sell</span>'
            )
        return html.escape(str(val))
    if col == "Link" and val:
        href = html.escape(str(val), quote=True)
        return f'<a href="{href}" target="_blank" rel="noopener">View</a>'
    return html.escape(str(val))


def _show_table(data, *, height: int | None = None) -> None:
    """Render a DataFrame as HTML so Streamlit never imports pyarrow."""
    if data is None:
        st.caption("No rows.")
        return
    if hasattr(data, "data") and not isinstance(data, pd.DataFrame):
        data = data.data
    df = data if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    if df.empty:
        st.caption("No rows.")
        return

    cols = [str(c) for c in df.columns]
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    body_rows = []
    for rec in df.to_dict(orient="records"):
        tds = "".join(f"<td>{_table_cell(c, rec.get(c))}</td>" for c in cols)
        body_rows.append(f"<tr>{tds}</tr>")
    wrap = f"max-height:{height}px;overflow:auto;" if height else ""
    st.html(
        f"""<div style="{wrap}border:1px solid rgba(128,128,128,0.25);border-radius:8px;">
<table style="width:100%;border-collapse:collapse;font-size:13px;">
<thead style="position:sticky;top:0;background:var(--background-color, #1e1e1e);">
<tr>{head}</tr>
</thead>
<tbody>{"".join(body_rows)}</tbody>
</table>
</div>
<style>
table th, table td {{ padding:6px 10px; text-align:left; border-bottom:1px solid rgba(128,128,128,0.15); white-space:nowrap; }}
table th {{ font-weight:600; }}
</style>"""
    )


# ── Tab 1: Recent Transactions ────────────────────────────────────────────────
with tab1:
    st.subheader("Recent Insider Transactions")

    buys = fdf[fdf["txn_type"] == "BUY"] if "txn_type" in fdf.columns else fdf.iloc[0:0]
    sells = fdf[fdf["txn_type"] == "SELL"] if "txn_type" in fdf.columns else fdf.iloc[0:0]
    buy_total = buys["total_value"].sum() if not buys.empty else 0
    sell_total = sells["total_value"].sum() if not sells.empty else 0
    net_flow = buy_total - sell_total
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Transactions", len(fdf))
    m2.metric("Buy volume", f"{buy_total:,.0f} EUR")
    m3.metric("Sell volume", f"{sell_total:,.0f} EUR")
    if net_flow > 0:
        m4.metric("Net flow", f"{net_flow:+,.0f} EUR", delta="Net buying")
    elif net_flow < 0:
        m4.metric("Net flow", f"{net_flow:+,.0f} EUR", delta="Net selling")
    else:
        m4.metric("Net flow", f"{net_flow:+,.0f} EUR")

    display_cols = [
        "release_time",
        "txn_date",
        "issuer",
        "name",
        "position",
        "txn_type",
        "agg_volume",
        "agg_price",
        "total_value",
        "source_url",
    ]
    available_cols = [c for c in display_cols if c in fdf.columns]
    sort_col = "release_time" if "release_time" in fdf.columns else "txn_date"
    tdf = fdf[available_cols].copy()
    tdf = tdf.sort_values(sort_col, ascending=False, na_position="last")
    tdf = tdf.rename(columns=col_rename)

    _show_table(tdf, height=560)

    st.caption(f"Showing {len(tdf)} transactions · sorted by disclosure time")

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
            _show_table(top_buys)
        else:
            st.caption("No buys this period.")

    with c2:
        st.markdown("**Top Companies by Sell Volume**")
        if not sells.empty:
            top_sells = sells.groupby("issuer")["total_value"].sum().nlargest(5).reset_index()
            top_sells.columns = ["Company", "Sell Volume (EUR)"]
            _show_table(top_sells)
        else:
            st.caption("No sells this period.")

    st.divider()
    st.markdown("**Largest Single Transactions**")
    largest_cols = [c for c in ["txn_date", "issuer", "name", "txn_type", "agg_volume", "agg_price", "total_value"] if c in data.columns]
    largest = data.nlargest(5, "total_value")[largest_cols].copy()
    largest = largest.rename(columns=col_rename)
    _show_table(largest)


# ── Tab 2: Period Snapshot ────────────────────────────────────────────────────
with tab2:
    period_days = st.radio(
        "Period",
        [7, 30],
        format_func=lambda d: f"Last {d} days",
        horizontal=True,
        key="period_days",
    )
    st.subheader(f"Last {period_days} Days")
    st.caption("Window is based on disclosure time (when the market was told), not trade date.")
    mask = _period_mask(fdf, period_days)
    _render_insights(fdf[mask], f"the last {period_days} days")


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
            alert_cols = [
                c
                for c in [
                    "release_time",
                    "txn_date",
                    "issuer",
                    "name",
                    "position",
                    "txn_type",
                    "agg_volume",
                    "agg_price",
                    "total_value",
                    "source_url",
                ]
                if c in large.columns
            ]
            adf = large[alert_cols].head(20).rename(columns=col_rename)
            _show_table(adf)
            st.caption(f"{len(large)} transactions above {threshold:,.0f} EUR (showing top 20)")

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
            _show_table(active_count)

        with c2:
            st.markdown("**By Total Value**")
            active_val = trade_df.groupby("issuer")["total_value"].sum().reset_index()
            active_val.columns = ["Company", "Total Value (EUR)"]
            active_val = active_val.sort_values("Total Value (EUR)", ascending=False).head(10)
            _show_table(active_val)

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

        _show_table(ratio)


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
            _show_table(person_agg)

            # Full transaction table
            st.markdown("#### All Transactions")
            show_cols = [
                "release_time",
                "txn_date",
                "name",
                "position",
                "txn_type",
                "nature",
                "agg_volume",
                "agg_price",
                "total_value",
                "venue",
                "source_url",
            ]
            show_cols = [c for c in show_cols if c in cdf.columns]
            sort_col = "release_time" if "release_time" in cdf.columns else "txn_date"
            ctable = cdf[show_cols].sort_values(sort_col, ascending=False)
            ctable = ctable.rename(columns=col_rename)
            _show_table(ctable)
