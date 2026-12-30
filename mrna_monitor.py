#!/usr/bin/env python3
"""
Moderna (NASDAQ: MRNA) 1-Minute Ultra-Low-Latency Monitor & ntfy Push Agent
- Zero external dependencies (Python 3.10+ standard library only)
- Features:
  1. +10% surge sell-review alert (pre-market, regular, after-hours; vs prev close or 1h rolling)
     with (A) one-off catalyst vs (B) earnings/financial beat classification
  2. Breaking news & -8%~-10% drop urgent alert (intismeran, FDA, litigation/patent, partnerships)
  3. Daily 18:00 KST briefing with 4 sections + D-day countdown
  4. Instant mobile push via ntfy.sh (no Telegram/account required)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as XML_ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

RSS_FEEDS = [
    (
        "Google News (Moderna MRNA)",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("Moderna OR MRNA OR intismeran")
        + "&hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "FDA Press Announcements (via Google News)",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("site:fda.gov Moderna OR intismeran")
        + "&hl=en-US&gl=US&ceid=US:en",
    ),
]

# Classification keyword rules
EARNINGS_KEYWORDS = [
    r"\bearnings\b",
    r"\bquarterly results?\b",
    r"\bq[1-4]\s*20\d{2}\b",
    r"\brevenue\b",
    r"\boperating income\b",
    r"\boperating profit\b",
    r"\beps\b",
    r"\bguidance\b",
    r"\braises?\s+(?:full[- ]year\s+)?(?:outlook|guidance|forecast)\b",
    r"\bbeat(?:s|ing)?\s+(?:estimates|expectations|consensus|wall street)\b",
    r"\bearnings surprise\b",
    r"\bfinancial results?\b",
]

ONEOFF_KEYWORDS = [
    r"\bintismeran\b",
    r"\bmrna-?4157\b",
    r"\bv940\b",
    r"\bfda\b",
    r"\bapproval\b",
    r"\bapproved\b",
    r"\bbreakthrough\b",
    r"\bpriority review\b",
    r"\bfast track\b",
    r"\bphase\s*[123]\b",
    r"\bclinical\b",
    r"\btrial\b",
    r"\bpartnership\b",
    r"\bcollaboration\b",
    r"\bagreement\b",
    r"\basco\b",
    r"\besmo\b",
    r"\baacr\b",
]

BREAKING_CATEGORIES: dict[str, list[str]] = {
    "인티스메란 임상·학회": [
        r"\bintismeran\b",
        r"\bmrna-?4157\b",
        r"\bv940\b",
        r"\bmelanoma\b.*\bmoderna\b",
        r"\bcancer vaccine\b.*\bmoderna\b",
        r"\bmoderna\b.*\b(?:asco|esmo|aacr)\b",
    ],
    "FDA 규제 결정·일정": [
        r"\bfda\b",
        r"\bpdufa\b",
        r"\bbla\b",
        r"\bcrl\b",
        r"\bcomplete response\b",
        r"\brefusal to file\b",
        r"\badvisory committee\b",
        r"\bvrbpac\b",
        r"\bpriority review\b",
        r"\bbreakthrough therapy\b",
    ],
    "대규모 소송·특허 판결": [
        r"\blawsuit\b",
        r"\bpatent\b",
        r"\blitigation\b",
        r"\bverdict\b",
        r"\bruling\b",
        r"\bsettlement\b",
        r"\binjunction\b",
        r"\barbutus\b",
        r"\bgenevant\b",
        r"\bpfizer\b.*\bmoderna\b",
        r"\bbiontech\b.*\bmoderna\b",
    ],
    "파트너십·협업": [
        r"\bpartnership\b",
        r"\bcollaboration\b",
        r"\blicensing\b",
        r"\bmerck\b.*\bmoderna\b",
        r"\bmoderna\b.*\bmerck\b",
        r"\bstrategic agreement\b",
    ],
}

BRIEFING_SECTION_RULES: dict[str, list[str]] = {
    "pipeline": [
        r"\bintismeran\b", r"\bmrna-?4157\b", r"\bv940\b", r"\bpipeline\b",
        r"\bclinical\b", r"\bphase\s*[123]\b", r"\basco\b", r"\besmo\b",
        r"\baacr\b", r"\bvaccine\b", r"\bcmv\b", r"\brsv\b", r"\bflu\b",
    ],
    "regulatory": [
        r"\bfda\b", r"\bema\b", r"\bpdufa\b", r"\bapproval\b", r"\bregulatory\b",
        r"\bpricing\b", r"\bprice\b", r"\bmanufacturing\b", r"\bcost\b",
        r"\bcdc\b", r"\bacip\b",
    ],
    "financial": [
        r"\bearnings\b", r"\brevenue\b", r"\bguidance\b", r"\banalyst\b",
        r"\bupgrade\b", r"\bdowngrade\b", r"\bprice target\b", r"\bshort interest\b",
        r"\bwall street\b", r"\bstock\b", r"\bshares?\b", r"\bquarter\b",
    ],
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("mrna_monitor")


@dataclass
class QuoteSnapshot:
    price: float
    prev_close: float
    pct_vs_prev: float
    price_1h_ago: float | None
    pct_vs_1h: float | None
    session: str  # "프리마켓" | "정규장" | "애프터마켓" | "장외/마감"
    timestamp_utc: datetime


@dataclass
class NewsItem:
    uid: str
    title: str
    url: str
    source: str
    published_utc: datetime
    summary: str = ""


def http_get(url: str, timeout: int = 12) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def send_ntfy(
    topic: str,
    title: str,
    message: str,
    priority: str = "default",
    tags: list[str] | None = None,
    click_url: str | None = None,
    server: str = "https://ntfy.sh",
    token: str | None = None,
    dry_run: bool = False,
) -> bool:
    if dry_run:
        log.info("[DRY-RUN ntfy] priority=%s title=%s\n%s", priority, title, message)
        return True

    url = f"{server.rstrip('/')}/{urllib.parse.quote(topic, safe='')}"
    headers: dict[str, str] = {
        "Title": title.encode("utf-8").decode("latin-1", errors="ignore") or "MRNA Alert",
        "Priority": priority,
        "Content-Type": "text/plain; charset=utf-8",
    }
    # ntfy supports RFC 2047 or UTF-8 via JSON publish; using JSON endpoint avoids header encoding issues with Korean!
    payload: dict[str, Any] = {
        "topic": topic,
        "title": title,
        "message": message,
        "priority": {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}.get(priority, 3),
    }
    if tags:
        payload["tags"] = tags
    if click_url:
        payload["click"] = click_url

    req_headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": USER_AGENT,
    }
    if token:
        req_headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        server.rstrip("/"),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            ok = 200 <= resp.status < 300
            if ok:
                log.info("ntfy sent successfully: %s (priority=%s)", title, priority)
            else:
                log.warning("ntfy unexpected status %s for %s", resp.status, title)
            return ok
    except Exception as exc:
        log.error("Failed to send ntfy notification: %s (url=%s)", exc, url)
        return False


def detect_us_session(now_et: datetime) -> str:
    if now_et.weekday() >= 5:
        return "주말/장마감"
    mins = now_et.hour * 60 + now_et.minute
    if 4 * 60 <= mins < 9 * 60 + 30:
        return "프리마켓"
    if 9 * 60 + 30 <= mins < 16 * 60:
        return "정규장"
    if 16 * 60 <= mins < 20 * 60:
        return "애프터마켓"
    return "장외/마감"


CNBC_QUOTE_URL = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    "?symbols=MRNA&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json&events=1"
)

YAHOO_CHART_URLS = [
    "https://query2.finance.yahoo.com/v8/finance/chart/MRNA?interval=1m&range=1d&includePrePost=true",
    "https://query1.finance.yahoo.com/v8/finance/chart/MRNA?interval=1m&range=1d&includePrePost=true",
]


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(str(val).replace(",", "").replace("%", "").strip())
    except Exception:
        return None


def _compute_1h_change(
    latest_price: float, price_history: list[list[float]] | None
) -> tuple[float | None, float | None]:
    if price_history is None:
        return None, None
    now_ts = int(datetime.now(timezone.utc).timestamp())
    price_history.append([now_ts, latest_price])
    cutoff_ts = now_ts - 7200
    price_history[:] = [p for p in price_history if p[0] >= cutoff_ts]

    target_ts = now_ts - 3600
    candidates = [
        (abs(ts - target_ts), p)
        for ts, p in price_history
        if target_ts - 900 <= ts <= target_ts + 900
    ]
    if not candidates:
        return None, None
    candidates.sort(key=lambda x: x[0])
    price_1h_ago = float(candidates[0][1])
    if price_1h_ago <= 0:
        return None, None
    return price_1h_ago, ((latest_price - price_1h_ago) / price_1h_ago) * 100.0


def fetch_cnbc_quote(price_history: list[list[float]] | None = None) -> QuoteSnapshot | None:
    try:
        raw = http_get(CNBC_QUOTE_URL, timeout=10)
        data = json.loads(raw.decode("utf-8"))
        q = data["FormattedQuoteResult"]["FormattedQuote"][0]
    except Exception as exc:
        log.warning("CNBC quote fetch failed: %s", exc)
        return None

    status = str(q.get("curmktstatus") or "").upper()
    reg_last = _parse_float(q.get("last"))
    prev_close = _parse_float(q.get("previous_day_closing"))
    ext = q.get("ExtendedMktQuote") or {}
    ext_last = _parse_float(ext.get("last"))
    ext_type = str(ext.get("type") or status).upper()

    if status in ("PRE_MKT", "POST_MKT") and ext_last is not None:
        latest_price = ext_last
        session = "프리마켓" if ext_type == "PRE_MKT" else "애프터마켓"
        base_close = prev_close or reg_last
    else:
        latest_price = reg_last
        session = "정규장" if status == "REG_MKT" else detect_us_session(datetime.now(ET))
        base_close = prev_close

    if latest_price is None or base_close is None or base_close <= 0:
        return None

    pct_vs_prev = ((latest_price - base_close) / base_close) * 100.0
    price_1h_ago, pct_vs_1h = _compute_1h_change(latest_price, price_history)

    return QuoteSnapshot(
        price=latest_price,
        prev_close=base_close,
        pct_vs_prev=pct_vs_prev,
        price_1h_ago=price_1h_ago,
        pct_vs_1h=pct_vs_1h,
        session=session,
        timestamp_utc=datetime.now(timezone.utc),
    )


def fetch_finnhub_quote(api_key: str, price_history: list[list[float]]) -> QuoteSnapshot | None:
    url = f"https://finnhub.io/api/v1/quote?symbol=MRNA&token={urllib.parse.quote(api_key)}"
    try:
        raw = http_get(url, timeout=10)
        data = json.loads(raw.decode("utf-8"))
        latest_price = float(data.get("c") or 0)
        prev_close = float(data.get("pc") or 0)
        if latest_price <= 0 or prev_close <= 0:
            return None
    except Exception as exc:
        log.warning("Finnhub quote fetch failed: %s", exc)
        return None

    now_utc = datetime.now(timezone.utc)
    pct_vs_prev = ((latest_price - prev_close) / prev_close) * 100.0
    price_1h_ago, pct_vs_1h = _compute_1h_change(latest_price, price_history)

    return QuoteSnapshot(
        price=latest_price,
        prev_close=prev_close,
        pct_vs_prev=pct_vs_prev,
        price_1h_ago=price_1h_ago,
        pct_vs_1h=pct_vs_1h,
        session=detect_us_session(now_utc.astimezone(ET)),
        timestamp_utc=now_utc,
    )


def fetch_mrna_quote(finnhub_key: str | None = None, price_history: list[list[float]] | None = None) -> QuoteSnapshot | None:
    if finnhub_key:
        snap = fetch_finnhub_quote(finnhub_key, price_history if price_history is not None else [])
        if snap is not None:
            return snap

    # Primary keyless real-time source (includes pre-market & after-hours, no 429)
    snap = fetch_cnbc_quote(price_history=price_history)
    if snap is not None:
        return snap

    result = None
    meta = None
    for chart_url in YAHOO_CHART_URLS:
        try:
            raw = http_get(chart_url, timeout=10)
            data = json.loads(raw.decode("utf-8"))
            result = data["chart"]["result"][0]
            meta = result["meta"]
            break
        except Exception as exc:
            log.warning("Yahoo quote fetch failed (%s): %s", chart_url.split("/")[2], exc)

    if result is None or meta is None:
        return None

    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    if not prev_close:
        return None
    prev_close = float(prev_close)

    timestamps: list[int] = result.get("timestamp") or []
    quotes = (result.get("indicators", {}).get("quote") or [{}])[0]
    closes: list[float | None] = quotes.get("close") or []

    points: list[tuple[int, float]] = [
        (ts, float(c)) for ts, c in zip(timestamps, closes) if c is not None
    ]

    now_utc = datetime.now(timezone.utc)
    session = detect_us_session(now_utc.astimezone(ET))

    latest_price = None
    if points:
        latest_ts, latest_bar_price = points[-1]
        latest_price = latest_bar_price
        latest_dt = datetime.fromtimestamp(latest_ts, tz=timezone.utc)
    else:
        latest_dt = now_utc

    if latest_price is None:
        for key in ("postMarketPrice", "preMarketPrice", "regularMarketPrice"):
            if meta.get(key) is not None:
                latest_price = float(meta[key])
                break

    if latest_price is None:
        return None

    pct_vs_prev = ((latest_price - prev_close) / prev_close) * 100.0

    price_1h_ago = None
    pct_vs_1h = None
    if points:
        target_ts = points[-1][0] - 3600
        candidates = [
            (abs(ts - target_ts), p)
            for ts, p in points
            if target_ts - 900 <= ts <= target_ts + 900
        ]
        if candidates:
            candidates.sort(key=lambda x: x[0])
            price_1h_ago = candidates[0][1]
            if price_1h_ago > 0:
                pct_vs_1h = ((latest_price - price_1h_ago) / price_1h_ago) * 100.0

    return QuoteSnapshot(
        price=latest_price,
        prev_close=prev_close,
        pct_vs_prev=pct_vs_prev,
        price_1h_ago=price_1h_ago,
        pct_vs_1h=pct_vs_1h,
        session=session,
        timestamp_utc=latest_dt,
    )


def clean_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_rss_date(date_str: str | None) -> datetime:
    if not date_str:
        return datetime.now(timezone.utc)
    try:
        dt = parsedate_to_datetime(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def fetch_news_feeds(max_age_hours: int = 24) -> list[NewsItem]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    items: list[NewsItem] = []
    seen_urls: set[str] = set()

    for idx, (feed_name, feed_url) in enumerate(RSS_FEEDS):
        if idx > 0:
            time.sleep(1.0)
        try:
            raw = http_get(feed_url, timeout=12)
            root = XML_ET.fromstring(raw)
        except Exception as exc:
            log.warning("RSS fetch failed (%s): %s", feed_name, exc)
            continue

        for elem in root.findall(".//item"):
            title = clean_html(elem.findtext("title") or "")
            link = (elem.findtext("link") or "").strip()
            pub_dt = parse_rss_date(elem.findtext("pubDate"))
            desc = clean_html(elem.findtext("description") or "")

            if not title or not link:
                continue
            if pub_dt < cutoff:
                continue

            # For general FDA feed, require Moderna/MRNA/intismeran relevance
            if "FDA Press" in feed_name:
                combined = f"{title} {desc}".lower()
                if not any(k in combined for k in ("moderna", "mrna-4157", "intismeran", "spikevax", "mresvia")):
                    continue

            if link in seen_urls:
                continue
            seen_urls.add(link)

            uid = hashlib.sha256(f"{title.lower()}|{link}".encode("utf-8")).hexdigest()[:16]
            items.append(
                NewsItem(
                    uid=uid,
                    title=title,
                    url=link,
                    source=feed_name,
                    published_utc=pub_dt,
                    summary=desc[:280],
                )
            )

    items.sort(key=lambda x: x.published_utc, reverse=True)
    return items


def matches_any(text: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if re.search(pat, text, flags=re.IGNORECASE):
            return True
    return False


def classify_surge_catalyst(recent_news: list[NewsItem]) -> tuple[str, NewsItem | None]:
    """
    Returns ("B", news_item) for earnings/financial beat,
    or ("A", news_item) for one-off catalyst.
    """
    now = datetime.now(timezone.utc)
    fresh = [n for n in recent_news if (now - n.published_utc) <= timedelta(hours=6)]
    pool = fresh or recent_news[:5]

    for item in pool:
        text = f"{item.title} {item.summary}"
        if matches_any(text, EARNINGS_KEYWORDS):
            return "B", item
    for item in pool:
        text = f"{item.title} {item.summary}"
        if matches_any(text, ONEOFF_KEYWORDS):
            return "A", item
    return "A", (pool[0] if pool else None)


def optional_gemini_summarize(prompt: str) -> str | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.0-flash:generateContent?key={urllib.parse.quote(api_key)}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 400},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as exc:
        log.debug("Gemini summarize fallback triggered: %s", exc)
        return None


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "seen_news": [],
        "last_surge_alert_ts": 0,
        "last_surge_pct": 0.0,
        "last_drop_alert_ts": 0,
        "last_drop_pct": 0.0,
        "last_briefing_date": "",
        "initialized": False,
    }


def save_state(path: Path, state: dict[str, Any]) -> None:
    # Keep seen_news bounded
    state["seen_news"] = state.get("seen_news", [])[-1000:]
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def kst_date_header(dt: datetime | None = None) -> str:
    now_kst = (dt or datetime.now(timezone.utc)).astimezone(KST)
    return f"{now_kst.year}년 {now_kst.month}월 {now_kst.day}일"


def build_briefing_message(
    quote: QuoteSnapshot | None,
    news_24h: list[NewsItem],
    upcoming_events: list[dict[str, str]],
) -> tuple[str, str]:
    header = f"[{kst_date_header()} MRNA 일일 브리핑]"
    quote_line = (
        f"전일 종가 ${quote.prev_close:.2f} / 현재가 ${quote.price:.2f} "
        f"({quote.pct_vs_prev:+.2f}%, {quote.session})"
        if quote
        else "주가 조회 불가"
    )

    if not news_24h:
        body = f"{header}\n특이사항 없음\n• {quote_line}"
        return header, body

    buckets: dict[str, list[NewsItem]] = {"pipeline": [], "regulatory": [], "financial": []}
    for item in news_24h:
        text = f"{item.title} {item.summary}"
        for key, patterns in BRIEFING_SECTION_RULES.items():
            if matches_any(text, patterns) and len(buckets[key]) < 3:
                buckets[key].append(item)

    today_kst = datetime.now(KST).date()
    dday_lines: list[str] = []
    for ev in upcoming_events:
        try:
            ev_date = datetime.strptime(ev["date"], "%Y-%m-%d").date()
            diff = (ev_date - today_kst).days
            if diff >= 0:
                tag = "D-DAY" if diff == 0 else f"D-{diff}"
                dday_lines.append(f"  - {tag} ({ev['date']}): {ev['title']}")
        except Exception:
            continue

    def fmt_items(items: list[NewsItem]) -> str:
        if not items:
            return "  - 지난 24시간 특이사항 없음"
        return "\n".join(f"  - {i.title}\n    {i.url}" for i in items)

    lines = [
        header,
        "",
        "(1) 인티스메란 및 주요 파이프라인/학회 일정",
        fmt_items(buckets["pipeline"]),
        "",
        "(2) FDA·규제 및 약가/제조원가 이슈",
        fmt_items(buckets["regulatory"]),
        "",
        "(3) 실적·가이던스·월가 투자의견 및 주가 흐름",
        f"  - 주가: {quote_line}",
        fmt_items(buckets["financial"]),
        "",
        "(4) 다가오는 핵심 이벤트 D-day",
        "\n".join(dday_lines) if dday_lines else "  - 등록된 예정 이벤트 없음 (config.json에서 관리)",
    ]
    return header, "\n".join(lines)


def run_cycle(
    topic: str,
    state: dict[str, Any],
    upcoming_events: list[dict[str, str]],
    ntfy_server: str,
    ntfy_token: str | None,
    finnhub_key: str | None = None,
    dry_run: bool = False,
) -> None:
    now_ts = int(time.time())
    price_history = state.setdefault("price_history", [])
    quote = fetch_mrna_quote(finnhub_key=finnhub_key, price_history=price_history)
    news_items = fetch_news_feeds(max_age_hours=24)

    # First run: seed existing news IDs so we don't spam historical articles on startup
    if not state.get("initialized"):
        state["seen_news"] = [n.uid for n in news_items]
        state["initialized"] = True
        log.info("Initialized state with %d existing news items.", len(news_items))

    # ------------------------------------------------------------------
    # 1. +10% 이상 급등 시 '매도 검토' 긴급 알림
    # ------------------------------------------------------------------
    if quote is not None:
        surge_by_prev = quote.pct_vs_prev >= 10.0
        surge_by_1h = (quote.pct_vs_1h is not None) and (quote.pct_vs_1h >= 10.0)
        trigger_pct = max(quote.pct_vs_prev, quote.pct_vs_1h or -999.0)

        if surge_by_prev or surge_by_1h:
            cooldown_passed = (now_ts - state.get("last_surge_alert_ts", 0)) >= 1800
            stepped_up = trigger_pct >= (state.get("last_surge_pct", 0.0) + 5.0)
            if cooldown_passed or stepped_up:
                cat, catalyst_item = classify_surge_catalyst(news_items)
                move_detail = f"전일 대비 {quote.pct_vs_prev:+.2f}%"
                if quote.pct_vs_1h is not None:
                    move_detail += f" / 1시간 대비 {quote.pct_vs_1h:+.2f}%"

                cause_text = (
                    f"{catalyst_item.title}\n원문: {catalyst_item.url}"
                    if catalyst_item
                    else "실시간 뉴스 매칭 중 (야후 파이낸스/구글 뉴스 확인 필요)"
                )
                click_url = catalyst_item.url if catalyst_item else "https://finance.yahoo.com/quote/MRNA"

                if cat == "A":
                    title = "[🚨 MRNA 급등 매도 검토]"
                    body = (
                        f"{title}\n"
                        f"• 현재가: ${quote.price:.2f} ({quote.session}, {move_detail})\n"
                        f"• 분류: (A) 단발성 호재 급등\n"
                        f"• 원인: {cause_text}\n\n"
                        "단발성 호재 급등은 이후 되돌림이 잦았다. "
                        "감정적으로 버티지 말고 지금 일부 또는 전량 매도할지 즉시 검토하라."
                    )
                    send_ntfy(
                        topic, title, body,
                        priority="urgent", tags=["rotating_light", "warning"],
                        click_url=click_url, server=ntfy_server, token=ntfy_token, dry_run=dry_run,
                    )
                else:
                    title = "[📈 MRNA 실적 급등 알림]"
                    body = (
                        f"{title}\n"
                        f"• 현재가: ${quote.price:.2f} ({quote.session}, {move_detail})\n"
                        f"• 분류: (B) 실적·재무 호재 급등\n"
                        f"• 원인: {cause_text}\n\n"
                        "연속 상승 가능성이 있는 실적 호재이므로 성급히 매도하지 말고 "
                        "추세와 수치를 함께 확인하라."
                    )
                    send_ntfy(
                        topic, title, body,
                        priority="high", tags=["chart_with_upwards_trend"],
                        click_url=click_url, server=ntfy_server, token=ntfy_token, dry_run=dry_run,
                    )

                state["last_surge_alert_ts"] = now_ts
                state["last_surge_pct"] = trigger_pct

        # ------------------------------------------------------------------
        # 2-A. 주가 8~10% 이상 급락 긴급 알림
        # ------------------------------------------------------------------
        drop_by_prev = quote.pct_vs_prev <= -8.0
        drop_by_1h = (quote.pct_vs_1h is not None) and (quote.pct_vs_1h <= -8.0)
        worst_drop = min(quote.pct_vs_prev, quote.pct_vs_1h or 999.0)

        if drop_by_prev or drop_by_1h:
            cooldown_passed = (now_ts - state.get("last_drop_alert_ts", 0)) >= 1800
            stepped_down = worst_drop <= (state.get("last_drop_pct", 0.0) - 4.0)
            if cooldown_passed or stepped_down:
                latest_item = news_items[0] if news_items else None
                header = f"[{kst_date_header()} MRNA 긴급 속보]"
                move_detail = f"전일 대비 {quote.pct_vs_prev:+.2f}%"
                if quote.pct_vs_1h is not None:
                    move_detail += f" / 1시간 대비 {quote.pct_vs_1h:+.2f}%"
                body = (
                    f"{header}\n"
                    f"(1) 핵심 사실·수치: MRNA 주가 급락 감지 — 현재가 ${quote.price:.2f} ({quote.session}, {move_detail}). "
                    f"최근 헤드라인: {latest_item.title if latest_item else '확인 중'}\n"
                    "(2) 주가·상용화에 미치는 영향: 단기 급락에 따른 변동성 확대. 임상·규제·소송 등 악재 원문 여부를 즉시 확인 필요.\n"
                    f"(3) 원문 출처: {latest_item.url if latest_item else 'https://finance.yahoo.com/quote/MRNA'}"
                )
                send_ntfy(
                    topic, header, body,
                    priority="urgent", tags=["rotating_light", "chart_with_downwards_trend"],
                    click_url=(latest_item.url if latest_item else "https://finance.yahoo.com/quote/MRNA"),
                    server=ntfy_server, token=ntfy_token, dry_run=dry_run,
                )
                state["last_drop_alert_ts"] = now_ts
                state["last_drop_pct"] = worst_drop

    # ------------------------------------------------------------------
    # 2-B. 중대 속보 긴급 알림 (인티스메란/FDA/소송·특허/파트너십)
    # ------------------------------------------------------------------
    seen_set = set(state.get("seen_news", []))
    for item in news_items:
        if item.uid in seen_set:
            continue
        state.setdefault("seen_news", []).append(item.uid)
        seen_set.add(item.uid)

        text = f"{item.title} {item.summary}"
        matched_cats = [
            cat_name for cat_name, pats in BREAKING_CATEGORIES.items() if matches_any(text, pats)
        ]
        if not matched_cats:
            continue

        header = f"[{kst_date_header()} MRNA 긴급 속보]"
        ai_summary = optional_gemini_summarize(
            "아래 모더나(MRNA) 속보 기사를 한국어로 아주 짧고 객관적으로 요약해줘.\n"
            "형식:\n"
            "(1) 핵심 사실·수치: ...\n"
            "(2) 주가·상용화에 미치는 영향: ...\n\n"
            f"카테고리: {', '.join(matched_cats)}\n"
            f"제목: {item.title}\n"
            f"요약: {item.summary}"
        )
        if ai_summary:
            body = f"{header}\n{ai_summary}\n(3) 원문 출처: {item.url}"
        else:
            body = (
                f"{header}\n"
                f"(1) 핵심 사실·수치: [{', '.join(matched_cats)}] {item.title}\n"
                f"(2) 주가·상용화에 미치는 영향: 모더나 핵심 파이프라인·규제·소송·파트너십 관련 속보로 단기 변동성 및 상용화 일정에 영향 가능.\n"
                f"(3) 원문 출처: {item.url}"
            )
        send_ntfy(
            topic, header, body,
            priority="urgent", tags=["rotating_light", "loudspeaker"],
            click_url=item.url, server=ntfy_server, token=ntfy_token, dry_run=dry_run,
        )

    # ------------------------------------------------------------------
    # 3. 매일 오후 6시(KST) 정기 일일 브리핑 (1일 1회 발송)
    # ------------------------------------------------------------------
    now_kst = datetime.now(KST)
    today_str = now_kst.strftime("%Y-%m-%d")
    if (
        now_kst.hour == 18
        and 0 <= now_kst.minute <= 25
        and state.get("last_briefing_date") != today_str
    ):
        title, body = build_briefing_message(quote, news_items, upcoming_events)
        if send_ntfy(
            topic, title, body,
            priority="default", tags=["newspaper"],
            click_url="https://finance.yahoo.com/quote/MRNA",
            server=ntfy_server, token=ntfy_token, dry_run=dry_run,
        ):
            state["last_briefing_date"] = today_str

    if quote:
        log.info(
            "MRNA $%.2f (전일 대비 %+.2f%%, 1h %s, %s) | news_24h=%d",
            quote.price,
            quote.pct_vs_prev,
            f"{quote.pct_vs_1h:+.2f}%" if quote.pct_vs_1h is not None else "N/A",
            quote.session,
            len(news_items),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="MRNA 1-Minute Real-Time Monitor + ntfy Agent")
    parser.add_argument("--topic", default=os.environ.get("NTFY_TOPIC", ""), help="ntfy topic name")
    parser.add_argument("--server", default=os.environ.get("NTFY_SERVER", "https://ntfy.sh"), help="ntfy server URL")
    parser.add_argument("--token", default=os.environ.get("NTFY_TOKEN", ""), help="Optional ntfy access token")
    parser.add_argument("--interval", type=int, default=60, help="Polling interval in seconds (default: 60)")
    parser.add_argument("--config", default="config.json", help="Path to config.json (optional)")
    parser.add_argument("--state", default="state.json", help="Path to state.json")
    parser.add_argument("--test-ntfy", action="store_true", help="Send a test push to ntfy and exit")
    parser.add_argument("--briefing-now", action="store_true", help="Send daily briefing immediately and exit")
    parser.add_argument("--once", action="store_true", help="Run a single check cycle and exit")
    parser.add_argument("--dry-run", action="store_true", help="Print notifications instead of sending")
    args = parser.parse_args()

    cfg: dict[str, Any] = {}
    cfg_path = Path(args.config)
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    topic = args.topic or cfg.get("ntfy_topic", "")
    server = args.server or cfg.get("ntfy_server", "https://ntfy.sh")
    token = args.token or cfg.get("ntfy_token") or None
    finnhub_key = os.environ.get("FINNHUB_API_KEY", "").strip() or cfg.get("finnhub_api_key") or None
    upcoming_events = cfg.get("upcoming_events", [])

    if not topic and not args.dry_run:
        print("오류: --topic 또는 환경변수 NTFY_TOPIC 또는 config.json의 ntfy_topic을 지정해 주세요.", file=sys.stderr)
        sys.exit(1)

    if args.test_ntfy:
        ok = send_ntfy(
            topic,
            "[MRNA 모니터링 테스트]",
            "ntfy 휴대폰 푸시 연동이 정상적으로 완료되었습니다!\n"
            "• +10% 급등 매도 검토 / 중대 속보·급락 / 매일 18시 일일 브리핑 수신 준비 완료.",
            priority="high",
            tags=["white_check_mark"],
            click_url="https://finance.yahoo.com/quote/MRNA",
            server=server,
            token=token,
            dry_run=args.dry_run,
        )
        sys.exit(0 if ok else 1)

    if args.briefing_now:
        quote = fetch_mrna_quote(finnhub_key=finnhub_key)
        news_24h = fetch_news_feeds(max_age_hours=24)
        title, body = build_briefing_message(quote, news_24h, upcoming_events)
        ok = send_ntfy(
            topic, title, body,
            priority="default", tags=["newspaper"],
            click_url="https://finance.yahoo.com/quote/MRNA",
            server=server, token=token, dry_run=args.dry_run,
        )
        sys.exit(0 if ok else 1)

    state_path = Path(args.state)
    state = load_state(state_path)

    log.info("Starting MRNA monitor (topic=%s, interval=%ds)", "***" if topic else "DRY-RUN", args.interval)
    while True:
        try:
            run_cycle(topic, state, upcoming_events, server, token, finnhub_key=finnhub_key, dry_run=args.dry_run)
            save_state(state_path, state)
        except KeyboardInterrupt:
            log.info("Stopped by user.")
            break
        except Exception as exc:
            log.exception("Unexpected error in monitor loop: %s", exc)

        if args.once:
            break
        time.sleep(max(15, args.interval))


if __name__ == "__main__":
    main()
