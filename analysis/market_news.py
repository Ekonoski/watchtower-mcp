"""Rolling market-wide headline index. Networking stays off the trade stream."""
import asyncio
from html import unescape
import re
import time
from uuid import uuid4
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

from analysis.scanner_news import article

TECH_FEED = "https://rss.investorbrandnetwork.com/tmw/feed/"
RSS_FEEDS = {"TechMediaWire": TECH_FEED,
             "GlobeNewswire": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
             "PR Newswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
             "TMX Newsfile": "https://feeds.newsfilecorp.com/global/Last25Stories"}
SOURCES = (*RSS_FEEDS, "FMP stock", "FMP releases")
EXCHANGE_SYMBOL = re.compile(r'\b(?i:NASDAQ(?:\s+(?:CM|GM|GS))?|NYSE(?:\s+(?:American|Arca))?|AMEX|OTCQ[XB])\s*:\s*([A-Z][A-Z0-9.\-]{0,12})\b')


def publisher_items(source):
    response = requests.get(RSS_FEEDS[source], timeout=10)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    if root.find("channel") is None:
        raise ValueError("Publisher returned an invalid RSS feed")
    for item in root.findall("./channel/item"):
        title = item.findtext("title") or ""
        summary = re.sub(r'<[^>]+>', ' ', unescape(item.findtext("description") or ""))
        symbols = dict.fromkeys(EXCHANGE_SYMBOL.findall(title+" "+summary))
        for symbol in symbols or (None,):
            yield dict(symbol=symbol, title=title, rss_date=item.findtext("pubDate"),
                       url=item.findtext("link"), publisher=source)


class MarketNews:
    def __init__(self, provider):
        self.provider = provider
        self.items = {}
        self.health = {}
        self.last_success = {}
        self.initialized_sources = set()
        self.revision = 0
        self.article_version = uuid4().hex

    def fetch(self, source, since):
        rows = []
        if source in RSS_FEEDS:
            pages = [list(publisher_items(source))]
        else:
            endpoint = "stock-latest" if source == "FMP stock" else "press-releases-latest"
            pages = (self.provider.get(f"https://financialmodelingprep.com/stable/news/{endpoint}?limit=100&page={page}", "fmp")
                     for page in range(10))
        invalid = 0
        for page in pages:
            if not isinstance(page, list):
                raise ValueError("Invalid market news response")
            received = time.time()
            oldest = received
            for raw in page:
                try:
                    symbol = raw.get("symbol")
                    if source in RSS_FEEDS:
                        raw = {**raw, "publishedDate":parsedate_to_datetime(raw["rss_date"]).isoformat()}
                    kind = "press_release" if source in ("FMP releases","PR Newswire","TMX Newsfile","GlobeNewswire") else "article"
                    item = article(raw, source, kind, symbol, received)
                    oldest = min(oldest, item["published_at"])
                    # A newly indexed release may have an old publication timestamp.
                    # Use the overlap for pagination only; keep every returned 24h item.
                    if item["published_at"] >= received-86400:
                        rows.append({**item, "ticker":symbol})
                except (ValueError, TypeError, AttributeError, KeyError):
                    invalid += 1
            if oldest <= since or len(page) < 100 or source in RSS_FEEDS:
                return rows, invalid, False
        return rows, invalid, True

    async def poll(self, source):
        while True:
            now = time.time()
            delay = 15 if source in RSS_FEEDS else 30
            since = max(now-86400, self.last_success.get(source, 0)-900)
            added = False
            try:
                rows, invalid, capped = await asyncio.to_thread(self.fetch, source, since)
                for row in rows:
                    key = (source,row["ticker"],row["url"],row["headline"],row["published_at"])
                    if key not in self.items:
                        row['initial_load'] = source not in self.initialized_sources
                        self.items[key] = row
                        added = True
                self.initialized_sources.add(source)
                if not capped:
                    self.last_success[source] = now
                self.health[source] = dict(checked_at=time.time(), invalid=invalid, capped=capped)
            except Exception as exc:
                self.health[source] = dict(checked_at=time.time(), error=str(exc))
                if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code in (403, 429):
                    delay = 300
            previous_count = len(self.items)
            self.items = {k:v for k,v in self.items.items() if v["published_at"] >= now-86400}
            if added or len(self.items) != previous_count:
                self.revision = time.time()
                self.article_version = uuid4().hex
            await asyncio.sleep(delay)

    async def run(self):
        await asyncio.gather(*(self.poll(source) for source in SOURCES))

    def reading(self, ticker=None, *, known_articles=None):
        status = {"revision": self.revision, "sources": {s:self.health.get(s, {}) for s in SOURCES}}
        if ticker is None:
            status["article_version"] = self.article_version
            if known_articles == self.article_version:
                return {**status, "unchanged": True}
        rows = sorted((r for r in self.items.values() if ticker is None or r["ticker"] == ticker),
                      key=lambda r:r["published_at"], reverse=True)
        return {**status, "articles": rows}
