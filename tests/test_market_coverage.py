import asyncio
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch
from unittest.mock import Mock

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

    def test_qxl_release_issuer_conflict_and_ambiguous_names(self):
        from analysis.market_news import issuer_index
        wire=MarketNews(None)
        row=dict(ticker='QMCO',headline="Quantum X Labs Aligns with U.S. Government's Push for Quantum-Resistant Cybersecurity",
                 publisher='GlobeNewsWire',url='https://example.org/3414637',published_at=10,first_seen_at=20)
        wire.store('FMP stock',row)
        wire.issuers=issuer_index([('QXL','Quantum X Labs Inc. Common Stock'),('QMCO','Quantum Corporation')])
        fixed,=wire.reading('QXL')['articles']
        self.assertEqual((fixed['provider_ticker'],fixed['first_seen_at']),('QMCO',20))
        self.assertEqual(wire.reading('QMCO')['articles'],[])
        joint = {**row, 'headline':row['headline']+' with Quantum Corporation (NASDAQ: QMCO)'}
        self.assertIs(wire.mapped(joint),joint)
        wire.issuers=issuer_index([('QXL','Quantum X Labs Inc.'),('OTHER','Quantum X Labs Ltd.')])
        self.assertEqual(wire.reading('QMCO')['articles'],[row])

    def test_burst_polls_release_without_ticker_selection_and_stops_on_match(self):
        wire = MarketNews(None)
        book = TapeBook()
        book.burst_events.append({'ticker':'QXL','market_at':1000})
        release = dict(ticker='QXL',headline='Quantum X Labs Announces Update',publisher='GlobeNewswire',
                       url='https://example.org/story',published_at=1000,first_seen_at=1005)
        now = [1005]
        async def advance(_):
            now[0] += 35
            if now[0] > 1080:
                raise asyncio.CancelledError
        with patch('analysis.market_news.time.time',side_effect=lambda:now[0]), \
             patch('analysis.market_news.asyncio.sleep',side_effect=advance), \
             patch('analysis.market_news.asyncio.to_thread',new_callable=AsyncMock,
                   side_effect=[([],0),([release],0)]) as fetch:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(wire.watch_bursts(book))
        self.assertEqual(fetch.call_count,2)
        self.assertEqual(wire.reading('QXL')['articles'],[release])

    def test_story_with_multiple_providers_and_unselected_ticker(self):
        wire = MarketNews(None)
        row = dict(symbol='TEST', title='Example', url='https://example.org/story',
                   rss_date='Mon, 30 Nov 2026 14:09:45 +0000', publisher='TechMediaWire')
        now = datetime(2026, 11, 30, 10, tzinfo=ET).timestamp()
        with patch('analysis.market_news.publisher_items', return_value=[row]), patch('time.time', return_value=now):
            stories, invalid, capped = wire.fetch('TechMediaWire', now-86400)
        self.assertEqual((invalid,capped),(0,False))
        self.assertEqual(stories[0]['ticker'],'TEST')
        self.assertEqual(stories[0]['first_seen_at'],now)
        self.assertLess(stories[0]['published_at'],now)

    def test_delayed_direct_newsfile_release_survives_overlap_and_bad_neighbor(self):
        now = datetime(2026, 11, 30, 11, tzinfo=ET).timestamp()
        rss = b"""<rss><channel><item><title>Gildan Activewear notice</title>
        <description>Gildan Activewear Inc. (NYSE: GIL)</description>
        <link>https://www.newsfilecorp.com/release/326416</link>
        <pubDate>Mon, 30 Nov 2026 10:28:00 -0500</pubDate></item>
        <item><title>Broken date</title></item></channel></rss>"""
        with patch('analysis.market_news.requests.get',return_value=Mock(content=rss)), patch('time.time',return_value=now):
            items, invalid, capped = MarketNews(None).fetch('TMX Newsfile',now-900)
        self.assertEqual((len(items),invalid,capped),(1,1,False))
        self.assertEqual((items[0]['ticker'],items[0]['kind']),('GIL','press_release'))

    def test_aios_odd_lot_keeps_its_tape_age_without_removing_day_rank(self):
        book = TapeBook()
        now = datetime(2026, 11, 30, 10, 23, tzinfo=ET).timestamp()
        book.previous_close_session = '2026-11-30'
        book.previous_close = {'AIOS': 4.65}
        book.ingest(dict(ev='A',sym='AIOS',c=5.41,av=13570,e=now*1000),now)
        trade_at = now + 417
        book.ingest(dict(ev='T',sym='AIOS',p=5.06,t=trade_at*1000,s=1,q=1,c=[37]),trade_at)
        for check_at in (trade_at,trade_at+200):
            frame=book.snapshot(check_at,'AIOS')
            row=frame['scanner']['broader']['leaders']['rows'][0]
            self.assertEqual((row['price'],row['market_at'],row['tape_price'],row['tape_at']),
                             (5.41,now,5.06,trade_at))
            self.assertAlmostEqual(row['chg_pct'],16.344086,places=5)
            self.assertEqual(frame['selected']['price'],5.06)
