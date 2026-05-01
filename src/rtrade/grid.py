"""
Geometric grid generator with ATR-dynamic boundaries.
Handles price level computation and asset precision from Hyperliquid metadata.
"""

import math
import logging

logger = logging.getLogger(__name__)


def compute_grid_boundaries(sma: float, atr: float, multiplier: float = 2.0):
    """
    Calculate dynamic grid boundaries based on SMA and ATR.

    Args:
        sma: Current Simple Moving Average (the "fair value" center).
        atr: Current Average True Range (volatility measure).
        multiplier: How many ATRs to extend from SMA in each direction.

    Returns:
        Tuple of (min_price, max_price).
    """
    min_price = sma - (atr * multiplier)
    max_price = sma + (atr * multiplier)

    # Safety: ensure boundaries are positive and valid
    min_price = max(min_price, sma * 0.01)  # Floor at 1% of SMA
    if min_price >= max_price:
        raise ValueError(
            f"Invalid grid boundaries: min={min_price:.6f} >= max={max_price:.6f}. "
            f"ATR ({atr:.6f}) may be too small relative to SMA ({sma:.6f})."
        )

    logger.info(
        f"Grid boundaries: [{min_price:.6f}, {max_price:.6f}] "
        f"(SMA={sma:.6f}, ATR={atr:.6f}, mult={multiplier})"
    )
    return min_price, max_price


def generate_geometric_grid(
    min_price: float, max_price: float, num_grids: int
) -> list:
    """
    Generate geometrically-spaced grid price levels.

    Formula: Price_i = min_price * (max_price / min_price) ^ (i / num_grids)

    This ensures each grid "rung" captures the same percentage profit,
    unlike linear grids where absolute dollar gaps are constant.

    Args:
        min_price: Lower boundary of the grid.
        max_price: Upper boundary of the grid.
        num_grids: Total number of grid levels (including boundaries).

    Returns:
        List of price levels from min to max (ascending), length = num_grids + 1.
    """
    if min_price <= 0 or max_price <= 0:
        raise ValueError("Prices must be positive for geometric grid.")
    if min_price >= max_price:
        raise ValueError(f"min_price ({min_price}) must be < max_price ({max_price}).")
    if num_grids < 2:
        raise ValueError("Need at least 2 grid levels.")

    ratio = max_price / min_price
    levels = []
    for i in range(num_grids + 1):
        price = min_price * math.pow(ratio, i / num_grids)
        levels.append(price)

    logger.info(
        f"Generated {len(levels)} geometric grid levels "
        f"[{levels[0]:.6f} → {levels[-1]:.6f}], "
        f"per-rung ratio = {math.pow(ratio, 1 / num_grids):.6f}"
    )
    return levels


def get_asset_precision(info, coin: str) -> dict:
    """
    Retrieve size and price precision for an asset from Hyperliquid metadata.

    Args:
        info: Hyperliquid Info instance.
        coin: Asset name (e.g. "ETH").

    Returns:
        Dict with:
            - sz_decimals: int, decimal places for order size
            - min_sz: float, minimum order size (derived from sz_decimals)
            - price_sig_figs: int, significant figures for price (default 5)
    """
    meta = info.meta()
    universe = meta.get("universe", [])

    for asset in universe:
        if asset.get("name") == coin:
            sz_decimals = asset.get("szDecimals", 4)
            logger.info(
                f"Asset {coin}: szDecimals={sz_decimals}"
            )
            return {
                "sz_decimals": sz_decimals,
                "min_sz": 10 ** (-sz_decimals),
                # Hyperliquid uses 5 significant figures for prices
                "price_sig_figs": 5,
            }

    raise ValueError(
        f"Asset '{coin}' not found in Hyperliquid metadata. "
        f"Available: {[a['name'] for a in universe[:20]]}..."
    )


def round_price(price: float, sig_figs: int = 5) -> float:
    """
    Round a price to the specified number of significant figures.
    Hyperliquid typically uses 5 significant figures for prices.
    """
    if price == 0:
        return 0.0
    magnitude = math.floor(math.log10(abs(price)))
    factor = 10 ** (sig_figs - 1 - magnitude)
    return round(price * factor) / factor


def round_size(size: float, sz_decimals: int) -> float:
    """Round order size to the allowed number of decimal places."""
    return round(size, sz_decimals)


def snap_grid_levels(levels: list, sig_figs: int = 5) -> list:
    """
    Snap all grid levels to valid price precision and remove duplicates.

    Returns:
        De-duplicated list of rounded price levels (ascending).
    """
    snapped = []
    seen = set()
    for price in levels:
        rounded = round_price(price, sig_figs)
        if rounded not in seen:
            seen.add(rounded)
            snapped.append(rounded)
    snapped.sort()
    return snapped
