"""
Technical indicators for the grid trading bot.
Provides SMA & ATR calculations and candle data fetching from Hyperliquid.
"""

import time
import logging

logger = logging.getLogger(__name__)


def fetch_candles(info, coin: str, interval: str = "1m", periods: int = 100):
    """
    Fetch the last N candle periods from Hyperliquid via REST snapshot.

    Args:
        info: Hyperliquid Info instance.
        coin: Asset name (e.g. "ETH", "BTC").
        interval: Candle interval string ("1m", "5m", "15m", "1h", etc.).
        periods: Number of candles to fetch.

    Returns:
        List of candle dicts with keys: open, high, low, close, time.
    """
    now_ms = int(time.time() * 1000)

    # Map interval string to milliseconds for the lookback window
    interval_ms_map = {
        "1m": 60_000,
        "3m": 180_000,
        "5m": 300_000,
        "15m": 900_000,
        "30m": 1_800_000,
        "1h": 3_600_000,
        "2h": 7_200_000,
        "4h": 14_400_000,
        "8h": 28_800_000,
        "12h": 43_200_000,
        "1d": 86_400_000,
        "3d": 259_200_000,
        "1w": 604_800_000,
    }

    interval_ms = interval_ms_map.get(interval, 60_000)
    # Fetch extra buffer to ensure we have enough candles
    start_ms = now_ms - (interval_ms * (periods + 10))

    raw_candles = info.candles_snapshot(coin, interval, start_ms, now_ms)

    candles = []
    for c in raw_candles:
        candles.append({
            "open": float(c["o"]),
            "high": float(c["h"]),
            "low": float(c["l"]),
            "close": float(c["c"]),
            "time": int(c["t"]),
            "volume": float(c["v"]) if "v" in c else 0.0,
        })

    # Sort by time ascending and take the last N
    candles.sort(key=lambda x: x["time"])
    candles = candles[-periods:]

    logger.info(f"Fetched {len(candles)} candles for {coin} ({interval})")
    return candles


def calc_sma(candles: list, period: int = 20) -> float:
    """
    Calculate Simple Moving Average from candle close prices.

    Args:
        candles: List of candle dicts (must have 'close' key).
        period: Number of periods for the SMA.

    Returns:
        SMA value as float.

    Raises:
        ValueError: If not enough candle data for the requested period.
    """
    if len(candles) < period:
        raise ValueError(
            f"Need at least {period} candles for SMA, got {len(candles)}"
        )

    closes = [c["close"] for c in candles[-period:]]
    sma = sum(closes) / period

    logger.debug(f"SMA({period}) = {sma:.6f}")
    return sma


def calc_atr(candles: list, period: int = 14) -> float:
    """
    Calculate Average True Range.

    True Range = max(
        High - Low,
        abs(High - Previous Close),
        abs(Low  - Previous Close)
    )

    ATR = Simple moving average of True Range over `period` periods.

    Args:
        candles: List of candle dicts (must have 'high', 'low', 'close').
        period: Number of periods for the ATR.

    Returns:
        ATR value as float.

    Raises:
        ValueError: If not enough candle data.
    """
    # Need period + 1 candles because TR uses previous close
    if len(candles) < period + 1:
        raise ValueError(
            f"Need at least {period + 1} candles for ATR({period}), "
            f"got {len(candles)}"
        )

    # Use the last (period + 1) candles
    relevant = candles[-(period + 1):]

    true_ranges = []
    for i in range(1, len(relevant)):
        high = relevant[i]["high"]
        low = relevant[i]["low"]
        prev_close = relevant[i - 1]["close"]

        tr = max(
            high - low,
            abs(high - prev_close),
            abs(low - prev_close),
        )
        true_ranges.append(tr)

    atr = sum(true_ranges) / len(true_ranges)

    logger.debug(f"ATR({period}) = {atr:.6f}")
    return atr
