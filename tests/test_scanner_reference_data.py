import json
import asyncio
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timedelta
from unittest.mock import patch

from analysis.scanner_reference_data import (ET,Providers,ReferenceLoader,normalize_massive_float,
    build_profile,baseline_for,normalize_fmp_float)
from analysis.scanner_inputs import AggregateWindows,float_reading
from analysis.live_tape import TapeBook,LiveTape


class ReferenceTests(unittest.TestCase):
    def test_missing_float_and_etf_are_distinct(self):
        book=TapeBook();book.etf_symbols={'BEX'}
        f=book.reference_context('BEX',self.now)
        self.assertEqual(f['security_type'],'ETF')
        self.assertEqual(f['float_reference']['status'],'not_applicable')
        self.assertEqual(book.reference_context('UNKNOWN',self.now)['float_reference']['status'],'unavailable')
        record=normalize_fmp_float([{'symbol':'ABC','date':'2026-10-30','floatShares':234567}], 'ABC',self.now)
        self.assertEqual(float_reading(record,self.now)['status'],'review')
        self.assertIsNone(float_reading(record,self.now)['qualifies_under_20m'])
        with self.assertRaises(ValueError):
            normalize_fmp_float([{'symbol':'ABC','date':'2026-10-30','outstandingShares':234567}], 'ABC',self.now)

    def test_sparse_rest_window_recovers_after_restart_and_expires(self):
        end=int(datetime(2026,11,2,7,5,tzinfo=ET).timestamp())
        p=Providers('fixture')
        response={'status':'OK','adjusted':False,'ticker':'TEST','resultsCount':1,
                  'results':[{'t':(end-120)*1000,'v':500}]}
        with patch.object(p,'get',return_value=response),patch('analysis.scanner_reference_data.time.time',return_value=end+6):
            recovered=p.completed_volume('TEST',end)
        book=TapeBook();book.rest_volume_windows['TEST']=recovered;book.volume_profiles['TEST']=self.profile()
        self.assertIsNone(book.reference_context('TEST',end+5)['rvol_5m']['ratio'])
        rv=book.reference_context('TEST',end+7)['rvol_5m']
        self.assertEqual(rv['ratio'],500/rv['baseline']['mean_volume'])
        self.assertIsNone(book.reference_context('TEST',end+76)['rvol_5m']['ratio'])
        for bad in [dict(response,status='DELAYED'),dict(response,resultsCount=2),dict(response,ticker='WRONG')]:
            with patch.object(p,'get',return_value=bad),self.assertRaises(ValueError):p.completed_volume('TEST',end)

    def test_reference_priority_follows_actual_display(self):
        s=LiveTape();s.selected='PICK';s.scanner_frame_at=self.now
        s.scanner_frame={'one_to_twenty':{'leaders':{'rows':[{'ticker':'LOW','price':1.20}]},
                                       'fresh':{'rows':[{'ticker':'FAST','price':1.10}]}}}
        self.assertEqual(s.displayed_reference_names(self.now),['PICK','LOW','FAST'])
        self.assertEqual(s.displayed_reference_names(self.now+25),['PICK'])

    def setUp(self):
        self.target='2026-11-02'
        start=datetime(2026,10,13)
        self.sessions=[(start+timedelta(days=i)).date().isoformat() for i in range(18)
                       if (start+timedelta(days=i)).weekday()<5]
        self.assertEqual(len(self.sessions),14)
        self.now=datetime(2026,11,1,15,tzinfo=ET).timestamp()

    def bars(self):
        return [{'t':int(datetime.fromisoformat(s).replace(hour=7,minute=m,tzinfo=ET).timestamp()*1000),'v':100}
                for s in self.sessions for m in range(5)]

    def profile(self):return build_profile(self.bars(),self.sessions,self.target,self.now)

    def test_dated_float_does_not_become_historical_or_outstanding(self):
        rows=[{'ticker':'TEST','effective_date':'2026-10-30','free_float':400000}]
        record=normalize_massive_float(rows,'TEST',self.now)
        self.assertEqual(float_reading(record,self.now)['value'],400000)
        self.assertEqual(float_reading(record,self.now-1)['status'],'unavailable')
        record['conflict']='Different provider values'
        self.assertIsNone(float_reading(record,self.now)['qualifies_under_20m'])
        for row in ({**rows[0],'effective_date':'2026-12-01'},
                    {'ticker':'TEST','effective_date':'2026-10-30','outstandingShares':500000}):
            with self.assertRaises(ValueError):normalize_massive_float([row],'TEST',self.now)

    def test_float_disagreement_keeps_both_values(self):
        provider=Providers('not-a-real-key','not-a-real-fmp-key')
        with patch.object(provider,'pages',return_value=[{'ticker':'TEST','effective_date':'2026-10-30','free_float':500000}]), \
             patch.object(provider,'get',return_value=[{'symbol':'TEST','floatShares':200000,'date':'2026-11-01 17:00:00','source':'https://www.sec.gov/example'}]):
            result=provider.load_float('TEST')
        self.assertEqual(result['value'],500000)
        self.assertEqual(result['alternate']['value'],200000)
        self.assertIn('conflict',result)

    def test_same_clock_across_daylight_saving_and_no_future_baseline(self):
        profile=self.profile()
        end=datetime(2026,11,2,7,5,tzinfo=ET).timestamp()
        baseline=baseline_for(profile,end)
        self.assertEqual(baseline['mean_volume'],500)
        self.assertEqual(baseline['sample_sessions'],14)
        self.assertIsNone(baseline_for(profile,end+1))
        self.assertIsNone(baseline_for(profile,end+86400))
        with self.assertRaises(ValueError):build_profile(self.bars(),self.sessions,self.sessions[-1],self.now)

    def test_missing_session_and_conflicting_duplicate_are_holes(self):
        bars=self.bars()
        with self.assertRaisesRegex(ValueError,'Entire baseline sessions'):build_profile(bars[5:],self.sessions,self.target,self.now)
        with self.assertRaisesRegex(ValueError,'Conflicting duplicate'):build_profile(bars+[{**bars[0],'v':99}],self.sessions,self.target,self.now)
        self.assertEqual(build_profile(bars+[bars[0]],self.sessions,self.target,self.now)['bar_count'],70)

    def test_pagination_failure_does_not_return_partial_history(self):
        p=Providers('fixture')
        with patch.object(p,'get',return_value={'results':[1],'next_url':'https://api.massive.com/repeat'}):
            with self.assertRaisesRegex(RuntimeError,'Repeated pagination'):p.pages('https://api.massive.com/repeat')

    def test_split_history_uses_session_shares_in_live_ratio(self):
        p=Providers('fixture')
        splits=[{'ticker':'TEST','execution_date':day,'split_from':old,'split_to':new}
                for day,old,new in [(self.target,1,2),(self.sessions[7],10,1)]]
        with patch.object(p,'pages',side_effect=[splits,self.bars()]), \
                patch('analysis.scanner_reference_data.time.time',return_value=self.now):
            profile=p.load_history('TEST',self.target,self.sessions,self.sessions[0])
        end=int(datetime(2026,11,2,7,5,tzinfo=ET).timestamp())
        self.assertEqual(baseline_for(profile,end)['mean_volume'],550)
        with patch.object(p,'get',return_value={'ticker':'TEST','status':'OK','adjusted':False,
                'resultsCount':1,'results':[{'t':(end-60)*1000,'v':1100}]}), \
                patch('analysis.scanner_reference_data.time.time',return_value=end+6):
            book=TapeBook()
            book.rest_volume_windows['TEST']=p.completed_volume('TEST',end)
        book.volume_profiles['TEST']=profile
        self.assertEqual(book.reference_context('TEST',end+7)['rvol_5m']['ratio'],2)
        with patch.object(p,'pages',return_value=[splits[0],splits[0]]),self.assertRaisesRegex(ValueError,'ambiguous'):
            p.load_history('TEST',self.target,self.sessions,self.sessions[0])

    def test_new_leader_admitted_after_background_cap(self):
        loader=ReferenceLoader(Providers('fixture'),max_symbols=1)
        loader.request(['AAA','BBB'],self.target,self.now)
        loader.request(['BBB','CCC'],self.target,self.now+1,leaders={'BBB'})
        self.assertEqual(loader.pending,['BBB','AAA'])
        self.assertEqual(loader.deferred,{'CCC'})

    def test_incomplete_split_rejects_history_without_discarding_float(self):
        p=Providers('fixture')
        with patch.object(p,'load_float',return_value={'value':100}), \
             patch.object(p,'get',return_value={'results':{'ticker':'TEST','list_date':'2020-01-01',
                                                           'market_cap':123456,'currency_name':'usd'}}), \
             patch.object(p,'pages',return_value=[{'execution_date':'2026-10-20'}]):
            result=p.load('TEST',self.target,self.sessions)
        self.assertEqual(result['float']['value'],100)
        book=TapeBook()
        book.apply_references(result)
        self.assertEqual(book.market_caps['TEST']['value'],123456)
        self.assertEqual(book.market_caps['TEST']['currency'],'usd')
        self.assertIsNone(result['history'])
        self.assertIn('Split',result['errors']['history'])

    def test_live_profiles_keep_exact_prefix_and_expire_only_other_sessions(self):
        book=TapeBook()
        profile=self.profile()
        book.apply_references({'ticker':'OLD','history':profile})
        book.apply_references({'ticker':'CURRENT','history':{**profile,'target_session':'2026-11-03'}})
        live_profile=book.volume_profiles['OLD']
        self.assertNotIn('mean_minute_volume',live_profile)
        self.assertIn('mean_minute_volume',profile)
        start=datetime.fromisoformat(self.target).replace(hour=4,tzinfo=ET).timestamp()
        for minute in range(5,961):
            end=start+minute*60
            self.assertEqual(baseline_for(profile,end),baseline_for(live_profile,end))
        book.expire_volume_profiles('2026-11-03')
        self.assertEqual(list(book.volume_profiles),['CURRENT'])

    def test_loaded_history_reaches_scanner_without_lookahead(self):
        book=TapeBook();start=datetime(2026,11,2,7,tzinfo=ET).timestamp()
        record=normalize_massive_float([{'ticker':'TEST','free_float':400000,'effective_date':'2026-10-30'}],'TEST',self.now)
        book.apply_references({'ticker':'TEST','float':record,'history':self.profile(),'errors':{}})
        book.ingest({'ev':'T','sym':'TEST','t':start*1000,'q':1,'s':100,'p':5,'c':[12]},start+.1)
        for i in range(310):
            book.ingest({'ev':'A','sym':'TEST','s':(start+i)*1000,'e':(start+i)*1000+999,'v':10},start+i+1)
        row=book.snapshot(start+310,'TEST')['selected']
        self.assertEqual(row['rvol_5m']['ratio'],6)
        self.assertEqual(row['rvol_5m']['current']['volume'],3000)  # ignores unfinished next minute
        self.assertEqual(row['rvol_5m']['current']['as_of'],start+300)
        self.assertTrue(row['float_reference']['qualifies_under_20m'])
        self.assertIsNone(book.snapshot(start+376,'TEST')['selected']['rvol_5m']['ratio'])
        self.assertEqual(book.reference_context('TEST',start+376)['rvol_5m']['label'],'Stale')
        book.reset_windows()
        self.assertEqual(book.reference_context('TEST',start+377)['rvol_5m']['label'],'No window')
        self.assertIsNone(book.snapshot(start+377,'TEST')['selected']['rvol_5m']['ratio'])

    def test_queue_cap_retry_and_cache(self):
        p=Providers('fixture');loader=ReferenceLoader(p,max_symbols=2)
        loader.request(['AAA','BBB','CCC'],self.target,self.now)
        self.assertEqual(loader.pending,['AAA','BBB']);self.assertEqual(loader.diagnostics()['deferred_count'],1)
        loader.pending.pop(0);loader.attempted['AAA']=self.now
        loader.request(['AAA'],self.target,self.now+1);self.assertNotIn('AAA',loader.pending)
        loader.request(['AAA'],self.target,self.now+1801);self.assertIn('AAA',loader.pending)
        result={'ticker':'AAA','target_session':self.target,'retrieved_at':self.now,'float':{},'history':{},'market_cap':None,'security_type':'CS','errors':{}}
        scratch=Path(__file__).resolve().parents[1]/'tmp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder,patch('analysis.scanner_reference_data.time.time',return_value=self.now+1):
            loader=ReferenceLoader(p,folder)
            with patch.object(p,'sessions_before',return_value=self.sessions),patch.object(p,'load',return_value=result) as call:
                loader.fetch_one('AAA',self.target);loader.fetch_one('AAA',self.target)
                self.assertEqual(call.call_count,1)

    def test_new_selected_stock_moves_ahead_of_queued_names(self):
        loader=ReferenceLoader(Providers('fixture'))
        loader.request(['AAA','BBB','CCC'],self.target,self.now)
        loader.request(['NEW','CCC'],self.target,self.now+1)
        self.assertEqual(loader.pending,['NEW','CCC','AAA','BBB'])

    def test_old_effective_date_is_not_stale_receipt_or_a_conflict(self):
        record=normalize_massive_float([{'ticker':'TEST','free_float':400000,'effective_date':'2026-05-01'}],'TEST',self.now)
        reading=float_reading(record,self.now)
        self.assertEqual(reading['status'],'available')
        self.assertTrue(reading['age_warning'])
        self.assertTrue(reading['qualifies_under_20m'])
        record['review_reason']='Split occurred after float measurement'
        reading=float_reading(record,self.now)
        self.assertEqual(reading['status'],'review')
        self.assertTrue(reading['reported_under_20m'])
        self.assertIsNone(reading['qualifies_under_20m'])
        record.pop('review_reason');record['checked_at']=self.now+1
        self.assertEqual(float_reading(record,self.now)['status'],'unavailable')
        self.assertIsNone(float_reading(record,self.now+86401)['qualifies_under_20m'])

    def test_bulk_float_catalog_reuses_values_but_checks_corporate_actions(self):
        provider=Providers('fixture')
        rows=[{'ticker':'TEST','free_float':400000,'effective_date':'2026-05-01'},
              {'ticker':'BAD','free_float':None,'effective_date':'2026-10-30'}]
        with patch.object(provider,'pages',return_value=rows):catalog=provider.load_float_catalog()
        self.assertEqual(len(catalog['records']),1)
        self.assertEqual(len(catalog['invalid']),1)
        self.assertEqual(float_reading(catalog['records']['TEST'],catalog['received_at'])['status'],'review')
        with patch.object(provider,'pages',return_value=[]) as calls:
            checked=provider.load_float('TEST')
        self.assertEqual(calls.call_count,1)
        self.assertIn('/reference/splits?',calls.call_args.args[0])
        self.assertNotIn('review_reason',checked)
        self.assertNotIn('catalog_only',checked)
        self.assertIn('checked_at',checked)

    def test_failed_catalog_refresh_keeps_previous_dated_catalog(self):
        provider=Providers('fixture');provider.float_catalog={'OLD':{'value':123}}
        provider.float_catalog_at=self.now
        with patch.object(provider,'pages',side_effect=RuntimeError('Pagination failed')):
            with self.assertRaises(RuntimeError):provider.load_float_catalog()
        self.assertEqual(provider.float_catalog_at,self.now)
        self.assertEqual(provider.float_catalog['OLD']['value'],123)

    def test_catalog_archive_uses_receipt_date_not_effective_date(self):
        scratch=Path(__file__).resolve().parents[1]/'tmp';scratch.mkdir(exist_ok=True)
        result={'received_at':self.now,'records':{'TEST':{'effective_date_raw':'2026-05-01','value':1000}}}
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            loader=ReferenceLoader(Providers('fixture'),folder)
            self.assertEqual(loader.persist_catalog(result)['status'],'saved')
            paths=list(Path(folder).glob('float_catalog/2026-11-01/*.json'))
            self.assertEqual(len(paths),1)
            self.assertEqual(json.loads(paths[0].read_text()),result)
            self.assertEqual(loader.persist_catalog(result)['status'],'unavailable')  # no overwrite

    def test_later_reference_cannot_rewrite_an_old_alert(self):
        book=TapeBook();start=datetime(2026,11,2,7,tzinfo=ET).timestamp()
        for i in range(302):
            book.ingest({'ev':'T','sym':'TEST','t':(start+i)*1000,'q':i+1,'s':100,
                'p':5 if i<300 else 5.5,'c':[12]},start+i+.1)
        self.assertTrue(book.alerts)
        old=book.alerts[0]
        self.assertEqual(old['reference_context']['float_reference']['status'],'unavailable')
        record=normalize_massive_float([{'ticker':'TEST','free_float':400000,'effective_date':'2026-10-30'}],'TEST',start+302)
        book.apply_references({'ticker':'TEST','float':record,'history':self.profile(),'errors':{}})
        self.assertTrue(book.snapshot(start+303,'TEST')['selected']['float_reference']['qualifies_under_20m'])
        self.assertEqual(old['reference_context']['float_reference']['status'],'unavailable')


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_day_volume_recovers_without_a_new_symbol_print(self):
        end=datetime(2026,11,30,16,39,tzinfo=ET).timestamp();stream=LiveTape()
        real={'ticker':'BEC','prevDay':{'c':8},'min':{'c':9,'t':(end-60)*1000,'av':49337},
              'day':{'v':49597},'updated':int(end*1e9)}
        with patch('requests.get') as response,patch('analysis.live_tape.time.time',return_value=end+600):
            response.return_value.json.return_value={'tickers':[real]}
            await stream.seed_references('fixture')
        book=stream.book;row=book.with_volume(book.day_bars['BEC'],end+600)
        self.assertEqual((row['volume'],row['volume_market_at']),(49597,end))
        book.volume_state['BEC']={'value':50000,'market_at':end+599}
        self.assertEqual(book.with_volume(row,end+600)['volume'],50000)
        self.assertIsNone(book.with_volume(row,end+86400)['volume'])

    async def test_background_worker_applies_result_and_stops(self):
        import time
        now=time.time();target=datetime.fromtimestamp(now,ET).date().isoformat()
        stream=LiveTape();stream.selected='TEST'
        result={'ticker':'TEST','target_session':target,'float':{'value':400000},'history':None,'errors':{}}
        p=Providers('fixture');stream.scanner_loader=ReferenceLoader(p)
        with patch.object(stream,'enabled',return_value=True), \
             patch.object(p,'sessions_before',return_value=['fixture']), \
             patch.object(p,'load_float_catalog',return_value={'records':{},'received_at':now,'invalid':[]}), \
             patch.object(p,'load',return_value=result):
            task=asyncio.create_task(stream.load_scanner_references())
            try:
                for _ in range(100):
                    if 'TEST' in stream.book.float_references:break
                    await asyncio.sleep(.01)
                self.assertEqual(stream.book.float_references['TEST']['value'],400000)
                self.assertEqual(stream.scanner_loader.diagnostics()['loaded_count'],1)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task


if __name__=='__main__':unittest.main()
