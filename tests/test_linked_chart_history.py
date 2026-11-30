from datetime import datetime
import unittest
from unittest.mock import patch
from analysis.linked_charts import chart_history, _history, ET


class ChartHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_never_includes_open_bar_or_following_day(self):
        now = datetime(2026, 12, 1, 7, 0, 7, tzinfo=ET)
        cutoff = int(now.replace(minute=59, hour=6, second=0).timestamp())
        def row(t):
            return dict(t=t*1000, o=1, h=2, l=1, c=2, v=100, vw=1.75)
        _history.cache_clear()
        with patch('analysis.linked_charts.Providers.pages', return_value=[row(cutoff-10), row(cutoff)]) as get:
            data=await chart_history('SPY','intraday',now)
            self.assertEqual(data['bars'],[[cutoff-10,1,2,1,2,100]])
            self.assertEqual(data['cutoff'],cutoff)
            get.assert_called_once()
            self.assertIn('range/10/second',get.call_args.args[0])
        with patch('analysis.linked_charts.Providers.pages',return_value=[row(cutoff),row(cutoff+60)]) as get:
            data=await chart_history('SPY','vwap',now)
            self.assertEqual(data['bars'],[[cutoff,1,2,1,2,100,1.75]])
            self.assertIn('range/1/minute',get.call_args.args[0])
        _history.cache_clear()
        with patch('analysis.linked_charts.Providers.pages',return_value=[row(cutoff-86400),row(cutoff)]):
            data=await chart_history('SPY','daily',now)
            self.assertEqual([r[0] for r in data['bars']],['2026-11-30'])
        with self.assertRaises(ValueError):
            await chart_history('../','intraday',now)

    async def test_failure_is_retryable(self):
        _history.cache_clear()
        now=datetime(2026,12,1,8,0,tzinfo=ET)
        with patch('analysis.linked_charts.Providers.pages', side_effect=[RuntimeError('unavailable'),[]]):
            with self.assertRaises(RuntimeError):
                await chart_history('SPY','daily',now)
            result=await chart_history('SPY','daily',now)
            self.assertEqual(result['bars'],[])

    async def test_five_minute_prior_sessions_exclude_today_and_overnight(self):
        now = datetime(2026, 12, 1, 8, tzinfo=ET)
        stamps = [datetime(2026, 11, 30, hour, tzinfo=ET) for hour in (3, 4, 19, 20)] + [now]
        rows = [dict(t=int(t.timestamp())*1000,o=1,h=2,l=1,c=2,v=100) for t in stamps]
        _history.cache_clear()
        with patch('analysis.linked_charts.Providers.pages', return_value=rows) as get:
            result = await chart_history('APUS', 'prior5m', now)
            self.assertIn('/5/minute/2026-11-01/2026-11-30', get.call_args.args[0])
            self.assertEqual([r[0] for r in result['bars']], [int(t.timestamp()) for t in stamps[1:3]])

