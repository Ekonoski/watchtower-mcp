"""Rolling market-wide headline index. Networking stays off the trade stream."""
import asyncio
from html import unescape
import re
import time
from uuid import uuid4
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit

import requests

from analysis.access_newswire import AccessNewswire, SOURCE as ACCESS
from analysis.scanner_reference_data import ET as EASTERN
from analysis.scanner_news import article, EXCHANGE_SYMBOL, is_wire_url

TECH_FEED = "https://rss.investorbrandnetwork.com/tmw/feed/"
RSS_FEEDS = {"TechMediaWire": TECH_FEED,
             "GlobeNewswire": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
             "PR Newswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
             "TMX Newsfile": "https://feeds.newsfilecorp.com/global/Last25Stories"}
SOURCES = (*RSS_FEEDS, ACCESS, "FMP stock", "FMP releases")
BURST_SOURCE = "FMP burst releases"
BURST_FEEDS = {BURST_SOURCE: ('press-releases','press_release'), 'FMP burst stock': ('stock','article')}
SCANNER_FEEDS = {"FMP scanner stock": ("stock", "article"),
                 "FMP scanner releases": ("press-releases", "press_release")}
ISSUER_ACTION = re.compile(r'\s+(?:aligns|announces|reports|launches|introduces|completes|appoints|achieves|files|signs|unveils|demonstrates)\b',re.I)
JOINT_ANNOUNCEMENT = re.compile(
    r'^([a-z][a-z0-9.-]*(?: [a-z0-9.-]+){0,5}) (?:and|&) '
    r'([a-z][a-z0-9.-]*(?: [a-z0-9.-]+){0,5}?) (?:jointly )?'
    r'(?:announce|sign|launch|introduce|unveil|partner)\b', re.I)


def issuer_words(name):
    name = re.sub(r'\s+(?:(?:class [ab] )?common stock|ordinary shares).*$', '', name, flags=re.I)
    words = re.findall(r'[a-z0-9]+', name.lower())
    while words and words[-1] in {'inc','incorporated','corp','corporation','limited','ltd','plc'}:
        words.pop()
    return words


def issuer_key(name):
    words = issuer_words(name)
    return ' '.join(words) if len(words)>=2 else ''


def issuer_index(names):
    result = {}
    first_words = {}
    short_names = set()
    for symbol,name in names:
        words = issuer_words(name)
        if not words:
            continue
        if len(words) >= 2:
            key = ' '.join(words)
            result[key] = symbol if result.get(key,symbol)==symbol else None
        first = words[0]
        first_words[first] = symbol if first_words.get(first,symbol)==symbol else None
        if len(first) >= 3 and all(w in {'global','holdings','holding','group'} for w in words[1:]):
            short_names.add(first)
    # Single-word names are used only for joint announcements. Reject a short
    # name shared with any other listing, even if that listing has a longer name.
    result.update({name:first_words[name] for name in short_names})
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
        self.scanner_checks = {source: {} for source in SCANNER_FEEDS}
        self.release_symbols = {}
        self.access_reader = AccessNewswire()

    def attributed_symbols(self, row, *, allow_provider=True):
        ticker = row['ticker']
        url = row.get('url')
        symbols = dict.fromkeys(row.get('release_symbols', ()))
        symbols.update(dict.fromkeys(self.release_symbols.get(url, ())))
        if (str(row.get('publisher','')).lower().replace(' ','') == 'globenewswire' or
                is_wire_url(url)):
            symbols.update(dict.fromkeys(EXCHANGE_SYMBOL.findall(row['headline'])))
            joint = JOINT_ANNOUNCEMENT.match(row['headline']) if symbols else None
            if joint:
                partners = [self.issuers.get(' '.join(issuer_words(name))) for name in joint.groups()]
                if all(partners) and any(partner in symbols for partner in partners):
                    symbols.update(dict.fromkeys(partners))
            subject = ISSUER_ACTION.split(row['headline'], maxsplit=1)
            issuer = self.issuers.get(issuer_key(subject[0])) if len(subject)==2 else None
            if issuer:
                symbols[issuer] = None
            elif symbols and ticker:
                # A title can name the provider's company without printing its
                # ticker, while the body prints only the counterparty's ticker.
                words = re.findall(r'[a-z0-9]+',row['headline'].lower())
                if any(self.issuers.get(' '.join(words[:n])) == ticker
                       for n in range(2,min(12,len(words))+1)):
                    symbols[ticker] = None
        if ticker and row.get('provider') in RSS_FEEDS:
            symbols[ticker] = None
        return tuple(symbols) or ((ticker,) if allow_provider else ())

    def store(self, source, row):
        key = (source,row['ticker'],row['url'],row['headline'],row['published_at'])
        url = row.get('url')
        explicit = row.get('release_symbols', ())
        evidence_changed = False
        if url and explicit and urlsplit(url).path.strip('/'):
            before = self.release_symbols.get(url, ())
            combined = tuple(dict.fromkeys((*before,*explicit)))
            if combined != before:
                self.release_symbols[url] = combined
                evidence_changed = True
        if key in self.items:
            return evidence_changed
        self.items[key] = row
        return True

    def changed(self):
        self.revision = time.time()
        self.article_version = uuid4().hex

    def fetch(self, source, since):
        if source == ACCESS:
            return self.access_reader.fetch()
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
            delay = 15 if source == ACCESS or source in RSS_FEEDS else 30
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
            if len(self.items) != previous_count:
                retained_urls = {row['url'] for row in self.items.values()}
                self.release_symbols = {url:syms for url,syms in self.release_symbols.items() if url in retained_urls}
            if added or len(self.items) != previous_count:
                self.changed()
            await asyncio.sleep(delay)

    async def run(self,book=None,scanner_candidates=None):
        workers = [self.poll(source) for source in SOURCES]
        if book is not None and self.provider.fmp_key:
            workers.append(self.watch_bursts(book))
            if scanner_candidates is not None:
                workers.extend(self.watch_scanner(source, scanner_candidates) for source in SCANNER_FEEDS)
        await asyncio.gather(*workers)

    def reading(self, ticker=None, *, known_articles=None):
        status = {"revision": self.revision, "sources": {s:self.health.get(s, {}) for s in SOURCES}}
        for source in (*BURST_FEEDS, *SCANNER_FEEDS):
            if source in self.health:
                status["sources"][source] = {**self.health[source], 'on_demand':True}
        if ticker is None:
            status["scanner_checks_enabled"] = bool(getattr(self.provider, "fmp_key", None))
            status["scanner_checks"] = self.scanner_checks
            status["article_version"] = self.article_version
            if known_articles == self.article_version:
                return {**status, "unchanged": True}
        rows = []
        for row in self.items.values():
            verified = self.attributed_symbols(row, allow_provider=False)
            for symbol in verified or (row['ticker'],):
                if ticker is None or ticker == symbol:
                    item = {**row,'ticker':symbol,'ticker_basis':
                            'Company identified in the release' if verified else 'Provider ticker only'}
                    if row['ticker'] and symbol != row['ticker']:
                        item['provider_ticker'] = row['ticker']
                    rows.append(item)
        rows.sort(key=lambda r:r["published_at"], reverse=True)
        return {**status, "articles": rows}

    def fetch_scanner_news(self, source, tickers, started):
        route, kind = SCANNER_FEEDS[source]
        params = urlencode(dict(symbols=','.join(tickers), limit=250, **{
            'from': datetime.fromtimestamp(started-86400, EASTERN).date().isoformat(),
            'to': datetime.fromtimestamp(started, EASTERN).date().isoformat()}))
        raw = self.provider.get(f'https://financialmodelingprep.com/stable/news/{route}?{params}', 'fmp')
        if not isinstance(raw, list):
            raise ValueError('Invalid scanner ticker news response')
        received = time.time()
        rows = []
        invalid = 0
        for item in raw:
            ticker = item.get('symbol') if isinstance(item, dict) else None
            if ticker not in tickers:
                invalid += 1
                continue
            try:
                row = article(item, source, kind, ticker, received)
            except (ValueError, TypeError, AttributeError, KeyError):
                invalid += 1
                continue
            if row and received-86400 <= row['published_at'] <= received:
                rows.append({**row, 'ticker': ticker, 'query_started_at': started, 'initial_load': False})
        return rows, invalid, len(raw) >= 250

    async def watch_scanner(self, source, candidates):
        checked = {}
        version = None
        latest = {}
        single = set()
        while True:
            now = time.time()
            priorities = candidates(now)
            if version != self.article_version:
                latest = {}
                for row in self.items.values():
                    for ticker in self.attributed_symbols(row):
                        latest[ticker] = max(latest.get(ticker, 0), row['published_at'])
                version = self.article_version
            checked = {t: value for t, value in checked.items() if now-value[0] < 90}
            evidence = self.scanner_checks[source]
            for ticker in list(evidence):
                if now - evidence[ticker]["at"] >= 90:
                    del evidence[ticker]
            single.intersection_update(priorities)
            due = []
            for ticker, priority in priorities.items():
                published = latest.get(ticker)
                if published is not None and 0 <= now-published <= 86400:
                    continue
                last, old_priority = checked.get(ticker, (0, 3))
                if priority < old_priority or now-last >= (60 if priority == 2 else 30):
                    due.append((priority, last, ticker))
            delay = 1
            if due:
                due.sort()
                tickers = [t for _, _, t in due[:12]]
                if tickers[0] in single:
                    tickers = tickers[:1]
                else:
                    tickers = [t for t in tickers if t not in single]
                for ticker in tickers:
                    checked[ticker] = (now, priorities[ticker])
                    evidence[ticker] = {"state": "checking", "at": now}
                self.revision = now
                try:
                    rows, invalid, capped = await asyncio.to_thread(self.fetch_scanner_news, source, tickers, now)
                    changed = False
                    for row in rows:
                        changed |= self.store(source, row)
                    if changed:
                        self.changed()
                    if capped and len(tickers) > 1:
                        single.update(tickers)
                    else:
                        single.difference_update(tickers)
                    self.health[source] = dict(checked_at=time.time(), tickers=tickers, invalid=invalid, capped=capped)
                    state = "incomplete" if capped or invalid else "checked"
                    delay = 3
                except Exception as exc:
                    self.health[source] = dict(checked_at=time.time(), tickers=tickers, error=str(exc))
                    state = "failed"
                    delay = 30
                finished = time.time()
                for ticker in tickers:
                    evidence[ticker] = {"state": state, "at": finished}
                self.revision = finished
            await asyncio.sleep(delay)

    def fetch_burst(self,ticker,source):
        path,kind = BURST_FEEDS[source]
        url = 'https://financialmodelingprep.com/stable/news/'+path+'?'+urlencode({'symbols':ticker,'limit':5})
        raw = self.provider.get(url,'fmp')
        if not isinstance(raw,list):
            raise ValueError('Invalid ticker release response')
        now = time.time()
        result = []
        invalid = 0
        for item in raw:
            try:
                release = article(item,source,kind,ticker,now)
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
            recent = {(h['ticker'],source):h['market_at'] for h in book.burst_events
                      if now-h['market_at']<=600 for source in BURST_FEEDS}
            checked = {k:v for k,v in checked.items() if k in recent}
            found = {k:v for k,v in found.items() if k in recent}
            due = [t for t,at in recent.items() if now-checked.get(t,0)>=30 and found.get(t,0)<at]
            if due:
                lookup = min(due,key=lambda t:(checked.get(t,0),-recent[t]))
                ticker,source = lookup
                checked[lookup] = now
                try:
                    releases,invalid = await asyncio.to_thread(self.fetch_burst,ticker,source)
                    changed = False
                    for row in releases:
                        changed |= self.store(source,row)
                        if ticker in self.attributed_symbols(row) and row['published_at']>=recent[lookup]-60:
                            found[lookup] = recent[lookup]
                    if changed:
                        self.changed()
                    self.health[source] = dict(checked_at=time.time(),ticker=ticker,invalid=invalid)
                except Exception as exc:
                    self.health[source] = dict(checked_at=time.time(),ticker=ticker,error=str(exc))
                    checked[lookup] = now + 30
            await asyncio.sleep(delay)
