import unittest
from analysis.scanner_focus import ScannerFocus
from analysis.live_tape import TapeBook


def row(ticker='OLD', stamp=1000, price=5, change=15, move=4):
    return dict(ticker=ticker, market_at=stamp, price=price, chg_pct=change, move_1m=move)


class FocusTests(unittest.TestCase):
    def test_day_rows_keep_a_subsecond_move_and_first_seen_order_until_next_session(self):
        focus=ScannerFocus()
        focus.observe(row('BRIEF',stamp=1000.1))
        focus.observe(row('BRIEF',stamp=1000.2,move=-1))
        focus.observe(row('SECOND',stamp=1000.3))
        for stamp in range(1001,1601):
            focus.observe(row('SECOND',stamp=stamp))
        self.assertEqual(focus.recent_movers('preferred',1600)[0]['ticker'],'SECOND')
        self.assertEqual(len(focus.session_updates['preferred']),500)
        focus.reset()
        self.assertEqual(list(focus.session_names['preferred']),['BRIEF','SECOND'])
        self.assertEqual(focus.session_names['preferred']['BRIEF']['first_at'],1000.1)
        self.assertEqual(focus.session_names['preferred']['SECOND']['market_at'],1600)
        focus.reset(new_session=True)
        self.assertFalse(focus.session_names['preferred'])
        self.assertFalse(focus.session_updates['preferred'])

    def test_recent_movers_hold_only_qualifying_hits_in_each_band(self):
        focus=ScannerFocus()
        focus.observe(row('DAY', move=1))
        focus.observe(row('LATE'), received_at=1016)
        focus.observe(row('FIRST', price=2, move=3))
        focus.observe(row('NEXT', stamp=1001))
        focus.observe(row('FIRST', stamp=1010, price=2.5, move=1))
        focus.observe(row('NEXT', stamp=1200, price=21, move=6))
        focus.reset()
        hits=focus.recent_movers('one_to_twenty',1299)
        self.assertEqual([(h['ticker'],h['price'],h['market_at']) for h in hits],
                         [('FIRST',2,1000),('NEXT',5,1001)])
        self.assertEqual([h['ticker'] for h in focus.recent_movers('one_to_twenty',1300)],['NEXT'])
        self.assertEqual(focus.recent_movers('one_to_twenty',1301),[])
        self.assertEqual(focus.recent_movers('all',1301)[0]['market_at'],1200)

    def test_one_to_twenty_includes_endpoints_before_ranking(self):
        rows = [row(str(p), price=p, change=gain, move=gain) for p, gain in
                [(0.99, 90), (1, 30), (2.99, 20), (20, 10), (20.01, 80)]]
        bands = ScannerFocus().views(rows, 1000, limit=3)
        for view in ('leaders', 'fresh'):
            self.assertEqual([r['price'] for r in bands['one_to_twenty'][view]['rows']], [1, 2.99, 20])
            self.assertEqual([r['price'] for r in bands['broader'][view]['rows']], [20])

    def test_company_leaders_filter_before_limit_and_keep_broad_view(self):
        focus=ScannerFocus()
        focus.company_symbols={'FGI'}
        rows=[row('ETF', change=40),row('FGI', change=12.29)]
        group=focus.views(rows,1000,limit=1)['broader']
        self.assertEqual(group['leaders']['rows'][0]['ticker'],'ETF')
        self.assertEqual(group['companies']['rows'][0]['ticker'],'FGI')

    def test_price_filter_precedes_cap(self):
        rows=[row(str(i), price=30, change=100+i) for i in range(150)]+[row('TARGET')]
        result=ScannerFocus().views(rows, 1000, limit=100)
        self.assertEqual(result['preferred']['leaders']['rows'][0]['ticker'], 'TARGET')
        self.assertEqual(result['all']['leaders']['omitted'], 51)

    def test_pullback_survives_next_to_new_arrival(self):
        focus=ScannerFocus();focus.observe(row())
        pullback=row(stamp=1020, change=8, move=-2);focus.observe(pullback)
        newcomer=row('NEW', stamp=1020);focus.observe(newcomer)
        result=focus.views([pullback,newcomer], 1020)['preferred']['focus']['rows']
        self.assertEqual([r['ticker'] for r in result], ['NEW','OLD'])
        self.assertEqual(result[1]['attention_state'],'holding')
        self.assertEqual(result[1]['hold_remaining_seconds'],280)
        self.assertEqual(result[1]['move_1m'],-2)

    def test_failed_mover_expires_without_refresh_on_decline(self):
        focus=ScannerFocus();focus.observe(row())
        failure=row(stamp=1299, change=-10, move=-5);focus.observe(failure)
        self.assertEqual(focus.views([failure],1299)['preferred']['focus']['total'],1)
        self.assertEqual(focus.views([failure],1301)['preferred']['focus']['total'],0)

    def test_stale_price_is_not_live_momentum(self):
        focus=ScannerFocus();focus.observe(row())
        views=focus.views([row()],1020)['preferred']
        self.assertEqual(views['fresh']['total'],0)
        self.assertEqual(views['leaders']['rows'][0]['market_at'],1000)
        self.assertTrue(views['focus']['rows'][0]['stale'])

    def test_unknown_reference_not_assumed_zero(self):
        focus=ScannerFocus();unknown=row(change=None,move=None);focus.observe(unknown)
        views=focus.views([unknown],1000)['preferred']
        for key in ('fresh','leaders','focus'):self.assertEqual(views[key]['total'],0)
        self.assertEqual(views['warming'],1)
        self.assertEqual(views['missing_day_reference'],1)

    def test_return_after_expiry_is_new_arrival(self):
        focus=ScannerFocus();focus.observe(row());focus.observe(row(stamp=1400))
        self.assertEqual(focus.views([row(stamp=1400)],1400)['preferred']['focus']['rows'][0]['first_seen'],1400)

    def test_reconnect_clears_attention(self):
        book=TapeBook();book.focus.observe(row());book.reset_windows()
        self.assertEqual(book.focus.views([row()],1000)['preferred']['focus']['total'],0)

    def test_real_ingest_populates_views(self):
        book=TapeBook();book.previous_close['TEST']=4
        base=1793104800
        for i in range(61):
            book.ingest(dict(ev='T',sym='TEST',p=5 if i<60 else 5.2,t=(base+i)*1000,
                             s=100,q=i+1,c=[12]),base+i+.1)
        result=book.snapshot(base+60.1)['scanner']['preferred']
        self.assertEqual(result['leaders']['rows'][0]['ticker'],'TEST')
        self.assertEqual(result['fresh']['rows'][0]['ticker'],'TEST')
        self.assertEqual(result['focus']['rows'][0]['first_seen'],base)


if __name__=='__main__':unittest.main()
