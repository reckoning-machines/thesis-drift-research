"""Relevant, attributed Google News RSS evidence for the position book."""

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain(raw: str) -> str:
    parser = _Text()
    parser.feed(html.unescape(raw or ""))
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def _match(text: str, universe_row: dict) -> str | None:
    ticker = universe_row.ticker
    for alias in universe_row.aliases:
        alias = alias.strip()
        if alias and re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text, re.I):
            return alias
    forms = (rf"\${re.escape(ticker)}\b", rf"\((?:NASDAQ|NYSE):\s*{re.escape(ticker)}\)")
    for form in forms:
        match = re.search(form, text, re.I)
        if match:
            return match.group()
    if not universe_row.ambiguous_ticker:
        match = re.search(r"(?<!\w)" + re.escape(ticker) + r"(?!\w)", text)
        if match:
            return match.group()
    return None


def _parse(xml_bytes: bytes, now: datetime) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    candidates = []
    for item in root.findall("./channel/item"):
        published_raw = item.findtext("pubDate")
        try:
            published = parsedate_to_datetime(published_raw).astimezone(timezone.utc)
        except (TypeError, ValueError, IndexError):
            published = None
        title = _plain(item.findtext("title") or "")
        source = item.find("source")
        publisher = source.text.strip() if source is not None and source.text else None
        if publisher and title.endswith(" - " + publisher):
            title = title[:-(len(publisher) + 3)]
        source_url = source.get("url", "") if source is not None else ""
        domain = urlparse(source_url).hostname
        url = item.findtext("link") or ""
        excerpt = _plain(item.findtext("description") or "")
        candidates.append({"title": title, "publisher": publisher, "publisher_domain": domain,
                           "url": url, "url_kind": "google_news_redirect" if
                           urlparse(url).hostname in ("news.google.com", "www.news.google.com") else "publisher",
                           "published_at": published.isoformat() if published else None,
                           "retrieved_at": now.isoformat(), "excerpt": excerpt})
    return candidates


def fetch_news(positions, universe, now: datetime | None = None, *, opener=None) -> dict[str, dict]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    opener = opener or urlopen
    feeds = {}
    candidates_by_ticker = {}
    for position in positions:
        ticker = position["ticker"]
        alias = universe[ticker].aliases[0].strip()
        query = f'"{alias}" when:7d'
        url = "https://news.google.com/rss/search?q=" + quote(query) + "&hl=en-US&gl=US&ceid=US:en"
        feed = {"ticker": ticker, "status": "ok", "provider": "google_news_rss",
                "query": query, "retrieved_at": now.isoformat(), "fetched_count": 0,
                "dropped_irrelevant": 0, "items": [], "error": None}
        try:
            with opener(Request(url, headers={"User-Agent": "Mozilla/5.0 ThesisDrift/1.0"}), timeout=15) as response:
                parsed = _parse(response.read(), now)
            feed["fetched_count"] = len(parsed)
            candidates_by_ticker[ticker] = parsed
        except (OSError, ET.ParseError, ValueError, TypeError) as exc:
            feed["status"] = "failed"
            feed["error"] = f"{type(exc).__name__}: {exc}"[:240]
        feeds[ticker] = feed
    for ticker, feed in feeds.items():
        if feed["status"] == "failed":
            continue
        row = universe[ticker]
        unique = {}
        for candidate in candidates_by_ticker.get(ticker, []):
            published_raw = candidate["published_at"]
            if published_raw is None:
                feed["dropped_irrelevant"] += 1
                continue
            published = datetime.fromisoformat(published_raw)
            if not now - timedelta(days=7) <= published <= now + timedelta(hours=1):
                feed["dropped_irrelevant"] += 1
                continue
            found = None
            field = None
            for name in ("title", "excerpt"):
                found = _match(candidate[name], row)
                if found:
                    field = name
                    break
            if not found:
                feed["dropped_irrelevant"] += 1
                continue
            normalized = re.sub(r"[^a-z0-9]+", " ", candidate["title"].lower()).strip()
            dedupe = normalized + "|" + (candidate["publisher_domain"] or
                                         (candidate["publisher"] or "unknown").lower())
            news_id = ticker + "-" + hashlib.sha1(dedupe.encode()).hexdigest()[:10]
            unique[dedupe] = {"id": news_id, "ticker": ticker, **candidate,
                              "dedupe_key": dedupe, "relevance": {"matched": found, "field": field}}
        feed["items"] = sorted(unique.values(), key=lambda x: x["published_at"], reverse=True)[:20]
    return feeds
