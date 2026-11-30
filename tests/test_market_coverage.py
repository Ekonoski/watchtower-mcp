import unittest
from datetime import datetime
from unittest.mock import patch

from analysis.live_tape import TapeBook, ET
from analysis.market_news import MarketNews


class CoverageTests(unittest.TestCase):
    def test_aggregate_only_gainer_is_visible_without_momentum_signal(self):
        book = TapeBook()
        now = datetime(2026, 11, 30, 10, tzinfo=ET).timestamp()
        book.previous_close_session = '2026-11-30'
        book.previous_close = {'TEST': 2}
        book.ingest(dict(ev='A', sym='TEST', c=4, av=100, e=now*1000), now)
        view = book.snapshot(now+110, 'TEST')
        self.assertEqual(view['scanner']['all']['leaders']['rows'][0]['chg_pct'], 100)
        self.assertEqual(view['selected']['market_at'], now)
        self.assertFalse(view['scanner']['all']['fresh']['rows'])
        self.assertFalse(view['alerts'])
        self.assertFalse(book.snapshot(now+86400)['scanner']['all']['leaders']['rows'])

    def test_story_with_multiple_providers_and_unselected_ticker(self):
        wire = MarketNews(None)
        row = dict(symbol='TEST', title='Example', url='https://example.org/story',
                   publishedDate='2026-11-30T14:09:45+00:00', publisher='TechMediaWire')
        now = datetime(2026, 11, 30, 10, tzinfo=ET).timestamp()
        with patch('analysis.market_news.tech_items', return_value=[row]), patch('time.time', return_value=now):
            stories, invalid, capped = wire.fetch('TechMediaWire', now-86400)
        self.assertEqual((invalid,capped),(0,False))
        self.assertEqual(stories[0]['ticker'],'TEST')
        self.assertEqual(stories[0]['first_seen_at'],now)
        self.assertLess(stories[0]['published_at'],now)
