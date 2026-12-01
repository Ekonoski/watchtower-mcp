"""Observed-stream discovery views, independent of entry signals and charts.

Thresholds are descriptive defaults, not Warrior rules or validated trades.
No news, float, or historical RVOL is inferred from price movement.
"""

from collections import deque

PRICE_BANDS = {'preferred': (3, 8), 'broader': (3, 20), 'one_to_twenty': (1, 20), 'all': (0, float('inf'))}
MOVING_NOW_MIN_PCT = 3
MOVING_NOW_MAX_AGE = 15


class ScannerFocus:
    def __init__(self, hold_seconds=300):
        self.hold_seconds = hold_seconds
        self.attention = {}
        self.recent_by_band = {band: {} for band in PRICE_BANDS}
        self.session_names = {band: {} for band in PRICE_BANDS}
        self.session_updates = {band: deque(maxlen=500) for band in PRICE_BANDS}
        self.hit_sequence = 0
        self.company_symbols = set()
        self.company_catalog = {'status':'loading'}

    def reset(self, new_session=False):
        self.attention.clear()
        if new_session:
            for hits in self.recent_by_band.values():
                hits.clear()
            for band in PRICE_BANDS:
                self.session_names[band].clear()
                self.session_updates[band].clear()

    def observe(self, row, received_at=None):
        change, move = row.get('chg_pct'), row.get('move_1m')
        reasons = []
        if change is not None and change >= 10:
            reasons.append('day gain at least 10%')
        if move is not None and move >= MOVING_NOW_MIN_PCT:
            reasons.append('one-minute rise at least 3%')
            stamp = row['market_at']
            if received_at is None or received_at - stamp <= MOVING_NOW_MAX_AGE:
                hit = {key: row[key] for key in ('ticker', 'market_at', 'price', 'move_1m')}
                for band, (low, high) in PRICE_BANDS.items():
                    if low <= row['price'] <= high:
                        self.recent_by_band[band][row['ticker']] = hit
                        self._retain_hit(band,hit,received_at if received_at is not None else stamp)
        if reasons:
            ticker, stamp = row['ticker'], row['market_at']
            old = self.attention.get(ticker)
            first = old['first_seen'] if old and stamp-old['last_qualified'] <= self.hold_seconds else stamp
            self.attention[ticker] = dict(first_seen=first, last_qualified=stamp, reasons=reasons)

    def _retain_hit(self,band,hit,observed_at):
        ticker=hit['ticker']
        names=self.session_names[band]
        previous=names.get(ticker)
        # Keep the first print even when a move reverses before a browser frame.
        # Group repeated qualifying prints in the same second into one update.
        if previous and int(hit['market_at'])==int(previous['market_at']):
            return
        self.hit_sequence+=1
        event={**hit,'observed_at':observed_at,'sequence':self.hit_sequence}
        self.session_updates[band].appendleft(event)
        names[ticker]={**event,'first_at':previous['first_at'] if previous else observed_at,
                       'first_sequence':previous['first_sequence'] if previous else self.hit_sequence}

    def recent_movers(self, band, now):
        # A disconnect clears rolling returns. Already observed hits still expire on their original clock.
        hits = self.recent_by_band[band]
        for ticker in [ticker for ticker, hit in hits.items() if now - hit['market_at'] >= self.hold_seconds]:
            del hits[ticker]
        return [hit for hit in hits.values() if hit['market_at'] <= now]

    def views(self, rows, now, limit=100, day_rows=None, band_only=None):
        self.attention = {t: a for t, a in self.attention.items()
                          if 0 <= now-a['last_qualified'] <= self.hold_seconds}
        result = {}
        for band, (low, high) in PRICE_BANDS.items():
            if band_only is not None and band != band_only:
                continue
            eligible = [r for r in rows if low <= r['price'] <= high]
            active = [r for r in eligible if 0 <= now-r['market_at'] <= MOVING_NOW_MAX_AGE]
            day_pool = rows if day_rows is None else day_rows
            leaders = sorted((r for r in day_pool if low <= r['price'] <= high and r['market_at'] <= now
                              and r.get('chg_pct') is not None and r['chg_pct'] > 0),
                             key=lambda r: (-r['chg_pct'], r['ticker']))
            fresh = sorted((r for r in active if r.get('move_1m') is not None and r['move_1m'] >= MOVING_NOW_MIN_PCT),
                           key=lambda r: (-r['move_1m'], r['ticker']))
            volume = sorted((r for r in active if (r.get('volume_5m') or {}).get('volume') is not None
                             and 0 <= now-r['volume_5m']['as_of'] <= 15),
                            key=lambda r: (-r['volume_5m']['volume'],r['ticker']))
            focus = []
            for r in eligible:
                a = self.attention.get(r['ticker'])
                if a:
                    focus.append({**r, **a, 'hold_remaining_seconds': max(0, self.hold_seconds-(now-a['last_qualified'])),
                                  'stale': now-r['market_at'] > 15,
                                  'attention_state': 'holding' if r['market_at'] > a['last_qualified'] else 'qualified'})
            focus.sort(key=lambda r: (-r['first_seen'], r['ticker']))
            def capped(items):
                return {'rows': items[:limit], 'total': len(items), 'omitted': max(0, len(items)-limit)}
            result[band] = {'leaders': capped(leaders), 'fresh': capped(fresh), 'focus': capped(focus),
                            'companies': {**capped([r for r in leaders if r['ticker'] in self.company_symbols]),
                                          'catalog': self.company_catalog},
                            'volume': capped(volume),
                            'warming': sum(r.get('move_1m') is None for r in active),
                            'missing_day_reference': sum(r.get('chg_pct') is None for r in active)}
        return result
