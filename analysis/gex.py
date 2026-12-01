"""
Watchtower Gamma — dealer-positioning (GEX) levels, computed in-house.

Everything the paid gamma-map products sell reduces to published math on
data we already pull nightly: per-contract GEX = gamma x OI x 100 x
spot^2 x 0.01 (dollar gamma per 1% move), calls counted positive and
puts negative under the category-standard dealers-long-calls/short-puts
convention. From the per-strike profile fall the three levels:

  call wall   strike with the largest call-side GEX — where dealer
              hedging leans AGAINST rallies (sell-into-strength supply)
  put wall    strike with the largest put-side |GEX| — hedging leans
              against declines (buy-the-dip support)
  gamma flip  spot level where NET dealer gamma crosses zero. Above it,
              hedging dampens moves (pinning tape); below it, hedging
              amplifies them (slippery tape). Found by re-pricing every
              contract's Black-Scholes gamma across a spot grid — the
              flip is a counterfactual, not a chain readout.

Honesty notes, straight from the research that motivated this module:
  - OI updates ONCE per day (overnight) for everyone, vendors included.
    These are session levels, recomputed nightly; "intraday updates"
    elsewhere are re-pricings of the same stale OI.
  - The evidence says NET-GEX SIGN is a regime label (calm vs slippery),
    not a return forecast; the sign convention is least reliable on
    speculative single names. We compute indexes + watchlist only.
  - The pinning effect is real but bps-scale (JFE 2005); modern 0DTE
    flow may flip it toward amplification near big strikes. Treat walls
    as S/R candidates to confirm on the tape, not commandments.

Results land in gex_levels (ticker, as_of) — one row per session,
stamped with iv_session_date() so late-evening runs label the right day.
"""
import logging
import math
import os
import time
from datetime import date, timedelta, timezone

log = logging.getLogger(__name__)

INDEXES = ("SPY", "QQQ", "IWM", "DIA")
# The scanner's single-name watch set (2026-08-19, Eric: "add the mega
# caps to the drift alerts"): these ride the 15-minute intraday re-price
# beside the indexes, so gamma drift alerts cover the seven charts the
# TradingView scanner watches. Same thresholds, same rate limits.
MEGACAPS = ("META", "MSFT", "AMZN", "TSLA", "GOOGL", "AAPL", "NVDA")
DRIFT_TICKERS = INDEXES + MEGACAPS
EXP_WINDOW_DAYS = 120     # gamma beyond ~4 months is noise at this grain
MAX_CONTRACTS = 6000      # safety cap per underlying
MIN_CONTRACTS = 50        # below this the chain is too thin to map
MIN_TOTAL_OI = 5000       # chain-wide OI floor — walls from less are noise
UNIVERSE_CAP = int(os.environ.get("GEX_UNIVERSE_CAP", "250"))
RISK_FREE = 0.04
# Strike x expiry grid bounds (2026-09-02): persisted per snapshot for the
# drift set only. +/-6% of spot, <= 60 DTE, cells >= $5M net — a sparse,
# few-hundred-row picture of WHERE the weight sits and in WHICH expiry.
GRID_PCT = 0.06
GRID_DTE = 60
GRID_MIN_BN = 0.005
GRID_RETENTION_DAYS = 45


def _fetch_gex_chain(ticker: str) -> tuple:
    """(spot, [{strike, exp_days, iv, oi, gamma, is_call}]) for every
    contract with OI inside the expiry window."""
    from itertools import islice
    from datetime import datetime
    from urllib.parse import quote, urlencode
    from zoneinfo import ZoneInfo
    from analysis.scanner_reference_data import Providers

    provider = Providers(os.environ.get("POLYGON_API_KEY") or os.environ.get("MASSIVE_API_KEY"))
    et_now = datetime.now(ZoneInfo("America/New_York"))
    today = et_now.date()
    # After the close, same-day expirations are dead OI — the snapshot
    # still lists them until the overnight settle, and on an OPEX Friday
    # they're the biggest piles on the board. Counting them would hand
    # Monday a map full of phantom walls.
    start = today + timedelta(days=1) if et_now.hour >= 16 else today
    query = urlencode({
        "expiration_date.gte": start.isoformat(),
        "expiration_date.lte": (today + timedelta(days=EXP_WINDOW_DAYS)).isoformat(),
        "limit": 250,
    })
    url = f"https://api.massive.com/v3/snapshot/options/{quote(ticker, safe='')}?{query}"
    spot = None
    out = []
    remaining = MAX_CONTRACTS
    seen = set()
    while url and remaining:
        if url in seen:
            raise RuntimeError("Massive options chain returned a repeated page")
        seen.add(url)
        page = provider.get(url)
        snapshots = page.get("results", [])
        if not isinstance(snapshots, list):
            raise ValueError("Massive options chain results must be a list")
        for snapshot in islice(snapshots, remaining):
            det = snapshot.get("details")
            if not det:
                continue
            if spot is None:
                spot = (snapshot.get("underlying_asset") or {}).get("price")
            oi = snapshot.get("open_interest")
            gamma = (snapshot.get("greeks") or {}).get("gamma")
            iv = snapshot.get("implied_volatility")
            strike = det.get("strike_price")
            ctype = str(det.get("contract_type", "")).lower()
            exp = str(det.get("expiration_date", ""))
            if not oi or not strike or ctype not in ("call", "put"):
                continue
            try:
                exp_days = (date.fromisoformat(exp) - today).days
            except ValueError:
                continue
            out.append({"strike": float(strike), "exp_days": max(exp_days, 0),
                        "exp": exp,
                        "iv": float(iv) if iv else None,
                        "oi": int(oi),
                        "gamma": float(gamma) if gamma is not None else None,
                        "is_call": ctype == "call"})
        remaining -= min(remaining, len(snapshots))
        url = page.get("next_url")
    return spot, out


def _bs_gamma(spot: float, strike: float, iv: float, t_years: float) -> float:
    """Black-Scholes gamma — same for calls and puts."""
    if iv <= 0 or t_years <= 0 or spot <= 0 or strike <= 0:
        return 0.0
    st = iv * math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (RISK_FREE + iv * iv / 2) * t_years) / st
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    return pdf / (spot * st)


def _net_gex_at(contracts: list, spot: float) -> float:
    """Net dealer GEX ($ per 1% move) with every contract's gamma
    re-priced at a hypothetical spot — the input to the flip search."""
    total = 0.0
    for c in contracts:
        if c["iv"] is None:
            continue
        g = _bs_gamma(spot, c["strike"], c["iv"],
                      max(c["exp_days"], 0.5) / 365.0)
        sign = 1.0 if c["is_call"] else -1.0
        total += sign * g * c["oi"] * 100.0 * spot * spot * 0.01
    return total


def compute_gex(ticker: str, fallback_spot: float = None) -> dict:
    """One underlying: walls, flip, net GEX, top strikes. {} if the chain
    is too thin or data is missing. fallback_spot covers plans where the
    chain snapshot's nested underlying quote is not populated (ours) —
    same reason options_picker always passes the close in from
    daily_prices instead of trusting underlying_asset.price."""
    spot, contracts = _fetch_gex_chain(ticker)
    if spot is None:
        spot = fallback_spot
    if spot is None or len(contracts) < MIN_CONTRACTS \
            or sum(c["oi"] for c in contracts) < MIN_TOTAL_OI:
        return {}
    per_strike: dict = {}
    call_side: dict = {}
    put_side: dict = {}
    grid: dict = {}          # (exp, strike) -> [call_g, put_g]  (2026-09-02)
    net = 0.0
    for c in contracts:
        if c["gamma"] is None:
            continue
        g = c["gamma"] * c["oi"] * 100.0 * spot * spot * 0.01
        k = c["strike"]
        cell = grid.setdefault((c.get("exp", ""), k), [0.0, 0.0])
        if c["is_call"]:
            call_side[k] = call_side.get(k, 0.0) + g
            per_strike[k] = per_strike.get(k, 0.0) + g
            cell[0] += g
            net += g
        else:
            put_side[k] = put_side.get(k, 0.0) + g
            per_strike[k] = per_strike.get(k, 0.0) - g
            cell[1] += g
            net -= g
    if not per_strike:
        return {}
    call_wall = max(call_side, key=call_side.get) if call_side else None
    put_wall = max(put_side, key=put_side.get) if put_side else None

    # Wall STRENGTH (2026-09-02, the SPXVIX-card comparison — "where the
    # strongest walls actually are"): a wall's weight, its SHARE of its
    # side's gamma, and the next-strongest strike. A wall holding half
    # the side is a fortress; 15% is a label.
    def _strength(side: dict, wall):
        if wall is None or not side:
            return None
        tot = sum(side.values()) or 1.0
        ranked = sorted(side.items(), key=lambda kv: kv[1], reverse=True)
        nxt = ranked[1] if len(ranked) > 1 else None
        return {"gex_bn": round(side[wall] / 1e9, 3),
                "share": round(side[wall] / tot, 3),
                "next_strike": nxt[0] if nxt else None,
                "next_bn": round(nxt[1] / 1e9, 3) if nxt else None}
    cw_strength = _strength(call_side, call_wall)
    pw_strength = _strength(put_side, put_wall)

    # Strike x expiry grid, bounded so persistence stays sane: strikes
    # within +/-GRID_PCT of spot, expiries within GRID_DTE days, cells
    # with |net| >= GRID_MIN_BN. Sparse by construction; a strike/expiry
    # absent from the grid is "below the floor", never "zero gamma".
    by_expiry = []
    for (exp, k), (cg, pg) in grid.items():
        if not exp or abs(k / spot - 1) > GRID_PCT:
            continue
        try:
            dte = (date.fromisoformat(exp) - date.today()).days
        except ValueError:
            continue
        if dte > GRID_DTE:
            continue
        netc = (cg - pg) / 1e9
        if abs(netc) < GRID_MIN_BN:
            continue
        by_expiry.append({"expiry": exp, "strike": k,
                          "gex_bn": round(netc, 4),
                          "call_bn": round(cg / 1e9, 4),
                          "put_bn": round(pg / 1e9, 4)})

    # Flip: sweep +/-15% around spot, find where net re-priced GEX
    # crosses zero nearest to spot (linear interpolation between grid pts).
    flip = None
    grid = [spot * (0.85 + 0.005 * i) for i in range(61)]
    vals = [_net_gex_at(contracts, s) for s in grid]
    crossings = []
    for a in range(len(grid) - 1):
        if vals[a] == 0:
            crossings.append(grid[a])
        elif (vals[a] > 0) != (vals[a + 1] > 0):
            frac = abs(vals[a]) / (abs(vals[a]) + abs(vals[a + 1]))
            crossings.append(grid[a] + frac * (grid[a + 1] - grid[a]))
    if crossings:
        flip = min(crossings, key=lambda x: abs(x - spot))

    top = sorted(per_strike.items(), key=lambda kv: abs(kv[1]),
                 reverse=True)[:10]
    regime = None
    if flip is not None:
        regime = "pinning" if spot >= flip else "slippery"
    elif net:
        regime = "pinning" if net > 0 else "slippery"
    return {
        "ticker": ticker, "spot": round(spot, 2),
        "call_wall": call_wall, "put_wall": put_wall,
        "gamma_flip": round(flip, 2) if flip is not None else None,
        "net_gex_bn": round(net / 1e9, 3),
        "regime": regime,
        "top_strikes": [{"strike": k, "gex_bn": round(v / 1e9, 3)}
                        for k, v in top],
        "contracts": len(contracts),
        "call_wall_strength": cw_strength,
        "put_wall_strength": pw_strength,
        "by_expiry": by_expiry,
    }


def _strength_blob(g: dict) -> dict:
    """The wall_strength JSONB stored beside the board row."""
    return {"call": g.get("call_wall_strength"),
            "put": g.get("put_wall_strength")}


def persist_strike_grid(conn, ticker: str, g: dict, ts=None) -> int:
    """Write compute_gex's by_expiry grid to gex_strike_expiry for one
    ticker at one timestamp (2026-09-02). Returns rows written. The
    grid is what the heatmap page and the per-expiry studies read; the
    aggregate board (gex_levels/gex_intraday) is unchanged."""
    cells = g.get("by_expiry") or []
    if not cells:
        return 0
    from datetime import datetime as _dt
    ts = ts or _dt.now(timezone.utc)
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO gex_strike_expiry
                (ticker, ts, expiry, strike, gex_bn, call_bn, put_bn)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (ticker, ts, expiry, strike) DO NOTHING
        """, [(ticker, ts, c["expiry"], c["strike"], c["gex_bn"],
               c["call_bn"], c["put_bn"]) for c in cells])
    return len(cells)


def _gex_universe(conn) -> list:
    """Priority-ordered candidate list, capped at UNIVERSE_CAP: indexes,
    the watchlist, the theme-ETF book, then the screener's biggest names
    by market cap. The post-fetch liquidity gate (MIN_TOTAL_OI) does the
    real filtering — a candidate with a dead chain simply stores nothing,
    so casting a wide-but-capped net here is cheap and honest."""
    ordered = list(INDEXES)
    seen = set(ordered)
    with conn.cursor() as cur:
        cur.execute("SELECT ticker FROM watchlist WHERE active = true "
                    "ORDER BY ticker")
        for (t,) in cur.fetchall():
            if t not in seen:
                ordered.append(t)
                seen.add(t)
        cur.execute("SELECT DISTINCT ticker FROM etf_theme_map ORDER BY ticker")
        for (t,) in cur.fetchall():
            if t not in seen:
                ordered.append(t)
                seen.add(t)
        cur.execute("""
            SELECT ticker FROM screener_snapshot
            WHERE market_cap IS NOT NULL
            ORDER BY market_cap DESC LIMIT 400
        """)
        for (t,) in cur.fetchall():
            if t not in seen:
                ordered.append(t)
                seen.add(t)
    return ordered[:UNIVERSE_CAP]


# Per-process flip baseline; resets on deploy (first scan after a restart
# just re-baselines — no false crosses). Same pattern as watchlist levels.
_flip_state: dict = {}


def build_gamma_flip_alerts() -> list:
    """Signal-shaped rows when an index crosses its gamma flip since the
    previous scan — the regime tripwire. A reclaim means dealer hedging
    turns stabilizing; a loss means it starts amplifying moves. Rides the
    normal alert pipeline (dashboard, email gating, alert_log tracking).
    Prices are the delayed feed's — ~15 min behind the tape, labeled so
    in the rationale; goes instant with the real-time upgrade."""
    from screen.reversal_screen import _conn
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT DISTINCT ON (ticker) ticker, gamma_flip,
                       put_wall, call_wall
                FROM gex_levels
                WHERE ticker = ANY(%s) AND gamma_flip IS NOT NULL
                ORDER BY ticker, as_of DESC
            """, (list(INDEXES),))
            flips = {r[0]: (float(r[1]),
                            float(r[2]) if r[2] is not None else None,
                            float(r[3]) if r[3] is not None else None)
                     for r in cur.fetchall()}
    finally:
        conn.close()
    if not flips:
        return []
    try:
        from analysis.news_scanner import _fetch_snapshot_map
        snaps = _fetch_snapshot_map(sorted(flips))
    except Exception as e:
        log.warning(f"[gex] flip snapshot fetch failed: {e}")
        return []
    rows = []
    for t in sorted(flips):
        flip, pw, cw = flips[t]
        snap = snaps.get(t) or {}
        price = snap.get("price")
        if not price:
            continue
        price = float(price)
        above = price >= flip
        prev = _flip_state.get(t)
        _flip_state[t] = above
        if prev is None or prev == above:
            continue   # first sighting baselines; no change = no alert
        if above:
            sig = "GAMMA_RECLAIM"
            msg = (f"reclaimed its gamma flip ${flip:,.2f} — dealer hedging "
                   f"turns stabilizing (pinning tape)"
                   + (f"; walls ${pw:,.0f}/${cw:,.0f}" if pw and cw else ""))
        else:
            sig = "GAMMA_SLIP"
            msg = (f"lost its gamma flip ${flip:,.2f} — dealer hedging now "
                   f"amplifies moves (slippery tape)"
                   + (f"; next dealer support ~${pw:,.0f} put wall"
                      if pw else ""))
        rows.append({
            "ticker": t,
            "sleeve": "gamma_flip",
            "signal_type": sig,
            "score": 80.0,
            "rationale": (f"Gamma regime: {t} {msg} "
                          f"(delayed feed, now ${price:,.2f})")[:200],
            "current_price": price,
            "change_pct": round(float(snap.get("change_pct") or 0), 2),
            "vol_pace_ratio": round(float(snap.get("vol_ratio") or 0), 2),
            "today_volume": int(snap.get("volume") or 0),
            "gap_pct": 0.0,
            "above_vwap": above,
            "company_name": "",
            "sector": "",
        })
    return rows


def run_gex_intraday() -> dict:
    """Every 15 minutes during market hours: re-price the four index
    chains at the current (delayed) spot and append the reading to
    gex_intraday — the day path of net GEX / regime the dashboard draws.
    Also upserts today's gex_levels row so the pulse chips and drawer
    show the live reading instead of last night's.

    OI can't move intraday (it settles overnight, for every vendor), but
    the re-pricing moves the levels anyway: gamma concentrates at
    different strikes as spot/vol travel, so the max-gamma wall migrates
    and the flip walks within a session (2026-08-18, read straight off
    this table's own day-paths — the CPI-day 775→780 wall walk, QQQ's
    flip 724.72→723.21). This captures net GEX draining/building, regime
    flips, and those re-marks (alerts/gamma_drift.py turns them into
    Discord pings). The mega-cap watch set rides along (2026-08-19) so
    drift alerts cover the scanner's seven charts; the rest of the
    single-name universe stays nightly + on-demand."""
    import json
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from screen.reversal_screen import _conn
    t0 = time.time()
    names = list(DRIFT_TICKERS)
    spots = {}
    try:
        from analysis.news_scanner import _fetch_snapshot_map
        for t, sn in (_fetch_snapshot_map(names) or {}).items():
            p = sn.get("price")
            if p:
                spots[t] = float(p)
    except Exception as e:
        log.warning(f"[gex] intraday snapshot spots failed: {e}")
    results = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(compute_gex, t, spots.get(t)): t for t in names}
        for f in as_completed(futs):
            t = futs[f]
            try:
                g = f.result()
                if g:
                    results[t] = g
            except Exception as e:
                log.warning(f"[gex] intraday {t} failed: {e}")
    if not results:
        return {"stored": 0}
    # The job only runs during a live session, so ET today IS the session.
    session = datetime.now(ZoneInfo("America/New_York")).date()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO gex_intraday
                    (ticker, spot, net_gex, gamma_flip, call_wall,
                     put_wall, regime, wall_strength)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
            """, [(t, g["spot"], g["net_gex_bn"], g["gamma_flip"],
                   g["call_wall"], g["put_wall"], g["regime"],
                   json.dumps(_strength_blob(g)))
                  for t, g in results.items()])
            cur.executemany("""
                INSERT INTO gex_levels
                    (ticker, as_of, spot, call_wall, put_wall,
                     gamma_flip, net_gex, regime, top_strikes, contracts,
                     wall_strength)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s::jsonb)
                ON CONFLICT (ticker, as_of) DO UPDATE SET
                    spot=EXCLUDED.spot, call_wall=EXCLUDED.call_wall,
                    put_wall=EXCLUDED.put_wall,
                    gamma_flip=EXCLUDED.gamma_flip,
                    net_gex=EXCLUDED.net_gex, regime=EXCLUDED.regime,
                    top_strikes=EXCLUDED.top_strikes,
                    contracts=EXCLUDED.contracts,
                    wall_strength=EXCLUDED.wall_strength, computed_at=now()
            """, [(t, session, g["spot"], g["call_wall"], g["put_wall"],
                   g["gamma_flip"], g["net_gex_bn"], g["regime"],
                   json.dumps(g["top_strikes"]), g["contracts"],
                   json.dumps(_strength_blob(g)))
                  for t, g in results.items()])
            cur.execute("DELETE FROM gex_intraday "
                        "WHERE ts < now() - interval '14 days'")
            cur.execute("DELETE FROM gex_strike_expiry WHERE ts < now() - "
                        f"interval '{GRID_RETENTION_DAYS} days'")
        # strike x expiry grid, same timestamp for every name this tick
        from datetime import datetime as _dt
        grid_ts = _dt.now(timezone.utc)
        grid_rows = 0
        for t, g in results.items():
            try:
                grid_rows += persist_strike_grid(conn, t, g, grid_ts)
            except Exception as e:
                log.warning(f"[gex] strike grid {t} failed: {e}")
        conn.commit()
    finally:
        conn.close()
    log.info(f"[gex] intraday: {len(results)}/{len(names)} indexes "
             f"in {time.time()-t0:.0f}s; grid rows {grid_rows}")
    return {"stored": len(results), "session": str(session)}


def run_gex_scan(as_of=None) -> dict:
    """Full-universe sweep: every liquid-chain name in the capped universe
    into gex_levels. Four chain fetches in flight at a time — ~250 names
    in roughly 10 minutes. Runs twice a day: the 5:50 PM preview (stamped
    on the completed session via iv_session_date) and the 8:15 AM morning
    read (pass as_of = today), which is the authoritative one — OI settles
    overnight, so the morning chain is fresher AND free of yesterday's
    expired contracts."""
    import json
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from screen.reversal_screen import _conn
    from analysis.options_picker import iv_session_date
    t0 = time.time()
    conn = _conn()
    try:
        names = _gex_universe(conn)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT t.ticker, d.close
                FROM unnest(%s::text[]) AS t(ticker)
                JOIN LATERAL (
                    SELECT close FROM daily_prices
                    WHERE ticker = t.ticker
                    ORDER BY trade_date DESC LIMIT 1
                ) d ON true
            """, (names,))
            closes = {r[0]: float(r[1]) for r in cur.fetchall() if r[1]}
    finally:
        conn.close()
    # Prefer today's snapshot close for spot: the 5:50 PM run happens
    # before the nightly price ingest, so daily_prices' "latest" close is
    # yesterday's — a stale spot mislabels the regime on names sitting
    # near their flip (QQQ's first sweep, exactly). The 15-min-delayed
    # snapshot IS today's close by 5:50.
    try:
        from analysis.news_scanner import _fetch_snapshot_map
        snaps = _fetch_snapshot_map(names)
        for t, sn in (snaps or {}).items():
            p = sn.get("price")
            if p:
                closes[t] = float(p)
    except Exception as e:
        log.warning(f"[gex] snapshot spots unavailable, using daily closes: {e}")
    as_of = as_of or iv_session_date()
    thin, failed = [], []
    rows = []
    grids = []          # (ticker, g) for the drift set — strike x expiry
    log.info(f"[gex] scanning {len(names)} candidates...")
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(compute_gex, t, closes.get(t)): t for t in names}
        for f in as_completed(futs):
            t = futs[f]
            try:
                g = f.result()
            except Exception as e:
                failed.append(t)
                log.warning(f"[gex] {t} failed: {e}")
                continue
            if not g:
                thin.append(t)
                continue
            rows.append((t, as_of, g["spot"], g["call_wall"], g["put_wall"],
                         g["gamma_flip"], g["net_gex_bn"], g["regime"],
                         json.dumps(g["top_strikes"]), g["contracts"],
                         json.dumps(_strength_blob(g))))
            if t in DRIFT_TICKERS:
                grids.append((t, g))
    stored = 0
    if rows:
        conn = _conn()
        try:
            from datetime import datetime as _dt
            grid_ts = _dt.now(timezone.utc)
            for t, g in grids:
                try:
                    persist_strike_grid(conn, t, g, grid_ts)
                except Exception as e:
                    log.warning(f"[gex] sweep strike grid {t} failed: {e}")
            with conn.cursor() as cur:
                cur.executemany("""
                    INSERT INTO gex_levels
                        (ticker, as_of, spot, call_wall, put_wall,
                         gamma_flip, net_gex, regime, top_strikes, contracts,
                         wall_strength)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s::jsonb)
                    ON CONFLICT (ticker, as_of) DO UPDATE SET
                        spot=EXCLUDED.spot, call_wall=EXCLUDED.call_wall,
                        put_wall=EXCLUDED.put_wall,
                        gamma_flip=EXCLUDED.gamma_flip,
                        net_gex=EXCLUDED.net_gex, regime=EXCLUDED.regime,
                        top_strikes=EXCLUDED.top_strikes,
                        contracts=EXCLUDED.contracts,
                        wall_strength=EXCLUDED.wall_strength,
                        computed_at=now()
                """, rows)
            conn.commit()
            stored = len(rows)
        finally:
            conn.close()
    log.info(f"[gex] stored {stored} names for {as_of} "
             f"({len(thin)} thin/skipped, {len(failed)} failed) in {time.time()-t0:.0f}s")
    return {"stored": stored, "as_of": str(as_of),
            "thin_count": len(thin), "thin_sample": thin[:15],
            "failed_count": len(failed)}
