import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from starlette.requests import Request
from dashboard import api

class Registry:
    def __init__(self):self.routes={}
    def custom_route(self,path,**kwargs):
        def register(fn):self.routes[path]=fn;return fn
        return register

class StreamRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_news_refresh_preserves_health_and_invalidates_on_changes(self):
        from analysis.market_news import MarketNews
        from analysis.live_tape import live_tape
        wire = MarketNews(None)
        route = self.registry.routes['/api/trading/news']
        async def read(version=''):
            response = await route(self.request(query=('known_articles='+version).encode()))
            return json.loads(response.body)
        async def poll(rows, now):
            with patch.object(wire, 'fetch', return_value=(rows,0,False)), \
                 patch('analysis.market_news.time.time', return_value=now), \
                 patch('analysis.market_news.asyncio.sleep', side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await wire.poll('FMP stock')
        row = dict(ticker='TEST', url='https://example.com', headline='News', published_at=100)
        with patch.object(api, '_is_authed', return_value=True), patch.object(live_tape,'market_news',wire):
            old = (await read())['article_version']
            await poll([row],101)
            full = await read(old)
            self.assertEqual(full['articles'][0]['headline'],'News')
            await poll([row],102)
            same = await read(full['article_version'])
            self.assertTrue(same['unchanged'])
            self.assertNotIn('articles',same)
            self.assertEqual(same['sources']['FMP stock']['checked_at'],102)
            await poll([],86501)
            expired = await read(full['article_version'])
            self.assertEqual(expired['articles'],[])
            with patch.object(live_tape,'market_news',MarketNews(None)):
                self.assertEqual((await read(expired['article_version']))['articles'],[])

    def setUp(self):
        self.registry=Registry();api.register_routes(self.registry)
        self.route=self.registry.routes['/api/trading/stream']
    def request(self,token='',query=b''):
        return Request({'type':'http','method':'GET','path':'/api/trading/stream',
            'query_string':query,'headers':[(b'cookie',('wt_session='+token).encode())]})
    async def test_unauthenticated_request_cannot_start_worker(self):
        with patch.dict(os.environ,{'DASHBOARD_PASSWORD':'test-only-signing-secret'}), patch('analysis.live_tape.live_tape.ensure_started',new_callable=AsyncMock) as start:
            response=await self.route(self.request())
            self.assertEqual(response.status_code,401);start.assert_not_awaited()
    async def test_invalid_symbol_cannot_start_worker(self):
        with patch.dict(os.environ,{'DASHBOARD_PASSWORD':'test-only-signing-secret'}):
            with patch('analysis.live_tape.live_tape.ensure_started',new_callable=AsyncMock) as start:
                response=await self.route(self.request(api._session_token('test'),b'symbol=%3Cscript%3E'))
                self.assertEqual(response.status_code,400);start.assert_not_awaited()
    async def test_disabled_frame_is_honest_and_expiry_ends_stream(self):
        with patch.dict(os.environ,{'DASHBOARD_PASSWORD':'test-only-signing-secret','WATCHTOWER_LIVE_TAPE':''}):
            request=self.request(api._session_token('test'),b'symbol=SPY')
            with patch.object(request,'is_disconnected',new_callable=AsyncMock,return_value=False):
                response=await self.route(request)
                self.assertEqual(response.headers['x-accel-buffering'],'no')
                iterator=response.body_iterator
                payload=json.loads((await anext(iterator)).split('data: ')[1])
                self.assertEqual(payload['state'],'disabled')
                self.assertFalse(payload['enabled']);self.assertEqual(payload['parity_status'],'unverified')
                with patch.object(api,'_is_authed',return_value=False):
                    self.assertIn('event: auth',await anext(iterator))
                with self.assertRaises(StopAsyncIteration):await anext(iterator)
    async def test_short_reference_route_authorizes_and_batches_valid_symbols(self):
        route=self.registry.routes['/api/trading/short-references']
        with patch('analysis.short_side.scanner_short_references',return_value={'APUS':{'interest_shares':0}}) as read:
            with patch.object(api,'_is_authed',return_value=False):
                self.assertEqual((await route(self.request(query=b'symbols=APUS'))).status_code,401)
            with patch.object(api,'_is_authed',return_value=True):
                for query in (b'',b'symbols=APUS,../',('symbols='+','.join('A'+str(i) for i in range(101))).encode()):
                    self.assertEqual((await route(self.request(query=query))).status_code,400)
                read.assert_not_called()
                response=await route(self.request(query=b'symbols=APUS,APUS'))
                self.assertEqual(json.loads(response.body)['APUS']['interest_shares'],0)
                read.assert_called_once_with(['APUS'])

    async def test_country_uses_matching_profile_and_preserves_missing(self):
        route = self.registry.routes['/api/trading/profile-country']
        with patch.dict(os.environ, {'FMP_API_KEY':'test'}), patch('requests.get') as get:
            with patch.object(api, '_is_authed', return_value=False):
                self.assertEqual((await route(self.request(query=b'symbol=ABC'))).status_code, 401)
            with patch.object(api, '_is_authed', return_value=True):
                self.assertEqual((await route(self.request(query=b'symbol=../'))).status_code, 400)
                get.assert_not_called()
                rows = [{'symbol':'OTHER','country':'US'}, {'symbol':'ABC','country':'SG','exchange':'NASDAQ'}]
                get.return_value.json.return_value = rows
                response = await route(self.request(query=b'symbol=ABC'))
                self.assertEqual(json.loads(response.body), {'ticker':'ABC','country':None,
                                 'profile_country':'SG','basis':'unverified'})
                rows.pop()
                response = await route(self.request(query=b'symbol=ABC'))
                self.assertIsNone(json.loads(response.body)['country'])
                get.side_effect = TimeoutError()
                self.assertEqual((await route(self.request(query=b'symbol=ABC'))).status_code, 503)

    async def test_assets_are_allowlisted(self):
        request=self.request();request.scope['path_params']={'asset':'../.env'}
        response=await self.registry.routes['/dashboard/trading-assets/{asset}'](request)
        self.assertEqual(response.status_code,404)

    async def test_retained_mover_has_current_quote_after_leaving_and_zero_volume_is_preserved(self):
        from datetime import datetime
        from analysis.live_tape import live_tape,ET
        session=datetime.now(ET).date().isoformat()
        route=self.registry.routes['/api/trading/mover-log']
        request=self.request(query=b'band=preferred')
        with patch.object(api,'_is_authed',return_value=False):
            self.assertEqual((await route(request)).status_code,401)
        hit=dict(ticker='RUN',price=4,first_sequence=1,sequence=2)
        with patch.object(api,'_is_authed',return_value=True),patch.dict(live_tape.book.focus.session_names,{'preferred':{'RUN':hit}}), \
             patch.object(live_tape.book,'session',session),patch.object(live_tape.book,'rows',{'RUN':{'price':3.8,'market_at':6}}), \
             patch.object(live_tape.book,'day_volume',return_value={'volume':0,'volume_market_at':6}):
            result=json.loads((await route(request)).body)
            self.assertEqual(result['rows'][0]['price'],4)
            self.assertEqual(result['quotes']['RUN']['price'],3.8)
            self.assertEqual(result['quotes']['RUN']['volume'],0)

    async def test_volume_sort_covers_whole_session_and_missing_is_last(self):
        from datetime import datetime
        from analysis.live_tape import live_tape, ET
        book=live_tape.book
        route=self.registry.routes['/api/trading/mover-log']
        hits={f'T{i}':dict(ticker=f'T{i}',first_sequence=i+1,sequence=i+1) for i in range(45)}
        hits['T1']['volume']=42
        def volume(ticker,now):
            i=int(ticker[1:])
            return {'volume':None if i in (1,2) else i,'volume_market_at':None}
        async def page(params):
            return json.loads((await route(self.request(query=b'band=preferred'+params))).body)
        with patch.object(api,'_is_authed',return_value=True), patch.dict(book.focus.session_names,preferred=hits), \
             patch.object(book,'session',datetime.now(ET).date().isoformat()), patch.object(book,'day_volume',side_effect=volume):
            ranked=await page(b'&sort=volume&direction=descending')
            self.assertEqual([r['ticker'] for r in ranked['rows'][:4]],['T44','T43','T1','T42'])
            self.assertEqual(ranked['next'],40)
            self.assertEqual(len(ranked['quotes']),40)
            tail=await page(b'&sort=volume&direction=descending&before=40')
            self.assertEqual(tail['rows'][-1]['ticker'],'T2')
            asc=await page(b'&sort=volume&direction=ascending')
            self.assertEqual(asc['rows'][0]['ticker'],'T0')
            self.assertEqual((await page(b''))['rows'][:3],list(hits.values())[:3])

    async def test_first_burst_stream_skips_old_hits_filters_and_sends_new_hit_once(self):
        from analysis.live_tape import TapeBook,live_tape
        book=TapeBook()
        old=dict(ticker='OLD',sequence=1,price=2,received_at=100,market_at=100)
        book.burst_events.append(old)
        book.burst_sequence=1
        req=self.request(query=b"band=one_to_twenty&view=leaders&bursts=1&hide_etfs=1")
        def snap(*a,**k):return {'scanner':{'one_to_twenty':{'leaders':{'rows':[]}}},'sent_at':100}
        with patch.object(live_tape,'book',book),patch.object(api,'_is_authed',return_value=True), \
             patch.object(req,'is_disconnected',new_callable=AsyncMock,return_value=False), \
             patch.object(live_tape,'ensure_started',new_callable=AsyncMock),patch.object(live_tape,'snapshot',side_effect=snap):
            stream=(await self.route(req)).body_iterator
            async def frame():return json.loads((await anext(stream)).split('data: ')[1])
            self.assertNotIn('first_bursts',await frame())
            book.etf_symbols={'ETF'}
            for seq,t,p in [(2,'QXL',2.46),(3,'ETF',2),(4,'OUT',22)]:
                book.burst_sequence=seq
                book.burst_events.append({**old,'ticker':t,'sequence':seq,'price':p})
            self.assertEqual([x['ticker'] for x in (await frame())['first_bursts']],['QXL'])
            self.assertNotIn('first_bursts',await frame())
            await stream.aclose()

    async def test_leaders_can_observe_moving_now_in_the_same_stream(self):
        row = dict(ticker="APUS", market_at=35, price=5, move_1m=7, security_type="CS")
        group = {"leaders": {"rows": []}, "fresh": {"rows": [{**row, "unrelated": 3}],
                 "total": 2, "omitted": 1}}
        request = self.request(query=b"band=preferred&view=leaders&movers=1&hide_etfs=1")
        with patch.object(api, "_is_authed", return_value=True), \
             patch.object(request, "is_disconnected", new_callable=AsyncMock, return_value=False), \
             patch("analysis.live_tape.live_tape.ensure_started", new_callable=AsyncMock), \
             patch("analysis.live_tape.live_tape.snapshot", return_value={"scanner": {"preferred": group}}) as snap:
            response = await self.route(request)
            frame = json.loads((await anext(response.body_iterator)).split("data: ")[1])
            snap.assert_called_once_with(None, ex_etf_band="preferred")
            result = frame["scanner"]["preferred"]
            self.assertEqual(result["fresh"], {"rows": [row], "omitted": 1, "total": 2})
            self.assertEqual(result["leaders"], group["leaders"])
            await response.body_iterator.aclose()

    async def test_scoped_stream_keeps_selected_view_and_health(self):
        with patch.dict(os.environ,{'DASHBOARD_PASSWORD':'test-only-signing-secret','WATCHTOWER_LIVE_TAPE':''}):
            for band, view in [('broader','companies'), ('one_to_twenty','leaders'), ('one_to_twenty','fresh')]:
                request=self.request(api._session_token('test'),f'band={band}&view={view}'.encode())
                with patch.object(request,'is_disconnected',new_callable=AsyncMock,return_value=False):
                    response=await self.route(request)
                    payload=json.loads((await anext(response.body_iterator)).split('data: ')[1])
                    self.assertEqual(set(payload['scanner']),{band})
                    expected={view,'warming','missing_day_reference'}
                    if view=='fresh':expected.add('recent_movers')
                    self.assertEqual(set(payload['scanner'][band]),expected)
                    self.assertIn('recording',payload)
                    self.assertNotIn('alerts',payload)
                    await response.body_iterator.aclose()

if __name__=='__main__':unittest.main()
