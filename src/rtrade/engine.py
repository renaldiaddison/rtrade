"""
Grid Trading Execution Engine for Hyperliquid.

Manages the full lifecycle:
  1. Compute indicators → generate grid → deploy orders
  2. Monitor fills via WebSocket → crawl (replace filled orders)
  3. Periodically check for re-centering and risk thresholds
"""

import json
import time
import threading
import logging

from .indicators import fetch_candles, calc_sma, calc_atr
from .grid import (
    compute_grid_boundaries,
    generate_geometric_grid,
    get_asset_precision,
    round_size,
    snap_grid_levels,
)
from .risk import (
    set_leverage,
    check_kill_switch,
    execute_kill_switch,
    check_margin_buffer,
    get_account_state,
)

logger = logging.getLogger(__name__)


class GridEngine:
    """
    Core grid trading engine that deploys, monitors, and rebalances
    a geometric grid of limit orders on Hyperliquid.
    """

    def __init__(self, address: str, info, exchange, grid_config: dict):
        """
        Args:
            address: Hyperliquid account address.
            info: Hyperliquid Info instance (with WebSocket enabled).
            exchange: Hyperliquid Exchange instance.
            grid_config: Grid configuration dict from config.json.
        """
        self.address = address
        self.info = info
        self.exchange = exchange

        # Grid parameters
        self.coin = grid_config.get("coin", "ETH")
        self.num_grids = grid_config.get("num_grids", 10)
        self.order_size = grid_config.get("order_size", 0.01)
        self.sma_period = grid_config.get("sma_period", 20)
        self.atr_period = grid_config.get("atr_period", 14)
        self.atr_multiplier = grid_config.get("atr_multiplier", 2.0)
        self.recenter_pct = grid_config.get("recenter_pct", 5.0)
        self.leverage = grid_config.get("leverage", 2)
        self.max_drawdown_pct = grid_config.get("max_drawdown_pct", 10.0)
        self.candle_interval = grid_config.get("candle_interval", "1m")
        self.recenter_interval = grid_config.get("recenter_check_interval_sec", 60)

        # State
        self.grid_levels = []
        self.grid_center = 0.0
        self.active_orders = {}  # oid -> {"price": float, "side": str}
        self.initial_equity = None
        self.running = False
        self._recenter_timer = None
        self._lock = threading.Lock()
        self._last_fill_time_ms = int(time.time() * 1000)  # Track for reconciliation
        self._processed_fill_hashes = set()  # Avoid double-processing fills

        # Asset precision
        self.precision = None

    def initialize(self):
        """Set up leverage and fetch asset precision."""
        logger.info(f"═══ Initializing GridEngine for {self.coin} ═══")

        # Set leverage
        set_leverage(self.exchange, self.coin, self.leverage)

        # Get asset precision
        self.precision = get_asset_precision(self.info, self.coin)
        logger.info(f"Asset precision: {self.precision}")

        # Record initial equity for drawdown tracking
        state = get_account_state(self.info, self.address)
        self.initial_equity = state["account_value"]
        logger.info(f"Initial equity: {self.initial_equity:.2f} USD")

    def compute_indicators(self):
        """Fetch candles and compute SMA & ATR."""
        # Need enough candles for both SMA and ATR
        periods_needed = max(self.sma_period, self.atr_period + 1) + 10
        candles = fetch_candles(
            self.info, self.coin, self.candle_interval, periods_needed
        )

        sma = calc_sma(candles, self.sma_period)
        atr = calc_atr(candles, self.atr_period)

        logger.info(f"Indicators: SMA({self.sma_period})={sma:.4f}, ATR({self.atr_period})={atr:.4f}")
        return sma, atr

    def build_grid(self):
        """Compute indicators and generate grid levels."""
        sma, atr = self.compute_indicators()
        self.grid_center = sma

        min_price, max_price = compute_grid_boundaries(
            sma, atr, self.atr_multiplier
        )

        raw_levels = generate_geometric_grid(min_price, max_price, self.num_grids)

        # Snap to valid price precision
        sig_figs = self.precision["price_sig_figs"] if self.precision else 5
        self.grid_levels = snap_grid_levels(raw_levels, sig_figs)

        logger.info(
            f"Grid built: {len(self.grid_levels)} levels from "
            f"{self.grid_levels[0]} to {self.grid_levels[-1]}"
        )
        return self.grid_levels

    def deploy_grid(self):
        """Place buy and sell limit orders across the grid."""
        if not self.grid_levels:
            self.build_grid()

        # Get current mid price to split buy/sell sides
        all_mids = self.info.all_mids()
        current_price = float(all_mids.get(self.coin, self.grid_center))
        logger.info(f"Current mid price for {self.coin}: {current_price}")

        # Check margin buffer
        buy_levels = [l for l in self.grid_levels if l < current_price]
        check_margin_buffer(
            self.info, self.address,
            len(buy_levels), self.order_size, current_price
        )

        # Prepare order requests
        sz = round_size(
            self.order_size,
            self.precision["sz_decimals"] if self.precision else 4,
        )

        order_requests = []
        for level in self.grid_levels:
            is_buy = level < current_price
            order_requests.append({
                "coin": self.coin,
                "is_buy": is_buy,
                "sz": sz,
                "limit_px": level,
                "order_type": {"limit": {"tif": "Gtc"}},
                "reduce_only": False,
            })

        if not order_requests:
            logger.warning("No order requests generated. Grid may be too narrow.")
            return

        # Place orders in bulk
        logger.info(f"Deploying {len(order_requests)} grid orders...")
        try:
            result = self.exchange.bulk_orders(order_requests)
            logger.info(f"Bulk order result: {json.dumps(result, indent=2)}")

            # Track active orders
            if result.get("status") == "ok":
                statuses = result["response"]["data"]["statuses"]
                for i, status in enumerate(statuses):
                    if "resting" in status:
                        oid = status["resting"]["oid"]
                        self.active_orders[oid] = {
                            "price": order_requests[i]["limit_px"],
                            "side": "buy" if order_requests[i]["is_buy"] else "sell",
                        }
                logger.info(f"Tracking {len(self.active_orders)} active orders")
        except Exception as e:
            logger.error(f"Error deploying grid: {e}")
            raise

    def cancel_all(self):
        """Cancel all open orders for this coin."""
        logger.info("Cancelling all open orders...")
        try:
            open_orders = self.info.open_orders(self.address)
            if not open_orders:
                logger.info("No open orders to cancel.")
                self.active_orders.clear()
                return

            cancel_requests = []
            for order in open_orders:
                if order.get("coin") == self.coin:
                    cancel_requests.append({
                        "coin": self.coin,
                        "oid": order["oid"],
                    })

            if cancel_requests:
                result = self.exchange.bulk_cancel(cancel_requests)
                logger.info(f"Cancelled {len(cancel_requests)} orders: {result}")

            self.active_orders.clear()
        except Exception as e:
            logger.error(f"Error cancelling orders: {e}")

    def on_fill(self, fill_data: dict):
        """
        Callback for WebSocket userFills events.
        Implements the "crawl" logic: when a buy fills, place a sell at the
        next grid level up (and vice-versa).

        The SDK passes the full ws_msg: {"channel": "userFills", "data": {...}}
        The "data" field contains {"user": "0x...", "fills": [...], "isSnapshot": bool}
        """
        with self._lock:
            try:
                logger.debug(f"Raw WS fill_data: {json.dumps(fill_data, default=str)}")

                data = fill_data.get("data", fill_data)

                # Skip snapshot messages sent on initial subscribe / reconnect
                if isinstance(data, dict) and data.get("isSnapshot", False):
                    logger.info("Received fill snapshot (initial/reconnect), skipping.")
                    return

                # Extract the fills list from the nested structure
                if isinstance(data, dict):
                    fills = data.get("fills", [data])
                elif isinstance(data, list):
                    fills = data
                else:
                    logger.warning(f"Unexpected fill data type: {type(data)}")
                    return

                for fill in fills:
                    if not isinstance(fill, dict):
                        continue
                    if fill.get("coin") != self.coin:
                        continue

                    fill_side = fill.get("side", "").upper()
                    fill_px = float(fill.get("px", 0))
                    fill_sz = float(fill.get("sz", 0))
                    oid = fill.get("oid")
                    fill_hash = fill.get("hash", "")

                    # Skip already-processed fills (from reconciliation)
                    if fill_hash and fill_hash in self._processed_fill_hashes:
                        continue
                    if fill_hash:
                        self._processed_fill_hashes.add(fill_hash)

                    # Update last fill timestamp for reconciliation window
                    fill_time = fill.get("time", 0)
                    if fill_time:
                        self._last_fill_time_ms = max(self._last_fill_time_ms, fill_time + 1)

                    logger.info(
                        f"▶ FILL: {fill_side} {fill_sz} {self.coin} @ {fill_px} "
                        f"(oid={oid})"
                    )

                    # Remove from active tracking
                    if oid in self.active_orders:
                        del self.active_orders[oid]

                    # Find the next grid level for the counter-order
                    if fill_side in ("B", "BUY"):
                        # Buy filled → place sell at next level UP
                        next_level = self._find_next_level_above(fill_px)
                        if next_level:
                            self._place_counter_order(
                                is_buy=False, price=next_level
                            )
                    elif fill_side in ("A", "SELL"):
                        # Sell filled → place buy at next level DOWN
                        next_level = self._find_next_level_below(fill_px)
                        if next_level:
                            self._place_counter_order(
                                is_buy=True, price=next_level
                            )

            except Exception as e:
                logger.error(f"Error processing fill: {e}", exc_info=True)

    def reconcile_fills(self):
        """
        Query the REST API for fills that may have been missed during
        WebSocket disconnection. Called automatically after reconnection.
        """
        with self._lock:
            try:
                logger.info("Reconciling missed fills via REST API...")
                recent_fills = self.info.user_fills_by_time(
                    self.address,
                    start_time=self._last_fill_time_ms,
                )

                if not recent_fills:
                    logger.info("No missed fills found during reconnect window.")
                    return

                missed = 0
                for fill in recent_fills:
                    if not isinstance(fill, dict):
                        continue
                    if fill.get("coin") != self.coin:
                        continue

                    fill_hash = fill.get("hash", "")
                    if fill_hash in self._processed_fill_hashes:
                        continue

                    oid = fill.get("oid")
                    fill_side = fill.get("side", "").upper()
                    fill_px = float(fill.get("px", 0))
                    fill_sz = float(fill.get("sz", 0))
                    fill_time = fill.get("time", 0)

                    logger.info(
                        f"▶ RECONCILED FILL: {fill_side} {fill_sz} {self.coin} "
                        f"@ {fill_px} (oid={oid}, hash={fill_hash})"
                    )

                    self._processed_fill_hashes.add(fill_hash)
                    self._last_fill_time_ms = max(self._last_fill_time_ms, fill_time + 1)

                    # Remove from active tracking
                    if oid in self.active_orders:
                        del self.active_orders[oid]

                    # Place counter-order (crawl logic)
                    if fill_side in ("B", "BUY"):
                        next_level = self._find_next_level_above(fill_px)
                        if next_level:
                            self._place_counter_order(is_buy=False, price=next_level)
                    elif fill_side in ("A", "SELL"):
                        next_level = self._find_next_level_below(fill_px)
                        if next_level:
                            self._place_counter_order(is_buy=True, price=next_level)
                    missed += 1

                if missed:
                    logger.info(f"Reconciled {missed} missed fill(s).")
                else:
                    logger.info("All recent fills were already processed.")

            except Exception as e:
                logger.error(f"Error reconciling fills: {e}")

    def on_reconnect(self):
        """Called by the WebSocket manager after a successful reconnect."""
        logger.info("WebSocket reconnected — running fill reconciliation...")
        # Run reconciliation in a separate thread to avoid blocking the WS thread
        t = threading.Thread(target=self.reconcile_fills, daemon=True)
        t.start()

    def _find_next_level_above(self, price: float):
        """Find the nearest grid level above the given price."""
        for level in self.grid_levels:
            if level > price + 0.0001:  # Small epsilon to avoid same-level
                return level
        return None

    def _find_next_level_below(self, price: float):
        """Find the nearest grid level below the given price."""
        for level in reversed(self.grid_levels):
            if level < price - 0.0001:
                return level
        return None

    def _place_counter_order(self, is_buy: bool, price: float):
        """Place a single counter-order at the specified price."""
        sz = round_size(
            self.order_size,
            self.precision["sz_decimals"] if self.precision else 4,
        )
        side_str = "BUY" if is_buy else "SELL"
        logger.info(f"  ↳ Placing counter {side_str} @ {price}")

        try:
            result = self.exchange.order(
                self.coin, is_buy, sz, price,
                {"limit": {"tif": "Gtc"}},
            )
            if result.get("status") == "ok":
                statuses = result["response"]["data"]["statuses"]
                for status in statuses:
                    if "resting" in status:
                        oid = status["resting"]["oid"]
                        self.active_orders[oid] = {
                            "price": price,
                            "side": "buy" if is_buy else "sell",
                        }
            logger.info(f"  ↳ Counter order result: {result}")
        except Exception as e:
            logger.error(f"  ↳ Error placing counter order: {e}")

    def check_recenter(self):
        """
        Periodically check if the market has moved far enough from the
        grid center to warrant a full rebalance.
        """
        if not self.running:
            return

        try:
            # Check kill-switch first
            if check_kill_switch(
                self.info, self.address,
                self.max_drawdown_pct, self.initial_equity
            ):
                logger.critical("Kill-switch triggered during recenter check!")
                self.running = False
                execute_kill_switch(
                    self.exchange, self.info, self.address, self.coin
                )
                return

            # Check price deviation
            all_mids = self.info.all_mids()
            current_price = float(all_mids.get(self.coin, 0))

            if current_price <= 0 or self.grid_center <= 0:
                logger.warning("Invalid price data, skipping recenter check.")
                return

            deviation_pct = abs(current_price - self.grid_center) / self.grid_center * 100

            logger.info(
                f"Recenter check: price={current_price:.4f}, "
                f"center={self.grid_center:.4f}, deviation={deviation_pct:.2f}%"
            )

            if deviation_pct >= self.recenter_pct:
                logger.info(
                    f"⟳ RE-CENTERING: deviation {deviation_pct:.2f}% "
                    f">= threshold {self.recenter_pct:.2f}%"
                )
                self.rebalance()
                return

            # Sync internal state with actual exchange open orders
            open_orders = self.info.open_orders(self.address)
            synced_orders = {}
            for order in open_orders:
                if order.get("coin") == self.coin:
                    oid = order["oid"]
                    synced_orders[oid] = {
                        "price": float(order["limitPx"]),
                        "side": "buy" if order["side"] == "B" else "sell",
                    }

            if len(synced_orders) != len(self.active_orders):
                logger.info(
                    f"Synced active orders from API: "
                    f"{len(self.active_orders)} (local) → {len(synced_orders)} (exchange)"
                )
            self.active_orders = synced_orders

            # Check for dropped orders or messy/stacked grid
            unique_prices = set(order["price"] for order in self.active_orders.values())
            target_orders = self.num_grids + 1

            if len(self.active_orders) < target_orders:
                logger.warning(
                    f"⟳ AUTO-HEAL: Grid dropped orders! "
                    f"(Active: {len(self.active_orders)} < Expected: {target_orders}). Rebalancing..."
                )
                self.rebalance()
                return

            if len(self.active_orders) > target_orders:
                logger.warning(
                    f"⟳ AUTO-HEAL: Grid has excess stacked orders! "
                    f"(Active: {len(self.active_orders)} > Expected: {target_orders}). Rebalancing..."
                )
                self.rebalance()
                return

            if len(unique_prices) < target_orders:
                logger.warning(
                    f"⟳ AUTO-HEAL: Grid became clumped/messy with empty gaps! "
                    f"(Unique prices: {len(unique_prices)} < Expected: {target_orders}). Rebalancing..."
                )
                self.rebalance()

        except Exception as e:
            logger.error(f"Error in recenter check: {e}")
        finally:
            # Schedule next check
            self._schedule_recenter()

    def rebalance(self):
        """Cancel all orders, recompute indicators, and redeploy the grid."""
        logger.info("═══ REBALANCING GRID ═══")
        self.cancel_all()

        # Small delay to let cancellations propagate
        time.sleep(1)

        self.build_grid()
        self.deploy_grid()
        logger.info("═══ REBALANCE COMPLETE ═══")

    def _schedule_recenter(self):
        """Schedule the next recenter check."""
        if self.running:
            self._recenter_timer = threading.Timer(
                self.recenter_interval, self.check_recenter
            )
            self._recenter_timer.daemon = True
            self._recenter_timer.start()

    def start(self):
        """
        Start the grid engine:
          1. Build and deploy the initial grid
          2. Subscribe to fill events via WebSocket
          3. Start periodic recenter checks
        """
        logger.info("═══════════════════════════════════════════")
        logger.info(f"  STARTING GRID ENGINE — {self.coin}")
        logger.info(f"  Grids: {self.num_grids}, Size: {self.order_size}")
        logger.info(f"  Leverage: {self.leverage}x")
        logger.info(f"  ATR Multiplier: {self.atr_multiplier}")
        logger.info(f"  Recenter: {self.recenter_pct}% / {self.recenter_interval}s")
        logger.info(f"  Kill-switch: {self.max_drawdown_pct}% drawdown")
        logger.info("═══════════════════════════════════════════")

        self.initialize()
        self.build_grid()
        self.deploy_grid()

        self.running = True

        # Subscribe to fills via WebSocket
        logger.info("Subscribing to userFills WebSocket...")
        self.info.subscribe(
            {"type": "userFills", "user": self.address},
            self.on_fill,
        )

        # Register reconnect callback for fill reconciliation
        if hasattr(self.info, "_reconnect_callbacks"):
            self.info._reconnect_callbacks.append(self.on_reconnect)
            logger.info("Registered fill reconciliation on WebSocket reconnect")

        # Start periodic recenter checks
        self._schedule_recenter()

        logger.info("Grid engine is running. Press Ctrl+C to stop.")

    def close_positions(self):
        """Market-close all positions for this coin."""
        logger.info("Closing all open positions...")
        try:
            state = get_account_state(self.info, self.address)
            for pos in state["positions"]:
                if pos.get("coin") == self.coin:
                    size = float(pos.get("szi", 0))
                    if size != 0:
                        is_buy = size < 0
                        abs_size = abs(size)
                        logger.info(
                            f"Market closing {self.coin} position: "
                            f"size={size}, {'buying' if is_buy else 'selling'} {abs_size}"
                        )
                        result = self.exchange.market_close(self.coin)
                        logger.info(f"Market close result: {result}")
        except Exception as e:
            logger.error(f"Error closing positions: {e}")

    def stop(self):
        """Gracefully stop the engine, cancel all orders, and close positions."""
        logger.info("═══ STOPPING GRID ENGINE ═══")
        self.running = False

        if self._recenter_timer:
            self._recenter_timer.cancel()

        self.cancel_all()
        self.close_positions()
        logger.info("Grid engine stopped.")
