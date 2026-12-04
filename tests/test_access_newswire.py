from datetime import datetime
import unittest
from unittest.mock import Mock, patch

from analysis.access_newswire import SOURCE
from analysis.market_news import MarketNews
from analysis.scanner_reference_data import ET


class DirectNewsTests(unittest.TestCase):
    def setUp(self):
        self.news = MarketNews(None)
        self.at = datetime(2026, 12, 4, 8, 35, tzinfo=ET).timestamp()
        self.url = ("https://www.accessnewswire.com/newsroom/en/computers-technology-and-internet/"
                    "vasro-research-highlights-ainos-chemical-intelligence-opportunity-1549259")
        self.card = f"""<article class="nr-card another-class"><div class="nr-card-body">
          <h2 class="nr-card-title"><a href="{self.url}">VASRO Research Highlights Ainos'
          Chemical Intelligence Opportunity in Healthcare Infrastructure</a></h2>
          <p class="nr-card-meta">December 4, 2026 8:30 AM</p>
          <p class="nr-card-summary">Ainos, Inc. (NASDAQ:AIMD)(NASDAQ:AIMDW) today highlighted
          a new research report from VASRO GmbH.</p></div></article>"""

    def fetch(self, markup, status=200):
        response = Mock(status_code=status, content=markup.encode(), headers={"ETag": "version1"})
        with patch("analysis.access_newswire.requests.get", return_value=response), \
             patch("analysis.access_newswire.time.time", return_value=self.at):
            return self.news.fetch(SOURCE, self.at-900)

    def test_release_visible_on_both_symbols_with_original_time_and_link(self):
        rows, invalid, gap = self.fetch(self.card)
        self.assertEqual((len(rows), invalid, gap), (1, 0, False))
        self.assertTrue(self.news.store(SOURCE, rows[0]))
        for symbol in ("AIMD", "AIMDW"):
            item, = self.news.reading(symbol)["articles"]
            self.assertEqual((item["ticker"], item["url"], item["published_at"], item["first_seen_at"]),
                             (symbol, self.url, self.at-300, self.at))
        self.assertEqual(self.fetch("", status=304), ([], 0, False))
        self.assertFalse(self.news.store(SOURCE, self.fetch(self.card)[0][0]))

    def test_page_turn_and_invalid_content_are_observable(self):
        self.fetch(self.card)
        valid = self.card.replace("1549259", "1549260")
        malformed = self.card.replace("December 4, 2026 8:30 AM", "missing")
        rows, invalid, gap = self.fetch(valid+malformed)
        self.assertEqual((len(rows), invalid, gap), (1, 1, True))
        with self.assertRaisesRegex(ValueError, "no readable release cards"):
            self.fetch("<html>Unavailable</html>")

    def test_foreign_exchange_and_unrelated_page_link_never_become_us_badges(self):
        rows, _, _ = self.fetch(self.card.replace("(NASDAQ:AIMD)(NASDAQ:AIMDW)", "(TSX:AIMD)")
                                 + "<aside>Other headlines (NASDAQ:VBIO)</aside>")
        self.news.store(SOURCE, rows[0])
        self.assertFalse(self.news.reading("AIMD")["articles"])
        self.assertFalse(self.news.reading("VBIO")["articles"])
