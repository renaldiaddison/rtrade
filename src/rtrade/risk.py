"""
Risk management for the grid trading bot.
Handles leverage control, kill-switch on drawdown, and margin buffer validation.
"""

import logging

logger = logging.getLogger(__name__)


def set_leverage(exchange, coin: str, leverage: int, is_cross: bool = True):
    """
    Configure leverage for the specified asset.

    Args:
        exchange: Hyperliquid Exchange instance.
        coin: Asset name (e.g. "ETH").
        leverage: Desired leverage (e.g. 2 for 2x).
        is_cross: True for cross margin, False for isolated.
    """
    logger.info(f"Setting leverage for {coin}: {leverage}x ({'cross' if is_cross else 'isolated'})")
    result = exchange.update_leverage(leverage, coin, is_cross)
    logger.info(f"Leverage update result: {result}")
    return result


def get_account_state(info, address: str) -> dict:
    """
    Fetch and parse the user's account state.

    Returns:
        Dict with:
            - account_value: total account value in USD
            - total_margin_used: margin currently in use
            - unrealized_pnl: total unrealized PnL across positions
            - positions: list of open position dicts
            - withdrawable: available margin for new orders
    """
    user_state = info.user_state(address)
    margin = user_state.get("marginSummary", {})

    account_value = float(margin.get("accountValue", 0))
    total_margin_used = float(margin.get("totalMarginUsed", 0))

    # Sum unrealized PnL across all positions
    unrealized_pnl = 0.0
    positions = []
    for pos_data in user_state.get("assetPositions", []):
        pos = pos_data.get("position", {})
        upnl = float(pos.get("unrealizedPnl", 0))
        unrealized_pnl += upnl
        positions.append(pos)

    withdrawable = float(margin.get("totalRawUsd", account_value - total_margin_used))

    return {
        "account_value": account_value,
        "total_margin_used": total_margin_used,
        "unrealized_pnl": unrealized_pnl,
        "positions": positions,
        "withdrawable": withdrawable,
    }


def check_kill_switch(
    info, address: str, max_drawdown_pct: float, initial_equity: float = None
) -> bool:
    """
    Check if the kill-switch should be triggered based on drawdown.

    The drawdown is measured as unrealized loss relative to account value.
    If unrealized PnL is negative and exceeds the threshold percentage
    of the account value, the kill-switch triggers.

    Args:
        info: Hyperliquid Info instance.
        address: Account address to monitor.
        max_drawdown_pct: Maximum allowed drawdown percentage (e.g. 10.0 = 10%).
        initial_equity: Optional initial equity to track absolute drawdown.
                       If None, uses current account_value as reference.

    Returns:
        True if kill-switch should trigger, False otherwise.
    """
    state = get_account_state(info, address)
    account_value = state["account_value"]
    unrealized_pnl = state["unrealized_pnl"]

    if account_value <= 0:
        logger.critical("Account value is zero or negative! Kill-switch triggered.")
        return True

    # Use initial equity if provided, otherwise use current account value
    reference = initial_equity if initial_equity else account_value

    # Drawdown = how much we've lost relative to reference
    if unrealized_pnl < 0:
        drawdown_pct = abs(unrealized_pnl) / reference * 100

        logger.warning(
            f"Drawdown check: uPnL={unrealized_pnl:.2f}, "
            f"reference={reference:.2f}, drawdown={drawdown_pct:.2f}%"
        )

        if drawdown_pct >= max_drawdown_pct:
            logger.critical(
                f"KILL-SWITCH TRIGGERED! Drawdown {drawdown_pct:.2f}% "
                f">= threshold {max_drawdown_pct:.2f}%"
            )
            return True

    return False


def execute_kill_switch(exchange, info, address: str, coin: str):
    """
    Emergency shutdown: cancel all orders, reduce leverage to 1x,
    and market-close all open positions.

    Args:
        exchange: Hyperliquid Exchange instance.
        info: Hyperliquid Info instance.
        address: Account address.
        coin: Asset being traded.
    """
    logger.critical(f"EXECUTING KILL-SWITCH for {coin}")

    # 1. Cancel all open orders
    try:
        open_orders = info.open_orders(address)
        if open_orders:
            cancel_requests = []
            for order in open_orders:
                cancel_requests.append({"coin": order["coin"], "oid": order["oid"]})
            if cancel_requests:
                result = exchange.bulk_cancel(cancel_requests)
                logger.info(f"Cancelled {len(cancel_requests)} orders: {result}")
        else:
            logger.info("No open orders to cancel.")
    except Exception as e:
        logger.error(f"Error cancelling orders during kill-switch: {e}")

    # 2. Set leverage to 1x
    try:
        exchange.update_leverage(1, coin, True)
        logger.info(f"Leverage set to 1x for {coin}")
    except Exception as e:
        logger.error(f"Error setting leverage during kill-switch: {e}")

    # 3. Market-close all positions for this coin
    try:
        state = get_account_state(info, address)
        for pos in state["positions"]:
            if pos.get("coin") == coin:
                size = float(pos.get("szi", 0))
                if size != 0:
                    # If long (positive size), sell to close; if short, buy to close
                    is_buy = size < 0
                    abs_size = abs(size)
                    logger.info(
                        f"Market closing {coin} position: "
                        f"size={size}, {'buying' if is_buy else 'selling'} {abs_size}"
                    )
                    result = exchange.market_close(coin)
                    logger.info(f"Market close result: {result}")
    except Exception as e:
        logger.error(f"Error closing positions during kill-switch: {e}")


def check_margin_buffer(
    info, address: str, num_buy_rungs: int, order_size: float, avg_price: float
) -> bool:
    """
    Verify the account has enough available margin to cover all buy-side
    grid orders.

    Args:
        info: Hyperliquid Info instance.
        address: Account address.
        num_buy_rungs: Number of buy limit orders in the grid.
        order_size: Size of each order (in the asset's units).
        avg_price: Average price of buy orders (for notional calculation).

    Returns:
        True if margin is sufficient, False otherwise.
    """
    state = get_account_state(info, address)
    available = state["withdrawable"]

    # Rough notional value of all buy orders
    total_notional = num_buy_rungs * order_size * avg_price

    # Account for leverage — the user_state already reflects leveraged margins
    # so we just check if withdrawable > notional is a conservative check
    is_sufficient = available > total_notional * 0.5  # 50% buffer

    if not is_sufficient:
        logger.warning(
            f"MARGIN WARNING: Available={available:.2f}, "
            f"Required (est.)={total_notional:.2f} for {num_buy_rungs} buy rungs. "
            f"Consider reducing grid size or order size."
        )
    else:
        logger.info(
            f"Margin OK: Available={available:.2f}, "
            f"Est. required={total_notional:.2f}"
        )

    return is_sufficient
