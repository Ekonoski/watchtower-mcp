import asyncio
import json
import os
import unittest
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock, MagicMock, patch

from analysis.live_tape import LiveTape


class StockHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, statuses, railway=True):
        tape = LiveTape()
        events = []
        tape.connection_event = events.append
        news = asyncio.Event()
        sockets = []
        for status, message in statuses:
            ws = AsyncMock()
            ws.recv.return_value = json.dumps([{'ev':'status', 'status':status, 'message':message}])
            connection = MagicMock()
            connection.__aenter__.return_value = ws
            sockets.append(connection)
        async with AsyncExitStack() as stack:
            enter = stack.enter_context
            enter(patch.dict(os.environ, {'WATCHTOWER_LIVE_TAPE':'1','POLYGON_API_KEY':'fixture',
                                          'RAILWAY_DEPLOYMENT_ID':'deploy' if railway else ''}))
            for name in ('refresh_market_snapshot','refresh_company_catalog','load_selected_news','load_scanner_references'):
                enter(patch.object(tape, name, new_callable=AsyncMock))
            enter(patch('analysis.market_news.MarketNews.run', new=news.wait))
            connect = enter(patch('websockets.connect', side_effect=sockets))
            sleep = enter(patch('analysis.live_tape.asyncio.sleep', new_callable=AsyncMock))
            await tape._run()
            self.assertFalse(tape.market_news_task.done())
            await tape.stop()
            self.assertTrue(tape.market_news_task.cancelled())
            return connect.call_count, [c.args for c in sleep.await_args_list], events

    async def test_overlap_retries_once_then_stops_if_slot_still_owned(self):
        refusal=('error','Maximum number of websocket connections exceeded.')
        calls, waits, events = await self.exercise([refusal,refusal])
        self.assertEqual((calls,waits),(2,[(45,)]))
        self.assertIn('handoff_wait',events)
        self.assertIn('unavailable',events)

    async def test_auth_and_non_deployment_limits_do_not_retry(self):
        for status, railway in [('auth_failed',True),('max_connections',False)]:
            calls, waits, _ = await self.exercise([(status,status)],railway)
            self.assertEqual((calls,waits),(1,[]))
