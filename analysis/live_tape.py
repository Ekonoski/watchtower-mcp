"""Single-process, opt-in stock trade stream for the discretionary trading UI.

No orders, automatic entries, or reinterpretation of old scans.
Generated alerts are journaled server-side for later scanner comparison.
Run one owning process per Massive stock connection allowance. A second owner
can disconnect the first; enabling this is an explicit operational decision.
"""
import asyncio
import json
import logging
import math
import os
import time
from array import array
from collections import deque
from bisect import bisect_right
from functools import lru_cache
from datetime import datetime
from zoneinfo import ZoneInfo
from analysis.scanner_focus import ScannerFocus
from analysis.scanner_inputs import AggregateWindows, float_reading, rvol_reading
from analysis.scanner_reference_data import Providers, ReferenceLoader, baseline_for

ET = ZoneInfo('America/New_York')
log = logging.getLogger(__name__)

# Massive's stocks reference marks 57–60 as short-sale restriction status.
# They can accompany an otherwise regular, odd-lot or extended-hours print.
_DISPLAY_TRADE_CODES = frozenset({0, 12, 14, 37, 41, 57, 58, 59, 60})


@lru_cache(maxsize=16)
def _session_minute(minute):
    return datetime.fromtimestamp(minute * 60, ET).date().isoformat()


def _linux_memory_kib():
    """Linux process and cgroup breakdown; missing accounting files are omitted."""
    fields={}
    try:
        with open('/proc/self/status') as handle:
            for line in handle:
                key,_,value=line.partition(':')
                if key in ('VmRSS','RssAnon','RssFile','VmHWM'):
                    fields[key]=int(value.split()[0])
    except (OSError,ValueError,IndexError):
        pass
    try:
        with open('/sys/fs/cgroup/memory.stat') as handle:
            for line in handle:
                key,value=line.split()
                if key in ('anon','file','kernel','sock'):
                    fields['cgroup_'+key]=int(value)//1024
    except (OSError,ValueError):
        pass
    return fields


class StockConnectionLimit(Exception):
    """Massive explicitly refused another stock-stream owner."""


def finite(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


class TapeBook:
    """Builds causal observed-trade windows; unknown windows stay unknown."""
    def __init__(self, alert_sink=None):
        self.alert_sink=alert_sink
        self.started_ns=time.time_ns()
        self.window_generation=0
        self.continuations=None
        self.day_bars = {}
        self.day_bar_session = None
        self.rows = {}
        self.history = {}
        self.previous_close = {}
        self.previous_close_session=None
        self.alerts = deque(maxlen=150)
        self.lags = deque(maxlen=2000)
        self.last_message_at = None
        self.last_event_at = None
        self.session = None
        self.version = 0
        self.invalid = 0
        self.out_of_order = 0
        self.dropped_symbols = 0
        self.alert_total = 0
        self.warm_since = None
        self.cooled = {}
        self.trade_sequence = {}
        self.burst_windows = {}
        self.burst_events = deque(maxlen=128)
        self.news_warming = {}
        self.burst_sequence = 0
        self.filtered_conditions = 0
        self.volume_state = {}
        self.snapshot_volumes = {}
        self.security_types = {}
        self.etf_symbols = set()
        self.focus = ScannerFocus()
        self.aggregate_windows = AggregateWindows()
        self.observed_highs = {}
        self.high_references = {}
        self.float_references = {}
        self.market_caps = {}
        self.volume_profiles = {}
        self.rest_volume_windows = {}
        self.volume_lookup_errors = {}
        self.deferred_references = set()
        self.reference_errors = {}

    def apply_references(self,result):
        ticker=result['ticker']
        if result.get('float') or ticker not in self.float_references:
            self.float_references[ticker]=result.get('float')
        if result.get('security_type'):
            self.security_types[ticker]=result['security_type']
        self.market_caps[ticker]=result.get('market_cap')
        history=result.get('history')
        if history:
            # Live RVOL reads only prefix differences. Keep disk and provider records intact.
            profile=history.copy()
            profile.pop('mean_minute_volume',None)
            profile['mean_cumulative_volume']=array('d',history['mean_cumulative_volume'])
            self.volume_profiles[ticker]=profile
        else:
            self.volume_profiles.pop(ticker,None)
        self.reference_errors[ticker]=result.get('errors',{})

    def expire_volume_profiles(self,target):
        self.volume_profiles={ticker:profile for ticker,profile in self.volume_profiles.items()
                              if profile['target_session']==target}

    def security_type(self,ticker):
        return self.security_types.get(ticker) or ('ETF' if ticker in self.etf_symbols else None)

    def reference_context(self,ticker,now):
        current=self.aggregate_windows.aligned_reading(ticker,now)
        rest=self.rest_volume_windows.get(ticker)
        if (rest and rest['received_at']<=now and 0<=now-rest['as_of']<=75 and
            (not current or not current['complete'] or rest['as_of']>=current['as_of'])):
            current=rest
        baseline=baseline_for(self.volume_profiles.get(ticker),current['as_of']) if current else None
        rv=rvol_reading(current,baseline,now)
        errors=self.reference_errors.get(ticker,{})
        if not current:
            rv.update(label='No window',reason='No observed five-minute aggregate window for this ticker since connection')
        elif now-current['as_of']>75:
            rv.update(status='unavailable',ratio=None,percent=None,label='Stale',reason='Completed-minute volume window is stale (>75 seconds)')
        elif not current['complete']:
            rv.update(label='Warming',reason='Waiting for five full minutes of uninterrupted aggregate coverage ending on a minute boundary')
        elif not baseline:
            deferred='Reference load deferred at the session symbol limit' if ticker in self.deferred_references else None
            rv.update(label='No baseline',reason=errors.get('history') or errors.get('loader') or deferred or 'Current volume is observed. The matching 14-session baseline is unavailable.')
        elif baseline['mean_volume']==0:
            rv.update(label='Zero baseline',reason='Mean historical volume in this five-minute window is zero. A ratio is undefined.')
        if not self.volume_profiles.get(ticker) and (errors.get('history') or errors.get('loader')):
            rv.update(label='No baseline',reason=errors.get('history') or errors['loader'])
        failed=self.volume_lookup_errors.get(ticker)
        if failed and 0<=now-failed[0]<=75 and rv['status']!='available':
            rv['reason']+=' · Minute-bar lookup: '+failed[1]
        f=float_reading(self.float_references.get(ticker),now)
        kind=self.security_type(ticker)
        if kind=='ETF':
            f={'status':'not_applicable','label':'ETF · N/A','reason':'ETF shares; the common-stock free-float measure does not apply',
               'source':'Massive ticker classification','qualifies_under_20m':None}
        elif f['status']=='unavailable' and errors.get('float'):
            f['reason']=errors['float']
        return {'security_type':kind,'float_reference':f,
                'rvol_5m':rv,'reference_errors':dict(self.reference_errors.get(ticker,{})),
                'inputs_observed_at':now}

    def reset_windows(self, new_session=False):
        self.window_generation+=1
        # A disconnect is a history hole, not a quiet market.
        self.history.clear()
        self.cooled.clear()
        self.warm_since = None
        self.trade_sequence.clear()
        self.burst_windows.clear()
        self.burst_events.clear()
        self.news_warming.clear()
        self.focus.reset(new_session)
        self.aggregate_windows.reset()
        self.observed_highs.clear()
        for row in self.rows.values():
            row.update(move_1m=None,move_5m=None,move_10m=None)

    def ingest(self, event, received_at=None):
        now = time.time() if received_at is None else received_at
        if event.get('ev') == 'A':
            self.aggregate_windows.ingest(event,now)
            # Aggregates can recover a day rank independently of the live trade stream.
            # They must never
            # overwrite the faster trade price or its timestamp.
            stamp=finite(event.get('e'));symbol=event.get('sym');volume=finite(event.get('av'))
            old=self.volume_state.get(symbol,{}) if isinstance(symbol,str) else {}
            if (isinstance(symbol,str) and 0<len(symbol)<=16 and stamp
                and stamp/1000<=now+2 and now-stamp/1000<=60
                and volume is not None and volume>=0 and not event.get('otc')
                and stamp/1000>=old.get('market_at',0)):
                self.volume_state[symbol]={'value':volume,'market_at':stamp/1000}
                close, prior = finite(event.get('c')), self.previous_close.get(symbol)
                day = _session_minute(int(stamp // 60000))
                if day == self.previous_close_session and close and close > 0 and prior and prior > 0:
                    if self.day_bar_session != day:
                        self.day_bars, self.day_bar_session = {}, day
                    if stamp/1000 >= self.day_bars.get(symbol, {}).get('market_at', 0):
                        self.day_bars[symbol] = dict(ticker=symbol, price=close, market_at=stamp/1000,
                            chg_pct=(close/prior-1)*100, price_kind='Second aggregate close', move_1m=None, move_5m=None)
            return False
        if event.get('ev') != 'T' or event.get('x') == 62:
            return False
        # Explicit display subset, not SIP official-last reconstruction.
        # Includes timely extended-hours Form T and odd lots; excludes late,
        # average-price, cancelled, corrected and unknown-condition prints.
        condition_list=event.get('c') or [0]
        if not isinstance(condition_list,list) or not all(isinstance(c,int) for c in condition_list):
            self.invalid+=1
            return False
        codes=set(condition_list)
        if not codes.issubset(_DISPLAY_TRADE_CODES):
            self.filtered_conditions+=1
            return False
        symbol=event.get('sym');sequence=finite(event.get('q'))
        stamp=finite(event.get('t'))
        participant=finite(event.get('pt'))
        if participant and stamp and stamp-participant>2000:
            self.filtered_conditions+=1
            return False
        size=finite(event.get('ds',event.get('s')))
        if (sequence is None or not isinstance(symbol,str) or not 0<len(symbol)<=16
            or not stamp or stamp/1000>now+2 or now-stamp/1000>60
            or size is None or size<=0):
            self.invalid+=1
            return False
        day=_session_minute(int(stamp // 60000))
        if self.session and day<self.session:
            self.out_of_order+=1
            return False
        if day==self.session and sequence<=self.trade_sequence.get(symbol,-1):
            self.out_of_order+=1
            return False
        accepted=self._ingest_price({'ev':'A','sym':symbol,'e':stamp,
            'c':event.get('p'),'o':event.get('p'),'h':event.get('p'),'l':event.get('p'),
            'v':event.get('ds',event.get('s'))},now)
        if accepted:
            self.trade_sequence[symbol]=sequence
            self.rows[symbol]['conditions']=sorted(codes)
            self.rows[symbol]['price_kind']='Observed trade (includes odd lots / extended hours)'
        return accepted

    def _ingest_price(self, event, received_at=None):
        now = time.time() if received_at is None else received_at
        if event.get('ev') != 'A' or event.get('otc'):
            return False
        symbol = event.get('sym')
        price, stamp = finite(event.get('c')), finite(event.get('e'))
        if not isinstance(symbol, str) or not symbol or len(symbol) > 16 or not price or price <= 0 or not stamp:
            self.invalid += 1
            return False
        market = stamp / 1000
        if market > now + 2 or now - market > 60:
            # Do not admit a delayed feed into the current-move list.
            self.invalid += 1
            return False
        day = _session_minute(int(market // 60))
        if self.session != day:
            if self.previous_close_session is not None and self.previous_close_session!=day:
                self.previous_close.clear()
            self.rows.clear()
            self.reset_windows(new_session=True)
            self.alerts.clear()
            self.session = day
        old = self.rows.get(symbol)
        if old and market < old['market_at']:
            self.out_of_order += 1
            return False
        if not old and len(self.rows) >= 15000:
            self.dropped_symbols += 1
            return False
        self.last_message_at = now
        self.last_event_at = max(market, self.last_event_at or market)
        # Signed clock difference, not network latency. Clock skew is visible.
        self.lags.append((now-market)*1000)
        if self.warm_since is None:
            self.warm_since = market
        h = self.history.get(symbol)
        previous_trade = h[-1] if h else None
        if h is None:
            h = self.history[symbol] = deque()
        bar=(market, price, finite(event.get('h')) or price,
             finite(event.get('l')) or price, finite(event.get('o')) or price, finite(event.get('v')))
        # Coalesce intra-second history, but expose the latest price immediately.
        # Keep the FIRST event's open; timestamps remain actual last events.
        if h and int(h[-1][0])==int(market):
            last=h[-1];h[-1]=(market,price,max(last[2],bar[2]),min(last[3],bar[3]),last[4],(last[5] or 0)+(bar[5] or 0))
        else:h.append(bar)
        while len(h)>1 and h[1][0] < market-610:
            h.popleft()
        def move(seconds):
            if market-self.warm_since < seconds:
                return None
            # A reference must be known by the start of the window. Do not
            # turn an unobserved / inactive window into a zero percent move.
            index=bisect_right(h,market-seconds,key=lambda x:x[0])-1
            ref=h[index] if index>=0 else None
            if ref is None or market-seconds-ref[0] > 15:
                return None
            return (price/ref[1]-1)*100
        if previous_trade and market-previous_trade[0] >= 60:
            self.burst_windows[symbol] = [market, previous_trade[1], 0, 0]
        burst = self.burst_windows.get(symbol)
        if burst is not None:
            if market-burst[0] > 10:
                del self.burst_windows[symbol]
            else:
                burst[2] += 1
                burst[3] += bar[5] or 0
                if burst[2]>=3 and burst[3]>=1000 and 1<=price<=20 and price>=burst[1]*1.03-1e-10:
                    self.burst_sequence += 1
                    self.burst_events.append(dict(sequence=self.burst_sequence, ticker=symbol,
                        market_at=market, received_at=now, price=price, prior_price=burst[1],
                        trades=burst[2], shares=burst[3]))
                    del self.burst_windows[symbol]
        prev = self.previous_close.get(symbol)
        old_high=self.observed_highs.get(symbol)
        ref=self.high_references.get(symbol) or {}
        # A later snapshot cannot establish a breakout on an earlier trade.
        ref_high=ref.get('high') if ref.get('session')==day and ref.get('as_of',float('inf'))<=market else None
        known_before=max([v for v in (old_high,ref_high) if v is not None],default=None)
        self.observed_highs[symbol]=max(price,old_high or price)
        row={'ticker':symbol,'price':price,'market_at':market,'received_at':now,
             'chg_pct':(price/prev-1)*100 if prev and prev>0 else None,
             'volume':None,'volume_second':h[-1][5],
             'move_1m':move(60),'move_5m':move(300),'move_10m':move(600),
             'known_high':max(price,known_before or price),
             'new_known_high':price>known_before if known_before is not None else None,
             'high_reference_at':ref.get('as_of') if ref_high is not None else None,
             'hod_coverage':'unverified: observed trades and any dated provider daily high; not a qualified HOD alert'}
        self.rows[symbol]=row
        self.focus.observe(row, now)
        # News lookup only. The Moving now threshold and alerts stay independent.
        waking = burst is not None and market-burst[0] <= 10 and price >= burst[1]*1.01
        if 1 <= price <= 20 and (waking or (row["move_1m"] or 0) >= 1) and 0 <= now-market <= 15:
            self.news_warming[symbol] = market
        for seconds,field,threshold in ((300,'move_5m',5),(600,'move_10m',10)):
            change=row[field]
            if change is None:
                continue
            side='up' if change>=threshold else 'down' if change<=-threshold else None
            previous=old.get(field) if old else None
            crossed=previous is None or (side=='up' and previous<threshold) or (side=='down' and previous>-threshold)
            key=(symbol,seconds,side)
            if side and crossed and market-self.cooled.get(key,0)>=60:
                self.cooled[key]=market
                self.alert_total+=1
                alert={'id':self.alert_total,'ticker':symbol,'direction':side,
                    'label':f'{threshold}% / {seconds//60}m','move_pct':change,
                    'price':price,'market_at':market,'received_at':now,
                    'threshold_pct':threshold,'window_seconds':seconds,'cooldown_seconds':60,
                    'warm_since':self.warm_since,'reference_context':self.reference_context(symbol,now)}
                self.alerts.appendleft(alert)
                if self.alert_sink:self.alert_sink(alert)
        self.version+=1
        return True

    def day_volume(self, ticker, now):
        vol=self.volume_state.get(ticker) or {}
        fallback=self.snapshot_volumes.get(ticker)
        if fallback and fallback['minute_start']>vol.get('market_at',0):
            vol=fallback
        if vol and _session_minute(int(vol['market_at']//60))!=_session_minute(int(now//60)):
            vol={}
        return {'volume':vol.get('value'),'volume_market_at':vol.get('market_at'),
                'volume_source':vol.get('source','Massive live aggregate') if vol else None}

    def with_volume(self, r, now):
        return {**r,**self.day_volume(r['ticker'],now),
                'volume_5m':self.aggregate_windows.reading(r['ticker'],now),
                **self.reference_context(r['ticker'],now)}

    def scanner_snapshot(self, now, *, ex_etf_band=None):
        # Ranking needs only price/moves and observed volume. Resolve expensive
        # historical references for retained rows, not all 15,000 tracked names.
        # Only active rows can enter the volume ranking. Retained rows in
        # every family get their own volume and reference data below.
        rows=[{**r,'volume_5m':self.aggregate_windows.reading(r['ticker'],now)}
              if 0 <= now-r['market_at'] <= 15 else r for r in self.rows.values()]
        day = datetime.fromtimestamp(now, ET).date().isoformat()
        day_rows = dict(self.day_bars) if self.day_bar_session == day else {}
        if self.session == day:
            for trade in self.rows.values():
                old = day_rows.get(trade['ticker'])
                if old is None:
                    prior = self.previous_close.get(trade['ticker'])
                    day_rows[trade['ticker']] = trade if trade['chg_pct'] is not None or not prior else {
                        **trade, 'chg_pct': (trade['price']/prior-1)*100}
        day_pool = day_rows.values()
        if ex_etf_band is not None:
            rows = [r for r in rows if self.security_type(r['ticker']) != 'ETF']
            day_pool = [r for r in day_pool if self.security_type(r['ticker']) != 'ETF']
        scanner=self.focus.views(rows,now,day_rows=day_pool,band_only=ex_etf_band)
        enriched={}
        for group in scanner.values():
            for family in ('leaders','companies','fresh','focus','volume'):
                for i,row in enumerate(group[family]['rows']):
                    ticker=row['ticker']
                    if family in ('leaders','companies'):
                        cache_key = ('day', ticker)
                        if cache_key not in enriched:
                            enriched[cache_key] = self.with_volume(row, now)
                            trade = self.rows.get(ticker) if self.session == day else None
                            if trade and row['price_kind'] in ('Second aggregate close','Minute snapshot') and trade['market_at'] >= row['market_at']:
                                enriched[cache_key].update(tape_price=trade['price'], tape_at=trade['market_at'])
                        group[family]['rows'][i] = enriched[cache_key]
                        continue
                    if ticker not in enriched:enriched[ticker]=self.with_volume(self.rows[ticker],now)
                    # Focus-only hold fields must survive enrichment.
                    group[family]['rows'][i]={**row,**enriched[ticker]}
        if self.continuations:
            for band in scanner:
                scanner[band]['continuation'] = (self.continuations.views[band] if ex_etf_band is None
                    else self.continuations.band_view(band, security_type=self.security_type))
        return {'scanner':scanner,'session_date':self.session,'tracked_count':len(self.rows),
                'market_at':self.last_event_at,'received_at':self.last_message_at,
                'warm_seconds':max(0,now-self.warm_since) if self.warm_since else 0}

    def snapshot(self, now=None, selected=None, scanner=None):
        now=time.time() if now is None else now
        active=[r for r in self.rows.values() if now-r['market_at']<=15]
        active.sort(key=lambda r:(abs(r['move_1m']) if r['move_1m'] is not None else -1,
                                  r['volume_second'] or 0),reverse=True)
        lags=sorted(self.lags)
        enriched={}
        def with_volume(r):
            if r['ticker'] in enriched:return enriched[r['ticker']]
            result=self.with_volume(r,now)
            enriched[r['ticker']]=result
            return result
        selected_row=self.rows.get(selected)
        if self.day_bar_session == datetime.fromtimestamp(now, ET).date().isoformat():
            fallback = self.day_bars.get(selected)
            if fallback and (not selected_row or (now-selected_row['market_at'] > 15 and fallback['market_at'] > selected_row['market_at'])):
                selected_row = fallback
        if scanner is None:
            scanner = self.scanner_snapshot(now)['scanner']
        return {'version':self.version,'sent_at':now,'session_date':self.session,
                'chart_generation':f'{self.started_ns}:{self.window_generation}',
                'scanner': scanner,
                'received_at':self.last_message_at,'market_at':self.last_event_at,
                'rows':[with_volume(r) for r in active[:100]],'active_count':len(active),'omitted_count':max(0,len(active)-100),
                'tracked_count':len(self.rows),'alerts':list(self.alerts),
                'alerts_omitted':max(0,self.alert_total-len(self.alerts)),
                'lag_p50_ms':lags[len(lags)//2] if lags else None,
                'lag_p95_ms':lags[min(len(lags)-1,int(len(lags)*.95))] if lags else None,
                'lag_sample_count':len(lags),'invalid_events':self.invalid,
                'out_of_order':self.out_of_order,'dropped_symbols':self.dropped_symbols,'filtered_conditions':self.filtered_conditions,
                'warm_seconds':max(0,now-self.warm_since) if self.warm_since else 0,
                'selected':with_volume(selected_row) if selected_row else None,'history':list(self.history.get(selected,[]))}


class LiveTape:
    def __init__(self):
        self.book=TapeBook()
        self.task=None
        self.state='disabled'
        self.reason='Streaming is not enabled. Saved scans are not a live substitute.'
        self.reference_status='unavailable'
        self.reference_at=None
        self.reference_task=None
        self.scanner_reference_task=None
        self.volume_recovery_task=None
        self.float_catalog_task=None
        self.company_catalog_task=None
        self.float_catalog_status={'status':'not started'}
        self.float_catalog_attempt_at=None
        self.scanner_loader=None
        self.scanner_frame=None
        self.scanner_frame_at=0
        self.scanner_frame_generation=None
        self.ex_etf_frames={}
        self.selected=None
        self.news_context=None
        self.news_task=None
        self.market_news=None
        self.market_news_task=None
        self.journal=None

    def enabled(self):
        return os.getenv('WATCHTOWER_LIVE_TAPE','').lower() in ('1','true','yes')

    async def ensure_started(self):
        if self.enabled() and self.task is None:
            from analysis.scanner_journal import ScannerJournal
            self.journal=ScannerJournal()
            self.book.alert_sink=lambda alert:self.journal.record('alert',alert,alert['received_at'])
            self.journal.task=asyncio.create_task(self.journal.run(self))
            self.task=asyncio.create_task(self._run())

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
        # Market-wide headlines use independent HTTP feeds and stay running
        # if Massive permanently refuses the stock socket.
        if self.market_news_task and not self.market_news_task.done():
            self.market_news_task.cancel()
            try:await self.market_news_task
            except asyncio.CancelledError:pass
        if self.journal and self.journal.task:
            self.journal.stopping=True
            try:await asyncio.wait_for(asyncio.shield(self.journal.task),timeout=15)
            except asyncio.TimeoutError:
                log.error('Scanner journal shutdown timed out; pending rows are not guaranteed durable')

    def connection_event(self, state):
        if self.journal:self.journal.record('connection',{'state':state,'reason':self.reason,
            'warm_since':self.book.warm_since,'market_at':self.book.last_event_at})

    async def refresh_market_snapshot(self, key):
        while self.enabled():
            await self.seed_references(key)
            await asyncio.sleep(60)

    async def seed_references(self, key):
        import requests
        def fetch():
            r=requests.get('https://api.polygon.io/v2/snapshot/locale/us/markets/stocks/tickers',
                           headers={'Authorization':'Bearer '+key},timeout=25)
            r.raise_for_status()
            return r.json().get('tickers',[])
        try:
            rows=await asyncio.to_thread(fetch)
            prev={r['ticker']:finite((r.get('prevDay') or {}).get('c')) for r in rows if r.get('ticker')}
            if not any(v and v > 0 for v in prev.values()):
                raise ValueError('Market snapshot has no positive prior closes')
            now = time.time()
            session = datetime.fromtimestamp(now, ET).date().isoformat()
            bars = dict(self.book.day_bars) if self.book.day_bar_session == session else {}
            volumes={}
            for record in rows:
                ticker = record.get('ticker')
                minute = record.get('min') or {}
                start, close, prior = finite(minute.get('t')), finite(minute.get('c')), prev.get(ticker)
                updated=finite(record.get('updated'))
                day_volume=finite((record.get('day') or {}).get('v'))
                if ticker and start and updated and 0<start/1000<=updated/1e9<=now and day_volume is not None and day_volume>=0:
                    if _session_minute(int(start//60000))==session and _session_minute(int(updated//60_000_000_000))==session:
                        volumes[ticker]={'market_at':updated/1e9,'minute_start':start/1000,'value':day_volume,'source':'Massive snapshot day volume'}
                if not (ticker and start and close and close > 0 and prior and prior > 0):
                    continue
                # Minute windows may be partial. Use their start as a conservative price timestamp.
                stamp = start / 1000
                if stamp > now or datetime.fromtimestamp(start / 1000, ET).date().isoformat() != session:
                    continue
                if ticker in bars and bars[ticker]['market_at'] >= stamp:
                    continue
                bars[ticker] = dict(ticker=ticker, price=close, market_at=stamp, chg_pct=(close/prior-1)*100,
                                    price_kind='Minute snapshot', move_1m=None, move_5m=None)
            self.book.snapshot_volumes=volumes
            self.book.day_bars, self.book.day_bar_session = bars, session
            self.book.previous_close={k:v for k,v in prev.items() if v and v>0}
            self.book.previous_close_session=datetime.fromtimestamp(time.time(),ET).date().isoformat()
            # The snapshot update timestamp is not the time its high printed.
            # Keep it as a dated reference, never backdate a new-high signal.
            for row in rows:
                high=finite((row.get('day') or {}).get('h'));updated=finite(row.get('updated'))
                if row.get('ticker') and high and high>0 and updated:
                    at=updated/1e9  # Full-market snapshot updated is Unix ns.
                    if 0<=time.time()-at<=86400:
                        self.book.high_references[row['ticker']]={'high':high,'as_of':at,
                            'session':datetime.fromtimestamp(at,ET).date().isoformat()}
            self.reference_status='available'
            self.reference_at=time.time()
        except Exception as exc:
            detail=(type(exc).__name__+': '+str(exc)).replace(key,'[REDACTED]')
            log.warning('Live tape reference fetch failed: %s',detail)
            self.reference_status='unavailable: '+detail

    async def _run(self):
        try:
            await self._stream()
        finally:
            self.connection_event('worker_stopped')
            for task in (self.reference_task,self.scanner_reference_task,self.volume_recovery_task,self.float_catalog_task,self.company_catalog_task,self.news_task):
                if task and not task.done():
                    task.cancel()
                    try:await task
                    except asyncio.CancelledError:pass

    async def refresh_company_catalog(self):
        focus = self.book.focus
        def fetch():
            symbols = set()
            names = []
            for kind in ('CS', 'ADRC'):
                rows = self.scanner_loader.provider.pages(
                    'https://api.massive.com/v3/reference/tickers?market=stocks&locale=us&active=true'
                    f'&type={kind}&limit=1000')
                matching = {r['ticker'] for r in rows if r.get('type') == kind and r.get('ticker')}
                if not matching:
                    raise ValueError(f'Empty {kind} catalog')
                symbols.update(matching)
                names.extend((r['ticker'],r['name']) for r in rows if r.get('ticker') in matching and r.get('name'))
            from analysis.market_news import issuer_index
            return symbols,issuer_index(names)
        while self.enabled():
            try:
                symbols,issuers = await asyncio.to_thread(fetch)
                if self.market_news and self.market_news.issuers != issuers:
                    self.market_news.issuers = issuers
                    self.market_news.changed()
                focus.company_symbols = symbols
                focus.company_catalog = {'status':'available', 'as_of':time.time(), 'count':len(symbols)}
                delay = 21600
            except Exception as exc:
                focus.company_catalog = {**focus.company_catalog, 'status':'unavailable', 'error':str(exc)}
                delay = 300
            try:
                rows=await asyncio.to_thread(self.scanner_loader.provider.pages,
                    'https://api.massive.com/v3/reference/tickers?market=stocks&locale=us&active=true&type=ETF&limit=1000')
                symbols={r['ticker'] for r in rows if r.get('type')=='ETF' and r.get('ticker')}
                if not symbols:raise ValueError('Empty ETF catalog')
                self.book.etf_symbols=symbols
            except Exception as exc:
                log.warning('ETF classification refresh unavailable: %s',exc)
                delay=min(delay,300)
            await asyncio.sleep(delay)

    async def load_selected_news(self):
        while self.enabled():
            ticker=self.selected
            if ticker and time.time()-self.news_context.rows.get(ticker,{}).get('checked_at',0)>=60:
                try:
                    observations = []
                    await asyncio.to_thread(self.news_context.fetch,ticker,observations)
                    updated = False
                    for row in observations:
                        if row['published_at'] >= time.time()-86400:
                            source = f"{row['provider']} selected {row['kind']}"
                            updated |= self.market_news.store(source,
                                {**row,'ticker':ticker,'provider':source,'initial_load':False})
                    if updated:self.market_news.changed()
                except Exception as exc:log.warning('Selected-symbol news unavailable: %s',exc)
            await asyncio.sleep(1)

    async def seed_float_catalog(self):
        self.float_catalog_attempt_at=time.time()
        self.float_catalog_status={'status':'loading'}
        try:
            result=await asyncio.to_thread(self.scanner_loader.provider.load_float_catalog)
            persistence=await asyncio.to_thread(self.scanner_loader.persist_catalog,result)
            for ticker,record in result['records'].items():
                old=self.book.float_references.get(ticker)
                if (not old or old.get('catalog_only') or
                    record['effective_at']>old.get('effective_at',0) or
                    result['received_at']-old.get('received_at',0)>86400):
                    self.book.float_references[ticker]=record
            self.float_catalog_status={'status':'available','received_at':result['received_at'],
                'record_count':len(result['records']),'invalid_count':len(result['invalid']),
                'invalid':result['invalid'],'persistence':persistence,
                'scope':'Provider catalog; corporate-action checks pending per stock'}
        except Exception as exc:
            self.float_catalog_status={'status':'unavailable','reason':str(exc)}
            log.warning('Float catalog load failed: %s',exc)

    def news_candidates(self, now):
        band = 'one_to_twenty'
        self.book.news_warming = {ticker: stamp for ticker, stamp in self.book.news_warming.items()
                                  if 0 <= now-stamp <= 60}
        # Lower numbers get priority. A short-lived run survives between browser frames.
        priorities = dict.fromkeys(self.book.news_warming, 2)
        filtered_at, filtered = self.ex_etf_frames.get(band, (0, None))
        for stamp, frame in ((self.scanner_frame_at, self.scanner_frame), (filtered_at, filtered)):
            if frame and 0 <= now-stamp < 15:
                group = frame.get(band, {})
                for family in ('leaders', 'companies'):
                    for row in group.get(family, {}).get('rows', [])[:10]:
                        priorities[row['ticker']] = 1
        for hit in self.book.focus.recent_movers(band, now):
            priorities[hit['ticker']] = 0
        for hit in self.book.burst_events:
            if 0 <= now-hit['market_at'] <= 300:
                priorities[hit['ticker']] = 0
        return priorities

    def displayed_reference_names(self,now):
        group=(self.scanner_frame or {}).get('one_to_twenty',{}) if 0<=now-self.scanner_frame_at<15 else {}
        leaders=group.get('leaders',{}).get('rows',[])
        movers=group.get('fresh',{}).get('rows',[])
        return list(dict.fromkeys(([self.selected] if self.selected else [])+
                    [r['ticker'] for r in [*leaders[:10],*movers[:10],*leaders,*movers]]))

    async def recover_volume_windows(self):
        provider=self.scanner_loader.provider
        attempted=set();last_end=None
        async def fetch(ticker,end):
            try:
                result=await asyncio.to_thread(provider.completed_volume,ticker,end)
                self.book.rest_volume_windows[ticker]=result
                self.book.volume_lookup_errors.pop(ticker,None)
            except Exception as exc:
                self.book.volume_lookup_errors[ticker]=(end,str(exc))
        while self.enabled():
            now=time.time();end=int(now-4)//60*60
            if last_end!=end:
                attempted.clear();last_end=end
                self.book.rest_volume_windows={k:v for k,v in self.book.rest_volume_windows.items() if now-v['as_of']<=75}
                self.book.volume_lookup_errors={k:v for k,v in self.book.volume_lookup_errors.items() if now-v[0]<=75}
            stamp=datetime.fromtimestamp(end,ET)
            if stamp.weekday()<5 and 245<=stamp.hour*60+stamp.minute<=1200:
                batch=[]
                for ticker in self.displayed_reference_names(now):
                    profile=self.book.volume_profiles.get(ticker)
                    if ticker in attempted or not profile or profile['target_session']!=stamp.date().isoformat():continue
                    live=self.book.aggregate_windows.aligned_reading(ticker,now)
                    if live and live['complete'] and live['as_of']>=end:continue
                    batch.append(ticker);attempted.add(ticker)
                    if len(batch)>=4:break
                if batch:await asyncio.gather(*(fetch(t,end) for t in batch))
            await asyncio.sleep(1)

    def memory_counters(self):
        """Count retained windows by their lengths, without traversing individual events."""
        book=self.book
        return {'symbols':len(book.rows),'trade_seconds':sum(map(len,book.history.values())),
                'volume_seconds':sum(map(len,book.aggregate_windows.bars.values())),
                'rvol_profiles':len(book.volume_profiles),
                'session_names_by_band':{k:len(v) for k,v in book.focus.session_names.items()},
                'journal_pending_bytes':self.journal.pending_bytes if self.journal else None}

    async def load_scanner_references(self):
        loader=self.scanner_loader
        next_memory_sample=0
        while self.enabled():
            if time.monotonic()>=next_memory_sample:
                next_memory_sample=time.monotonic()+1800
                counters=self.memory_counters()
                counters.update(await asyncio.to_thread(_linux_memory_kib))
                log.info("Scanner memory sample (KiB for memory fields): %s",counters)
            now=time.time();target=datetime.fromtimestamp(now,ET).date().isoformat()
            catalog_day=datetime.fromtimestamp(loader.provider.float_catalog_at,ET).date().isoformat() if loader.provider.float_catalog_at else None
            if (catalog_day!=target and now-(self.float_catalog_attempt_at or 0)>1800
                and (self.float_catalog_task is None or self.float_catalog_task.done())):
                self.float_catalog_task=asyncio.create_task(self.seed_float_catalog())
            candidates=sorted((r for r in self.book.rows.values() if 0<=now-r['market_at']<=15 and 1<=r['price']<=20),
                              key=lambda r:r.get('chg_pct') or 0,reverse=True)
            names=list(dict.fromkeys(self.displayed_reference_names(now)+[r['ticker'] for r in candidates[:30]]))
            group=(self.scanner_frame or {}).get('one_to_twenty',{}) if 0<=now-self.scanner_frame_at<15 else {}
            leaders={r['ticker'] for r in group.get('leaders',{}).get('rows',[])[:10]}
            if target!=loader.target:
                self.book.expire_volume_profiles(target)
            loader.request(names,target,now,leaders=leaders)
            self.book.deferred_references=loader.deferred
            if not loader.pending:
                loader.status='idle';await asyncio.sleep(2);continue
            ticker=loader.pending.pop(0);loader.attempted[ticker]=now;loader.status='loading '+ticker
            try:
                result=await asyncio.to_thread(loader.fetch_one,ticker,target)
                loader.loaded[ticker]={'errors':result.get('errors')}
                if result.get('errors'):loader.errors[ticker]=result['errors']
                else:loader.errors.pop(ticker,None)
                self.book.apply_references(result)
            except Exception as exc:
                loader.errors[ticker]={'loader':str(exc)}
                self.book.reference_errors[ticker]=loader.errors[ticker]
                log.warning('Scanner reference load failed for %s: %s',ticker,exc)
            await asyncio.sleep(1)

    async def _stream(self):
        import websockets
        key=os.getenv('POLYGON_API_KEY') or os.getenv('MASSIVE_API_KEY')
        if not key:
            self.state='unavailable';self.reason='Market-data credential unavailable.';return
        self.reference_task=asyncio.create_task(self.refresh_market_snapshot(key))
        self.scanner_loader=ReferenceLoader(Providers(key,os.getenv('FMP_API_KEY')),
            cache_dir=os.getenv('WATCHTOWER_SCANNER_REFERENCE_CACHE'))
        from analysis.scanner_news import NewsContext
        from analysis.market_news import MarketNews
        news_provider = Providers(key,os.getenv('FMP_API_KEY'))
        self.market_news = MarketNews(news_provider)
        self.news_context = NewsContext(news_provider,self.market_news.attributed_symbols)
        self.market_news_task = asyncio.create_task(self.market_news.run(self.book, self.news_candidates))
        self.company_catalog_task = asyncio.create_task(self.refresh_company_catalog())
        self.news_task=asyncio.create_task(self.load_selected_news())
        self.scanner_reference_task=asyncio.create_task(self.load_scanner_references())
        self.volume_recovery_task=asyncio.create_task(self.recover_volume_windows())
        backoff=2
        # Old and new Railway deployments can overlap despite one replica.
        # Allow one delayed attempt during startup. Persistent contention and
        # later competing owners still stop the socket instead of fighting.
        handoff_deadline = time.monotonic() + 120 if os.getenv('RAILWAY_DEPLOYMENT_ID') else None
        while self.enabled():
            self.state='connecting';self.reason='Connecting to real-time stock trades.'
            self.book.reset_windows()
            self.connection_event('connecting')
            try:
                async with websockets.connect('wss://socket.massive.com/stocks',
                    ping_interval=20,ping_timeout=20,open_timeout=15,max_size=16*1024*1024,max_queue=32) as ws:
                    await ws.send(json.dumps({'action':'auth','params':key}))
                    subscribed=False
                    next_yield=time.monotonic()+0.01
                    while self.enabled():
                        try:
                            async with asyncio.timeout(10):
                                raw=await ws.recv()
                        except asyncio.TimeoutError:
                            self.state='quiet';self.reason='Connection open; no market messages in 10 seconds.'
                            continue
                        now=time.time()
                        for event in json.loads(raw):
                            if event.get('ev')=='status':
                                status=event.get('status','')
                                message=str(event.get('message') or status).replace(key,'[REDACTED]')
                                if status=='max_connections' or 'maximum number of websocket connections exceeded' in message.lower():
                                    raise StockConnectionLimit(message)
                                if status=='auth_success' and not subscribed:
                                    await ws.send(json.dumps({'action':'subscribe','params':'T.*,A.*'}))
                                    subscribed=True;self.state='warming';self.reason='Waiting for real-time trade events.'
                                    self.connection_event('subscribed')
                                elif status in ('auth_failed','not_authorized','error') or 'not authorized' in message.lower():
                                    self.state='unavailable'
                                    self.reason=str(event.get('message') or status).replace(key,'[REDACTED]')
                                    self.connection_event('unavailable')
                                    return  # Never compete with another owning process.
                            elif self.book.ingest(event,now):
                                self.state='receiving';self.reason='Receiving raw stock trades; Warrior speed parity is not yet verified.'
                                backoff=2
                        # A busy receive buffer must not starve browser frames.
                        if time.monotonic()>=next_yield:
                            await asyncio.sleep(0)
                            next_yield=time.monotonic()+0.01
            except asyncio.CancelledError:
                raise
            except StockConnectionLimit as exc:
                self.state='unavailable'
                self.reason=str(exc)
                if handoff_deadline is None or time.monotonic()>handoff_deadline:
                    self.connection_event('unavailable')
                    return
                handoff_deadline=None
                self.reason+=' Waiting 45 seconds for deployment handoff before one retry.'
                self.connection_event('handoff_wait')
                await asyncio.sleep(45)
                continue
            except Exception as exc:
                detail=(type(exc).__name__+': '+str(exc)).replace(key,'[REDACTED]')
                log.warning('Stock stream disconnected: %s',detail)
                self.state='disconnected';self.reason='Stock stream disconnected: '+detail
                self.connection_event('disconnected')
            await asyncio.sleep(backoff)
            backoff=min(60,backoff*2)

    def snapshot(self, selected=None, *, ex_etf_band=None):
        # A scanner-only window must not clear the desk's selected news ticker.
        if selected:
            self.selected=selected
        # Browser tabs request frames every 250ms. Share the fleet-wide
        # ranking across those readers, but read each selected tape right now.
        now=time.time()
        generation=(self.book.session,self.book.window_generation)
        if (self.scanner_frame is None or generation!=self.scanner_frame_generation
                or not 0 <= now-self.scanner_frame_at < 0.25):
            self.scanner_frame=self.book.scanner_snapshot(now)['scanner']
            self.scanner_frame_at=now
            self.scanner_frame_generation=generation
        scanner = self.scanner_frame
        if ex_etf_band is not None:
            # Reuse this band's filtered ranks across clients for the same source frame.
            stamp, filtered = self.ex_etf_frames.get(ex_etf_band, (None, None))
            if stamp != self.scanner_frame_at:
                filtered = self.book.scanner_snapshot(now, ex_etf_band=ex_etf_band)['scanner']
                self.ex_etf_frames[ex_etf_band] = (self.scanner_frame_at, filtered)
            scanner = filtered
        result=self.book.snapshot(now,selected=selected,scanner=scanner)
        result['scanner_as_of']=self.scanner_frame_at
        result.update(state=self.state,reason=self.reason,enabled=self.enabled(),
                      market_news_revision=self.market_news.revision if self.market_news else None,
                      recording=self.journal.status() if self.journal else {'state':'not started'},
                      selected_reference={'ticker':selected,'market_cap':self.book.market_caps.get(selected),
                                          **self.book.reference_context(selected,time.time())} if selected else None,
                      reference_status=self.reference_status,reference_at=self.reference_at,
                      scanner_reference_status=self.scanner_loader.diagnostics() if self.scanner_loader else {'status':'not started'},
                      float_catalog_status=self.float_catalog_status,
                      news=self.news_context.reading(selected,time.time()) if self.news_context and selected else {'status':'unavailable','articles':[]},
                      parity_status='unverified',source='Massive T.* prices; A.* cumulative volume',
                      level2_available=False,quote_available=False)
        return result


live_tape=LiveTape()
