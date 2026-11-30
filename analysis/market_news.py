"""Rolling market-wide headline index. Networking stays off the trade stream."""
import asyncio
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

from analysis.scanner_news import article

TECH_FEED = "https://rss.investorbrandnetwork.com/tmw/feed/"
SOURCES = ("TechMediaWire", "FMP stock", "FMP releases")


def tech_items():
    response = requests.get(TECH_FEED, timeout=10)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    if root.find("channel") is None:
        raise ValueError("Publisher returned an invalid RSS feed")
    for item in root.findall("./channel/item"):
        title = item.findtext("title") or ""
        symbols = re.findall(r"\((?:NASDAQ|NYSE(?: American)?|AMEX|OTCQ[XB]):\s*([A-Z0-9.\-]+)\)", title, re.I)
        yield dict(symbol=symbols[0].upper() if symbols else None, title=title,
                   publishedDate=parsedate_to_datetime(item.findtext("pubDate")).isoformat(),
                   url=item.findtext("link"), publisher="TechMediaWire")


class MarketNews:
    def __init__(self, provider):
        self.provider = provider
        self.items = {}
        self.health = {}
        self.last_success = {}

    def fetch(self, source, since):
        rows = []
        if source == "TechMediaWire":
            pages = [list(tech_items())]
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
                    item = article(raw, source, "press_release" if source == "FMP releases" else "article", symbol, received)
                    oldest = min(oldest, item["published_at"])
                    if item["published_at"] >= since:
                        rows.append({**item, "ticker":symbol})
                except (ValueError, TypeError, AttributeError, KeyError):
                    invalid += 1
            if oldest <= since or len(page) < 100 or source == "TechMediaWire":
                return rows, invalid, False
        return rows, invalid, True

    async def poll(self, source):
        while True:
            now = time.time()
            since = max(now-86400, self.last_success.get(source, 0)-900)
            try:
                rows, invalid, capped = await asyncio.to_thread(self.fetch, source, since)
                for row in rows:
                    key = (source,row["ticker"],row["url"],row["headline"],row["published_at"])
                    self.items.setdefault(key, row)
                if not capped:
                    self.last_success[source] = now
                self.health[source] = dict(checked_at=time.time(), invalid=invalid, capped=capped)
            except Exception as exc:
                self.health[source] = dict(checked_at=time.time(), error=str(exc))
            self.items = {k:v for k,v in self.items.items() if v["published_at"] >= now-86400}
            await asyncio.sleep(30)

    async def run(self):
        await asyncio.gather(*(self.poll(source) for source in SOURCES))

    def reading(self, ticker=None):
        rows = sorted((r for r in self.items.values() if ticker is None or r["ticker"] == ticker),
                      key=lambda r:r["published_at"], reverse=True)
        return {"articles":rows, "sources":{s:self.health.get(s, {}) for s in SOURCES}}
