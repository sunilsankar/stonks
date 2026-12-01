# Stonks

Python swing-trading bot using the eToro Public API for account data and order execution, with Yahoo Finance daily data for screening. Supports instruments available on eToro, including Amsterdam-listed shares when the corresponding `.AS` symbol is available.

> **Risk warning:** This is an experimental hobby project, not financial advice. Trading can result in substantial losses. Test in eToro Demo and verify every instrument and order before enabling a real account.

## Strategy

- Longs: price above the 200-day SMA and within the configured pullback range of the 50-day SMA.
- Shorts: the inverse setup, if eToro allows shorting the instrument.
- Volume confirmation, stop loss near the 50-day SMA, and a configurable risk/reward target.
- Position risk is calculated in the API's USD trading currency, including the instrument's USD conversion rate. Dashboard account figures use the configured display currency (EUR by default).
- The default risk budget is 0.5% of account equity per trade.

The strategy has not been backtested for eToro execution, fees, or Amsterdam listings. eToro instrument eligibility, spreads, trading hours, and stop behavior vary; the bot skips instruments it cannot resolve or trade.

## Setup

Requires Python 3.13+ and `uv`.

```bash
uv sync
```

Create `.env` with an eToro Public API key and a user key from eToro API Key Management. Demo mode is on by default:

```dotenv
ETORO_API_KEY=your_public_api_key
ETORO_USER_KEY=your_demo_user_key
ETORO_DEMO=true
DISPLAY_CURRENCY=EUR
TICKER_FILE=tickers.txt
```

Use the Demo user key for testing. Set `ETORO_DEMO=false` only when intentionally connecting the real account.

## Run

```bash
# Dry scan only; no orders
uv run python main.py --scan

# One trading cycle
uv run python main.py --now

# Scheduled weekday cycles across European and US sessions
uv run python main.py

# Monitoring dashboard
uv run python dashboard.py
```

The bot sends market-if-touched (MIT) entry orders with stop-loss and take-profit attached. eToro processes orders asynchronously; API acceptance is not a fill guarantee. The scheduler uses Amsterdam local time and instrument eligibility is checked before entry. eToro does not provide an exchange calendar through this API, so holidays and session boundaries are ultimately enforced by eToro.

## Watchlist

`tickers.txt` accepts Yahoo Finance symbols, one per line. Dutch listings use `.AS` (for example `ASML.AS`, `INGA.AS`, `ADYEN.AS`). Availability on Yahoo Finance does not guarantee that eToro offers that exact instrument; each symbol is resolved against eToro at scan time.

`uv run python gen_tickers.py` builds an ARK holdings list of symbols eToro reports as tradable. It uses rate-limited per-symbol API lookups and is separate from the hand-maintained watchlist.

## Configuration

Strategy defaults and environment-variable overrides are in `config.py`. Credentials are never stored in the repository. Useful settings include `EMA_EXIT`, `EMA_PERIOD`, `MAX_DAYS`, `TRAILING_STOP`, `TRAILING_STOP_ACTIVATION`, `TRAILING_STOP_TRAIL`, `BASE_RISK_PERCENT`, and `RISK_REWARD_RATIO`.

## Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest
```
