import asyncio
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch
from unittest.mock import Mock

from analysis.live_tape import LiveTape, TapeBook, ET
from analysis.market_news import MarketNews


class CoverageTests(unittest.TestCase):
    def test_joint_everli_release_with_visa_only_excerpt(self):
        from analysis.market_news import issuer_index
        from analysis.scanner_news import article
        names = [('EVRL','Everli Global Holdings Inc. Class A Common Stock'), ('V','VISA Inc.')]
        wire = MarketNews(None)
        wire.issuers = issuer_index(names)
        raw = dict(title='Everli and Visa announce exclusive partnership to power every order, as Visa showcases Everli as its model for marketplace payments',
                   symbol='V', publishedDate='2026-12-03 07:30:00',
                   url='https://www.globenewswire.com/news-release/2026/12/03/3414625/0/en/everli-and-visa.html',
                   text='Everli and Visa (NYSE: V) enter an exclusive partnership: all Everli shopper cards are now Visa commercial cards, and Visa features Everli in a case study.')
        received = datetime(2026,12,4,6,49,tzinfo=ET).timestamp()
        story = article(raw,'FMP stock','article','V',received)
        row = {**story,'ticker':'V'}
        wire.store('FMP stock',row)
        fixed, = wire.reading('EVRL')['articles']
        self.assertEqual(fixed['provider_ticker'],'V')
        self.assertEqual(received-fixed['published_at'], 23*3600+19*60)
        self.assertEqual(len(wire.reading('V')['articles']),1)
        for changed in [dict(release_symbols=['AAA']), dict(release_symbols=[]),
                        dict(headline='Analysts say Everli and Visa announce a partnership')]:
            unrelated = {**row,'url':'https://www.globenewswire.com/another-story',**changed}
            self.assertNotIn('EVRL',wire.attributed_symbols(unrelated))
        wire.issuers = issuer_index(names+[('OTHER','Everli Financial Services Inc.')])
        self.assertEqual(wire.reading('EVRL')['articles'],[])
        self.assertEqual(len(wire.reading('V')['articles']),1)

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
        self.assertEqual(set(wire.attributed_symbols(joint)),{'QMCO','QXL'})
        wire.issuers=issuer_index([('QXL','Quantum X Labs Inc.'),('OTHER','Quantum X Labs Ltd.')])
        self.assertEqual(wire.reading('QMCO')['articles'],[{**row,'ticker_basis':'Provider ticker only'}])

    def test_news_checks_before_rank_and_keeps_short_runs(self):
        live = LiveTape()
        now = datetime(2026, 12, 4, 8, tzinfo=ET).timestamp()
        for seconds, price in [(0, 2), (60, 2.04), (61, 2.08), (62, 2)]:
            t = now + seconds
            live.book.ingest(dict(ev='T', sym='OFAL', p=price, s=300, q=seconds+1, t=t*1000), t)
            if seconds == 60:
                self.assertEqual(live.news_candidates(t), {'OFAL': 2})
                self.assertEqual(live.book.focus.recent_movers('one_to_twenty', t), [])
        self.assertEqual(live.news_candidates(t), {'OFAL': 0})
        leaders = [{'ticker': f'L{i}'} for i in range(11)]
        live.scanner_frame_at = t
        live.scanner_frame = {'one_to_twenty': {'leaders': {'rows': leaders}}}
        candidates = live.news_candidates(t)
        self.assertEqual((candidates['L9'], candidates['OFAL']), (1, 0))
        self.assertNotIn('L10', candidates)
        self.assertFalse(live.news_candidates(t+301))

    def test_first_print_after_gap_warms_news_before_burst(self):
        live = LiveTape()
        now = datetime(2026, 12, 4, 8, tzinfo=ET).timestamp()
        for seconds, price in [(0, 2), (180, 2.04)]:
            t = now + seconds
            live.book.ingest(dict(ev='T', sym='WAKE', p=price, s=100, q=seconds+1, t=t*1000), t)
        self.assertIsNone(live.book.rows['WAKE']['move_1m'])
        self.assertFalse(live.book.burst_events)
        self.assertEqual(live.news_candidates(t), {'WAKE': 2})

    def test_blank_badge_retries_on_run_and_stops_after_fmp_match(self):
        wire = MarketNews(Mock())
        source = 'FMP scanner stock'
        start = datetime(2026, 12, 4, 8, 5, tzinfo=ET).timestamp()
        now = [start]
        seen=[]
        raw = dict(symbol='OFAL', publishedDate='2026-12-04 08:00:00',
                   title='OFA Group Regains Compliance with Nasdaq Minimum Bid Price Requirement',
                   url='https://www.globenewswire.com/news-release/2026/12/04/3415493/0/en/ofa.html')
        wire.provider.get.side_effect = [[], [raw, dict(raw, symbol='WRONG')]]
        def candidates(t):
            return {'OFAL': 2 if t==start else 0}
        async def advance(_):
            seen.append(len(wire.reading('OFAL')['articles']))
            now[0] += 3
            if len(seen)==3: raise asyncio.CancelledError
        with patch('analysis.market_news.time.time', side_effect=lambda:now[0]), \
             patch('analysis.market_news.asyncio.sleep', side_effect=advance):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(wire.watch_scanner(source, candidates))
        self.assertEqual(seen, [0, 1, 1])
        self.assertEqual(wire.provider.get.call_count, 2)
        row, = wire.reading('OFAL')['articles']
        self.assertEqual(row['query_started_at'], start+3)
        self.assertEqual(wire.health[source]['invalid'], 1)
        self.assertFalse(wire.reading('WRONG')['articles'])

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
                   side_effect=[([],0),([release],0),([release],0)]) as fetch:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(wire.watch_bursts(book))
        self.assertEqual([call.args[-1] for call in fetch.call_args_list],
                         ['FMP burst releases','FMP burst stock','FMP burst releases'])
        self.assertEqual(len(wire.reading('QXL')['articles']),2)

    def test_gixi_global_selected_and_burst_news_agree(self):
        from analysis.scanner_news import NewsContext
        wire=MarketNews(Mock())
        raw=dict(symbol='JYNT',publisher='TheNewswire',publishedDate='2026-12-03 07:00:00',
                 url='https://www.thenewswire.com/press-releases/1BjjFeG5w',
                 title='Starmet Ventures Announces Shareholders Agreement With Deliverz AI',
                 text='Starmet Ventures Inc. (CSE: STAR) entered into an agreement with Deliverz AI Ltd., '
                      'a wholly-owned subsidiary of Gix Internet Ltd. (Nasdaq: GIXI; TASE: GIX).')
        now = datetime(2026,12,3,9,tzinfo=ET).timestamp()
        def get(url,provider):
            if provider=='massive': return {'results':[]}
            if 'press-releases' in url: return []
            return [{**raw,'symbol':'GIXI' if 'symbols=GIXI' in url else 'JYNT'}]
        wire.provider.get.side_effect=get
        with patch('time.time',return_value=now):
            rows,_,_=wire.fetch('FMP stock',now-3600)
            wire.store('FMP stock',rows[0])
            story,=wire.reading('GIXI')['articles']
            self.assertEqual((story['provider_ticker'],story['first_seen_at']),('JYNT',now))
            self.assertEqual(wire.reading('JYNT')['articles'],[])
            ctx=NewsContext(wire.provider,wire.attributed_symbols)
            self.assertEqual(ctx.fetch('JYNT')['articles'],[])
            self.assertEqual(ctx.fetch('GIXI')['articles'][0]['url'],raw['url'])
            self.assertEqual(wire.fetch_burst('GIXI','FMP burst stock')[0][0]['url'],raw['url'])
            self.assertEqual(wire.fetch_burst('GIXI','FMP burst releases'),([],0))
        # A shorter syndicated copy shares the original release's evidence.
        copy={**rows[0],'headline':'Starmet deal','release_symbols':[]}
        wire.store('another edition',copy)
        self.assertEqual(len(wire.reading('GIXI')['articles']),2)
        self.assertEqual(wire.reading('JYNT')['articles'],[])

    def test_joint_release_keeps_named_issuer_and_both_explicit_partners(self):
        from analysis.market_news import issuer_index
        wire=MarketNews(None)
        wire.issuers=issuer_index([('AAA','Example Holdings Inc.')])
        row=dict(ticker='AAA',headline='Example Holdings to work with partners on new project',
                 url='https://www.thenewswire.com/press-releases/test',release_symbols=['BBB','CCC'])
        self.assertEqual(set(wire.attributed_symbols(row)),{'AAA','BBB','CCC'})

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
