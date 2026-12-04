"""Headline-only reader for the public ACCESS Newswire newsroom."""
from datetime import datetime
import time
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup, SoupStrainer

from analysis.scanner_news import article
from analysis.scanner_reference_data import ET

SOURCE = "ACCESS Newswire"
NEWSROOM = "https://www.accessnewswire.com/newsroom/"


class AccessNewswire:
    def __init__(self):
        self.validators = {}
        self.previous_urls = set()

    def fetch(self):
        response = requests.get(NEWSROOM, headers=self.validators, timeout=10)
        if response.status_code == 304:
            return [], 0, False
        response.raise_for_status()
        received = time.time()
        cards = BeautifulSoup(response.content, "html.parser",
                              parse_only=SoupStrainer("article"))
        rows = []
        urls = set()
        invalid = 0
        for card in cards.select("article.nr-card"):
            link = card.select_one(".nr-card-title a[href]")
            stamp = card.select_one(".nr-card-meta")
            summary = card.select_one(".nr-card-summary")
            if link is None or stamp is None:
                invalid += 1
                continue
            url = link["href"]
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc != "www.accessnewswire.com" or not parts.path.startswith("/newsroom/en/"):
                invalid += 1
                continue
            raw_date = stamp.get_text(" ", strip=True)
            try:
                published = datetime.strptime(raw_date, "%B %d, %Y %I:%M %p").replace(tzinfo=ET)
                row = article(dict(title=link.get_text(" ", strip=True), url=url, publisher=SOURCE,
                                   text=summary.get_text(" ", strip=True) if summary else "",
                                   publishedDate=published.isoformat()), SOURCE, "press_release", None, received)
            except (ValueError, TypeError):
                invalid += 1
                continue
            urls.add(url)
            if row["published_at"] >= received-86400:
                rows.append({**row, "ticker": None, "published_raw": raw_date,
                             "publication_timezone_note": "ACCESS newsroom time interpreted as Eastern (minute precision)"})
        if not urls:
            raise ValueError(f"ACCESS newsroom has no readable release cards ({invalid} invalid)")
        gap = bool(self.previous_urls and self.previous_urls.isdisjoint(urls))
        self.previous_urls = urls
        self.validators = {name: response.headers[key] for name, key in
                           (("If-None-Match", "ETag"), ("If-Modified-Since", "Last-Modified"))
                           if response.headers.get(key)}
        return rows, invalid, gap
