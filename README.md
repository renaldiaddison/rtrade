# RTrade 🤖 - Hyperliquid Grid Trading Bot

A robust, resilient, and dynamic **ATR-adjusted geometric grid trading bot** specifically built for the [Hyperliquid L1](https://hyperliquid.xyz/) perpetuals exchange. 

## 📖 What Does This Bot Do?

Grid trading is a strategy where a bot places a series of buy and sell limit orders at predefined intervals around a set price. This bot takes it to the next level by making the grid mathematically dynamic and self-adjusting.

### Key Features
- **Dynamic Centering (SMA):** Calculates a Simple Moving Average (SMA) of the asset to define the center price of the grid, ensuring the bot always trades around the current market trend.
- **Volatility Adjusted (ATR):** Calculates the Average True Range (ATR) to adjust the spread and width of the grid continuously. In high volatility, the grid widens; in low volatility, it tightens.
- **Geometric Grid Distribution:** Order levels are distributed geometrically rather than arithmetically to ensure optimal spacing across percentage moves.
- **Real-Time Crawl Logic:** Utilizes a persistent, auto-reconnecting WebSocket subscription (`userFills`) to instantly respond to order fills. When a buy order executes, it instantly places a counter sell order one grid-level up (and vice versa) to capture profit oscillations.
- **Auto-Rebalancing:** A background monitor continuously checks for price deviations. If the market drifts past a configurable `recenter_pct` threshold, the grid cancels and transparently re-deploys a fresh grid centered around the new price dynamics.
- **Auto-Heal Grid Monitor:** On every recenter check cycle, the bot verifies that the grid is healthy. If orders were dropped (e.g., margin rejection) or became clumped at the same price level leaving empty gaps, the bot automatically detects this and triggers a full rebalance to restore the perfect grid.
- **Fill Reconciliation on Reconnect:** After every WebSocket disconnection, the bot queries the REST API for any fills that may have been missed during the brief reconnection window, ensuring no trades slip through the cracks.
- **Risk Management Kill-Switch:** Deep continuous tracking of unrealized PnL and active drawdowns. If the account takes a drawdown passing the `max_drawdown_pct` threshold, the bot instantly fires a kill-switch to market-close all positions, cancel open orders, and shut down to protect remaining equity.

---

## 🐳 Running with Docker

The easiest and most reliable way to run the bot is using Docker. A `Dockerfile` and `.dockerignore` are provided so you can spin it up quickly with all dependencies.

### 1. Configure the Bot
Before running the bot, you must create your own configuration file. A boilerplate template is provided as `config.json.example`. 

Copy the example file to get started:
```bash
cp config.json.example config.json
```

Now, open `config.json` and populate your specific settings. The bot reads its authentication keys, grid parameters, symbols, and leverage settings from here.

If you are using an encrypted keystore file for security, make sure the file exists in the `keystore/` folder and that your `config.json` points to it properly:
```json
{
    "keystore_path": "./keystore/your-keystore-file.json",
    ...
}
```

**Mainnet vs Testnet Toggle:**
Safety first! Ensure you have set the `use_testnet` flag inside the `grid` configuration block to explicitly choose whether you are running on the practice testnet or the official mainnet:
```json
    "grid": {
        "use_testnet": true,   // Set to false to trade on MAINNET
        ...
    }
```

### Configuration Parameters Explained:
Here is what each field in the `grid` block of your `config.json` actually does:
- `coin`: The asset ticker to trade (e.g., "BTC", "ETH").
- `num_grids`: The number of grid intervals. The bot will place `num_grids + 1` total limit orders (e.g., `5` grids = `6` orders).
- `order_size`: The position size (in coins) for each individual limit order.
- `sma_period`: The number of candles used to calculate the Simple Moving Average (which defines the grid center).
- `atr_period`: The number of candles used to calculate the Average True Range (measures volatility).
- `atr_multiplier`: Adjusts the total width of the grid. Higher multiplier = wider grid resistant to fast trends. Lower = tighter grid yielding more frequent fills.
- `recenter_pct`: The percentage deviation the price can drift from the grid center before triggering a full reset and re-centering of the grid.
- `leverage`: The isolated leverage to use for the perpetual position on Hyperliquid.
- `max_drawdown_pct`: The kill-switch limit! If your account's open drawdown hits this percentage, the bot will market-close all positions, cancel orders, and halt to protect capital.
- `candle_interval`: The timeframe for fetching candles (e.g., "15m", "1h") used for the SMA and ATR calculations.
- `recenter_check_interval_sec`: How often (in seconds) the bot checks if the current price has triggered the `recenter_pct`.

### 2. Build the Docker Image
Inside the project root directory, run the following command to build the image:
```bash
docker build -t rtrade-bot .
```

### 3. Run the Container
Because the bot uses an encrypted keystore, it will securely prompt you in the terminal for your keystore password when it boots. Therefore, you **must run the container in interactive mode** (`-it`).

Start the container and attach your terminal:
```bash
docker run -it --name rtrade-running rtrade-bot
```

**Note:** If you stop the container (either by crashing or pressing `Ctrl+C`), you can start and attach to it again later by running:
```bash
docker start -i rtrade-running
```

### Optional: Running Detached (No interactive password prompt)
If you want to run the bot silently in the background without needing to attach a terminal to enter your password, you have two options:

**Option A: Use an Environment File (Recommended)**
1. Create a `.env` file in the root directory. This file is ignored by git and docker, keeping your password safe locally.
2. Add your password to the file:
   ```env
   KEYSTORE_PASSWORD=your_actual_password_here
   ```
3. Run the container in detached mode (`-d`) passing the environment file:
   ```bash
   docker run -d --name rtrade-running --env-file .env rtrade-bot
   ```

**Option B: Hardcode Secret Key**
If you decide to hardcode your raw `secret_key` directly in `config.json` instead of using the secure keystore, the bot will bypass the password prompt. You can then run the Docker container in detached mode:
```bash
docker run -d --name rtrade-running rtrade-bot
```

## 🛠 Manual Local Run
If you prefer not to use Docker, ensure you have Python 3.11+ installed.
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt -c constraints.txt
python src/main.py
```
