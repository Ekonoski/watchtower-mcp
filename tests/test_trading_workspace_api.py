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
                self.assertEqual(json.loads(response.body), {'ticker':'ABC','country':'SG'})
                rows.pop()
                response = await route(self.request(query=b'symbol=ABC'))
                self.assertIsNone(json.loads(response.body)['country'])
                get.side_effect = TimeoutError()
                self.assertEqual((await route(self.request(query=b'symbol=ABC'))).status_code, 503)

    async def test_assets_are_allowlisted(self):
        request=self.request();request.scope['path_params']={'asset':'../.env'}
        response=await self.registry.routes['/dashboard/trading-assets/{asset}'](request)
        self.assertEqual(response.status_code,404)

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
