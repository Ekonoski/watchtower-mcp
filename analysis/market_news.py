"""Rolling market-wide headline index. Networking stays off the trade stream."""
import asyncio
from html import unescape
import re
import time
from uuid import uuid4
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode

import requests

from analysis.scanner_news import article

TECH_FEED = "https://rss.investorbrandnetwork.com/tmw/feed/"
RSS_FEEDS = {"TechMediaWire": TECH_FEED,
             "GlobeNewswire": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
             "PR Newswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
             "TMX Newsfile": "https://feeds.newsfilecorp.com/global/Last25Stories"}
SOURCES = (*RSS_FEEDS, "FMP stock", "FMP releases")
BURST_SOURCE = "FMP burst releases"
ISSUER_ACTION = re.compile(r'\s+(?:aligns|announces|reports|launches|introduces|completes|appoints|achieves|files|signs|unveils|demonstrates)\b',re.I)
EXCHANGE_SYMBOL = re.compile(r'\b(?i:NASDAQ(?:\s+(?:CM|GM|GS))?|NYSE(?:\s+(?:American|Arca))?|AMEX|OTCQ[XB])\s*:\s*([A-Z][A-Z0-9.\-]{0,12})\b')


def issuer_key(name):
    name = re.sub(r'\s+(?:(?:class [ab] )?common stock|ordinary shares).*$', '', name, flags=re.I)
    words = re.findall(r'[a-z0-9]+', name.lower())
    while words and words[-1] in {'inc','incorporated','corp','corporation','limited','ltd','plc'}:
        words.pop()
    return ' '.join(words) if len(words)>=2 else ''


def issuer_index(names):
    result = {}
    for symbol,name in names:
        key = issuer_key(name)
        if key:
            result[key] = symbol if result.get(key,symbol)==symbol else None
    return result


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
        self.issuers = {}

    def mapped(self, row):
        if 'globenewswire' != re.sub(r'\s+', '', str(row.get('publisher','')).lower()):
            return row
        # A direct wire symbol is explicitly named in the publisher's text.
        # Keep it even if a different company leads a joint announcement.
        if row.get('ticker') and (row.get('provider') == 'GlobeNewswire' or
                row['ticker'] in EXCHANGE_SYMBOL.findall(row['headline'])):
            return row
        subject = ISSUER_ACTION.split(row['headline'], maxsplit=1)
        symbol = self.issuers.get(issuer_key(subject[0])) if len(subject)==2 else None
        if symbol and symbol != row['ticker']:
            return {**row,'ticker':symbol,'provider_ticker':row['ticker'],'ticker_basis':'Release headline matches listed issuer'}
        return row

    def store(self, source, row):
        key = (source,row['ticker'],row['url'],row['headline'],row['published_at'])
        if key in self.items:
            return False
        self.items[key] = row
        return True

    def changed(self):
        self.revision = time.time()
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
                    row['initial_load'] = source not in self.initialized_sources
                    added |= self.store(source,row)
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
                self.changed()
            await asyncio.sleep(delay)

    async def run(self,book=None):
        workers = [self.poll(source) for source in SOURCES]
        if book is not None and self.provider.fmp_key:
            workers.append(self.watch_bursts(book))
        await asyncio.gather(*workers)

    def reading(self, ticker=None, *, known_articles=None):
        status = {"revision": self.revision, "sources": {s:self.health.get(s, {}) for s in SOURCES}}
        if BURST_SOURCE in self.health:
            status["sources"][BURST_SOURCE] = {**self.health[BURST_SOURCE], 'on_demand':True}
        if ticker is None:
            status["article_version"] = self.article_version
            if known_articles == self.article_version:
                return {**status, "unchanged": True}
        mapped = map(self.mapped,self.items.values())
        rows = sorted((r for r in mapped if ticker is None or r["ticker"] == ticker),
                      key=lambda r:r["published_at"], reverse=True)
        return {**status, "articles": rows}

    def fetch_burst(self,ticker):
        url = 'https://financialmodelingprep.com/stable/news/press-releases?'+urlencode({'symbols':ticker,'limit':5})
        raw = self.provider.get(url,'fmp')
        if not isinstance(raw,list):
            raise ValueError('Invalid ticker release response')
        now = time.time()
        result = []
        invalid = 0
        for item in raw:
            try:
                release = article(item,BURST_SOURCE,'press_release',ticker,now)
            except (ValueError,TypeError,AttributeError):
                invalid += 1
                continue
            if release and release['published_at'] >= now-86400:
                result.append({**release,'ticker':ticker,'initial_load':False})
        return result,invalid

    async def watch_bursts(self,book):
        checked = {}
        found = {}
        while True:
            now = time.time()
            delay = 3
            recent = {h['ticker']:h['market_at'] for h in book.burst_events if now-h['market_at']<=600}
            checked = {k:v for k,v in checked.items() if k in recent}
            found = {k:v for k,v in found.items() if k in recent}
            due = [t for t,at in recent.items() if now-checked.get(t,0)>=30 and found.get(t,0)<at]
            if due:
                ticker = min(due,key=lambda t:(checked.get(t,0),-recent[t]))
                checked[ticker] = now
                try:
                    releases,invalid = await asyncio.to_thread(self.fetch_burst,ticker)
                    changed = False
                    for row in releases:
                        changed |= self.store(BURST_SOURCE,row)
                        if self.mapped(row)['ticker']==ticker and row['published_at']>=recent[ticker]-60:
                            found[ticker] = recent[ticker]
                    if changed:
                        self.changed()
                    self.health[BURST_SOURCE] = dict(checked_at=time.time(),ticker=ticker,invalid=invalid)
                except Exception as exc:
                    self.health[BURST_SOURCE] = dict(checked_at=time.time(),ticker=ticker,error=str(exc))
                    delay = 60
            await asyncio.sleep(delay)
