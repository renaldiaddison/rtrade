"""
Resilient Dynamic Grid Trading Bot for Hyperliquid.

Entry point: sets up connectivity, initializes the grid engine,
and runs the continuous trading loop with graceful shutdown.
"""

import json
import signal
import sys
import logging
from pathlib import Path

from dotenv import load_dotenv

# Load environment variables from .env file FIRST
load_dotenv()

import rtrade.utils as utils
from rtrade.engine import GridEngine

from hyperliquid.utils import constants


APP_VERSION = "0.0.1"


# ─── Logging ─────────────────────────────────────────────────────────
def setup_logging():
    """Configure structured logging with timestamps."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s │ %(levelname)-8s │ %(name)-20s │ %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
        ],
    )
    # Reduce noise from external libraries
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)


# ─── Config ──────────────────────────────────────────────────────────
def load_grid_config() -> dict:
    """Load grid configuration from config.json."""
    root_dir = Path(__file__).parent.parent
    config_path = root_dir / "config.json"
    with open(config_path) as f:
        config = json.load(f)
    return config.get("grid", {})


# ─── Main ────────────────────────────────────────────────────────────
def main():
    setup_logging()
    logger = logging.getLogger("main")

    version_str = f"v{APP_VERSION}"
    logger.info("╔" + "═" * 54 + "╗")
    logger.info("║   Resilient Dynamic Grid Trading Bot — Hyperliquid   ║")
    logger.info("║" + version_str.center(54) + "║")
    logger.info("╚" + "═" * 54 + "╝")

    # Load grid config
    grid_config = load_grid_config()
    use_testnet = grid_config.get("use_testnet", True)
    base_url = constants.TESTNET_API_URL if use_testnet else constants.MAINNET_API_URL

    env_label = "TESTNET" if use_testnet else "⚠ MAINNET ⚠"
    logger.info(f"Environment: {env_label}")
    logger.info(f"Base URL: {base_url}")

    # Setup Hyperliquid connection (WebSocket enabled for fill monitoring)
    address, info, exchange = utils.setup(base_url=base_url, skip_ws=False)

    # Initialize the grid engine
    engine = GridEngine(address, info, exchange, grid_config)

    # Graceful shutdown handler
    def shutdown(sig, frame):
        logger.info(f"\nReceived signal {sig}. Shutting down gracefully...")
        engine.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # Start the engine
    try:
        engine.start()

        # Keep the main thread alive while the engine runs
        # The WebSocket and timer threads handle the actual work
        while engine.running:
            import time
            time.sleep(1)

    except KeyboardInterrupt:
        logger.info("\nKeyboard interrupt received.")
        engine.stop()
    except Exception as e:
        logger.critical(f"Fatal error: {e}", exc_info=True)
        engine.stop()
        sys.exit(1)

    logger.info("Grid bot has exited.")


if __name__ == "__main__":
    main()