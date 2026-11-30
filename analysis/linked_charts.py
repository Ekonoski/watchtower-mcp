"""Bounded chart-history cache. Live candles continue on the existing scanner SSE."""
import asyncio
from datetime import datetime, timedelta
from functools import lru_cache
import os
import re

from analysis.scanner_reference_data import ET, Providers


@lru_cache(maxsize=80)
def _history(symbol, day, period, cutoff):
    provider = Providers(os.getenv("POLYGON_API_KEY") or os.getenv("MASSIVE_API_KEY"))
    if period == "daily":
        span = "1/day"
        start = day - timedelta(days=240)
        end = day - timedelta(days=1)
    elif period == "prior5m":
        span = "5/minute"
        start = day - timedelta(days=30)
        end = day - timedelta(days=1)
    else:
        span = "1/minute" if period == "vwap" else "10/second"
        start = int(datetime.combine(day, datetime.min.time(), ET).replace(hour=4).timestamp()) * 1000
        end = cutoff * 1000 - 1
        if end < start:
            return []
    rows = provider.pages(f"https://api.massive.com/v2/aggs/ticker/{symbol}/range/{span}/{start}/{end}?adjusted=true&sort=asc&limit=50000")
    result = []
    for r in rows:
        ts = r["t"] // 1000
        if period == "daily":
            ts = datetime.fromtimestamp(ts, ET).date().isoformat()
            if ts >= day.isoformat():
                continue
        elif period == "prior5m":
            stamp = datetime.fromtimestamp(ts, ET)
            if not start <= stamp.date() <= end or not 4 <= stamp.hour < 20:
                continue
        elif r["t"] < start or ts + (60 if period == "vwap" else 10) > cutoff:
            continue
        bar = [ts, r["o"], r["h"], r["l"], r["c"], r["v"]]
        if period == "vwap" and r.get("vw") is not None:
            bar.append(r["vw"])
        result.append(bar)
    return result


slots = asyncio.Semaphore(4)


async def chart_history(symbol, period, now=None):
    if not re.fullmatch(r"[A-Z0-9.\-]{1,16}", symbol) or period not in ("intraday", "daily", "prior5m","vwap"):
        raise ValueError("Invalid symbol or period")
    now = now or datetime.now(ET)
    day = now.date()
    # Finish on a ten-second boundary. Reuse the current half-minute snapshot.
    cutoff = min((int(now.timestamp()) - 60) // 30 * 30, int(now.replace(hour=20, minute=0, second=0, microsecond=0).timestamp()))
    if period == "vwap":
        cutoff = min((int(now.timestamp()) - 5) // 60 * 60, int(now.replace(hour=20, minute=0, second=0, microsecond=0).timestamp()))
    session_cutoff = cutoff if period in ("intraday", "vwap") else 0
    async with slots:
        bars = await asyncio.to_thread(_history, symbol, day, period, session_cutoff)
    return {"symbol": symbol, "session": day.isoformat(), "period": period, "bars": bars,
            "cutoff": session_cutoff or None}

