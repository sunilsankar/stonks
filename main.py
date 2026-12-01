"""eToro-backed swing trading bot."""

import logging
from logging.handlers import RotatingFileHandler
import time
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from rich.console import Console

from config import config
from etoro_client import etoro_client
from screener import analyze_stock, get_current_price_and_ema, get_market_regime


class TradeIdea(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    ticker: str
    instrument_id: int
    side: Literal["buy", "sell"] = "buy"
    action: Literal["BUY (MIT)", "SELL SHORT (MIT)"] = "BUY (MIT)"
    quantity: float = Field(..., gt=0)
    entry_price: float
    stop_loss: float
    target_price: float
    potential_gain_percent: float
    potential_profit: float
    risk_reward_ratio: float
    total_capital: float
    capital_percent_of_account: float
    max_loss: float
    sma_50: float
    sma_200: float
    fx_rate: float = 1.0

    def to_dict(self):
        return self.model_dump()


class TeeConsole:
    """Tees Rich console output to terminal and a rotating plain-text log file."""

    def __init__(
        self,
        log_path: str = "bot.log",
        max_bytes: int = 1_000_000,
        backup_count: int = 2,
    ):
        self._term = Console()
        self._file_console = Console(no_color=True, width=120)
        self._handler = RotatingFileHandler(
            log_path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
        )
        self._handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))

    def print(self, *args, **kwargs):
        self._term.print(*args, **kwargs)
        with self._file_console.capture() as capture:
            self._file_console.print(*args, **kwargs)
        text = capture.get().rstrip()
        if text:
            self._handler.emit(
                logging.LogRecord("bot", logging.INFO, "", 0, text, (), None)
            )

    def __getattr__(self, name):
        return getattr(self._term, name)


console = TeeConsole()
has_valid_credentials = etoro_client is not None
AMSTERDAM = ZoneInfo("Europe/Amsterdam")


def _portfolio() -> dict:
    if etoro_client is None:
        raise RuntimeError("eToro credentials are not configured")
    data = etoro_client.get_pnl()
    return data.get("clientPortfolio", data)


def _field(obj: dict, *names, default=None):
    return next((obj[name] for name in names if obj.get(name) is not None), default)


def _positions() -> list[dict]:
    assert etoro_client is not None
    positions = _portfolio().get("positions", [])
    if not positions:
        return positions
    ids = [_instrument_id(p) for p in positions]
    metadata = {
        int(_field(item, "instrumentId", "instrumentID")): item
        for item in etoro_client.get_instruments_by_ids(ids)
    }
    rates = etoro_client.get_rates(ids)
    for position in positions:
        instrument_id = _instrument_id(position)
        instrument = metadata.get(instrument_id, {})
        rate = rates.get(instrument_id, {})
        position["internalSymbolFull"] = _field(
            instrument, "symbol", "internalSymbolFull", default=_symbol(position)
        )
        position["currentRate"] = _field(
            rate, "lastExecution", "bid", "ask", default=position.get("openRate", 0)
        )
    return positions


def _instrument_id(position: dict) -> int:
    return int(_field(position, "instrumentId", "instrumentID"))


def _position_id(position: dict) -> int:
    return int(_field(position, "positionId", "positionID"))


def _symbol(position: dict) -> str:
    return str(
        _field(
            position, "internalSymbolFull", "symbol", default=_instrument_id(position)
        )
    )


def _available_cash_usd(portfolio: dict) -> float:
    credit = float(portfolio.get("credit", 0))
    reserved = sum(
        float(order.get("amount", 0) or 0)
        for order in portfolio.get("ordersForOpen", [])
        if int(order.get("mirrorID", 0) or 0) == 0
    )
    reserved += sum(
        float(order.get("amount", 0) or 0) for order in portfolio.get("orders", [])
    )
    return max(0.0, credit - reserved)


def _equity_usd(portfolio: dict) -> float:
    balance_data = etoro_client.get_balance("USD") if etoro_client else {}
    balance = balance_data.get("balance", balance_data)
    details = balance.get("equityDetails", {}) if isinstance(balance, dict) else {}
    available = details.get("available")
    invested = details.get("totalUsedMargin")
    if available is not None and invested is not None:
        return (
            float(available)
            + float(invested)
            + float(portfolio.get("unrealizedPnL", 0) or 0)
        )
    return (
        float(portfolio.get("credit", 0) or 0)
        + sum(
            float(position.get("amount", 0) or 0)
            for position in portfolio.get("positions", [])
        )
        + float(portfolio.get("unrealizedPnL", 0) or 0)
    )


def filter_results(
    results: list[TradeIdea], available_capital: float
) -> list[TradeIdea]:
    filtered = []
    remaining = available_capital
    for trade in results:
        if trade.total_capital <= remaining:
            filtered.append(trade)
            remaining -= trade.total_capital
    return filtered


def analyze(ticker_file: str) -> list[TradeIdea]:
    """Analyze the watchlist; eToro accepts fractional units for many instruments."""
    with open(ticker_file) as f:
        tickers = [line.strip() for line in f if line.strip()]
    if etoro_client is None:
        raise RuntimeError("eToro credentials are not configured")

    portfolio = _portfolio()
    equity = _equity_usd(portfolio)
    is_bullish = get_market_regime()
    long_multiplier = (
        config.analysis.bull_long_multiplier
        if is_bullish
        else config.analysis.bear_long_multiplier
    )
    short_multiplier = (
        config.analysis.bull_short_multiplier
        if is_bullish
        else config.analysis.bear_short_multiplier
    )
    instruments = etoro_client.get_instruments(tickers)
    by_symbol = {
        str(_field(item, "symbol", "internalSymbolFull", default="")).upper(): item
        for item in instruments
    }
    ids = [int(_field(item, "instrumentId", "instrumentID")) for item in instruments]
    rates = etoro_client.get_rates(ids)
    eligibilities = etoro_client.get_eligibility(ids)
    results = []
    for ticker in tickers:
        instrument = by_symbol.get(ticker.upper())
        if instrument is None and ticker.upper().endswith(".AS"):
            # eToro may list Euronext shares without the exchange suffix
            instrument = by_symbol.get(ticker.upper().removesuffix(".AS"))
        if not instrument or not instrument.get("isCurrentlyTradable", True):
            continue
        instrument_id = int(_field(instrument, "instrumentId", "instrumentID"))
        rate = rates.get(instrument_id)
        if not rate:
            continue
        fx = float(
            _field(rate, "conversionRateAsk", "conversionRateBid", default=1) or 1
        )
        eligibility = eligibilities.get(instrument_id, {})
        if not eligibility.get("allowOpenPosition", False):
            continue
        result = analyze_stock(
            ticker,
            equity,
            console,
            long_multiplier,
            short_multiplier,
            usd_per_local=fx,
        )
        if result:
            result["instrument_id"] = instrument_id
            result["fx_rate"] = fx
            results.append(TradeIdea(**result))
    return sorted(results, key=lambda idea: idea.potential_gain_percent, reverse=True)


def get_available_capital() -> float:
    """Return free eToro trading credit in USD (the API's order currency)."""
    return _available_cash_usd(_portfolio())


def get_positions_for_ema_exit(ema_period: int) -> list[tuple[dict, float, float, str]]:
    failing = []
    for position in _positions():
        symbol = _symbol(position)
        result = get_current_price_and_ema(symbol, ema_period)
        if result is None:
            continue
        price, ema = result
        is_long = bool(position.get("isBuy"))
        if (is_long and price < ema) or (not is_long and price > ema):
            failing.append((position, price, ema, "long" if is_long else "short"))
    return failing


def get_positions_for_trailing_stop(
    long_activation: float, short_activation: float
) -> list[tuple]:
    eligible = []
    for position in _positions():
        entry = float(_field(position, "openRate", default=0) or 0)
        rate = float(_field(position, "currentRate", default=entry) or entry)
        if entry <= 0:
            continue
        is_long = bool(position.get("isBuy"))
        gain = ((rate - entry) if is_long else (entry - rate)) / entry * 100
        activation = long_activation if is_long else short_activation
        if gain >= activation and not position.get("isTslEnabled", False):
            eligible.append(
                (position, entry, rate, gain, "long" if is_long else "short")
            )
    return eligible


def close_position(position: dict) -> bool:
    if etoro_client is None:
        return False
    try:
        etoro_client.close_position(_position_id(position), _instrument_id(position))
        console.print(f"[green]Close submitted for {_symbol(position)}[/green]")
        return True
    except Exception as e:
        console.print(f"[red]Failed to close {_symbol(position)}: {e}[/red]")
        return False


def place_bracket_order(trade: TradeIdea) -> bool:
    """Submit an eToro MIT entry with position-attached stop and target."""
    try:
        if etoro_client is None:
            return False
        eligibility = etoro_client.get_eligibility([trade.instrument_id]).get(
            trade.instrument_id, {}
        )
        if not eligibility.get("allowOpenPosition") or not eligibility.get(
            "allowMitOrders"
        ):
            console.print(
                f"[yellow]Skipping {trade.ticker}: MIT entry not eligible[/yellow]"
            )
            return False
        payload = {
            "instrumentId": trade.instrument_id,
            "transaction": "buy" if trade.side == "buy" else "sellShort",
            "orderType": "mit",
            "triggerRate": trade.entry_price,
            "units": trade.quantity,
            "stopLossRate": trade.stop_loss,
            "takeProfitRate": trade.target_price,
        }
        response = etoro_client.place_order(payload)
        console.print(
            f"[green]{trade.action} submitted for {trade.ticker}: "
            f"{response.get('orderId', response.get('referenceId', 'accepted'))}[/green]"
        )
        return True
    except Exception as e:
        console.print(f"[red]Failed to place order for {trade.ticker}: {e}[/red]")
        return False


def run_trading_cycle():
    if etoro_client is None:
        console.print("[red]eToro credentials missing; no trading cycle run[/red]")
        return
    now = datetime.now(AMSTERDAM)
    console.print(f"\n[bold blue]Trading cycle {now:%Y-%m-%d %H:%M %Z}[/bold blue]")
    positions = _positions()
    closing_ids = set()
    if config.exit.calendar_exit_enabled:
        cutoff = now - timedelta(days=config.exit.max_hold_days)
        for position in positions:
            opened = _field(position, "openDateTime", "openDate")
            if not opened:
                continue
            try:
                entry_dt = datetime.fromisoformat(opened)
                if entry_dt.tzinfo is None:
                    entry_dt = entry_dt.replace(tzinfo=AMSTERDAM)
                if entry_dt < cutoff:
                    closing_ids.add(_position_id(position))
            except ValueError:
                continue
    if config.exit.ema_exit_enabled:
        closing_ids.update(
            _position_id(position)
            for position, *_ in get_positions_for_ema_exit(config.exit.ema_period)
        )
    for position in positions:
        if _position_id(position) in closing_ids:
            close_position(position)

    if config.exit.trailing_stop_enabled:
        for position, _, _, gain, side in get_positions_for_trailing_stop(
            config.exit.trailing_stop_activation_pct,
            config.exit.short_trailing_stop_activation_pct,
        ):
            trail = (
                config.exit.trailing_stop_trail_pct
                if side == "long"
                else config.exit.short_trailing_stop_trail_pct
            )
            try:
                current = float(
                    position.get("currentRate", position.get("openRate", 0))
                )
                proposed = current * (
                    1 - trail / 100 if side == "long" else 1 + trail / 100
                )
                existing = float(position.get("stopLossRate", 0) or 0)
                stop_rate = proposed
                if existing > 0:
                    stop_rate = (
                        max(proposed, existing)
                        if side == "long"
                        else min(proposed, existing)
                    )
                etoro_client.update_position(
                    _position_id(position),
                    {"stopLossRate": stop_rate, "stopLossType": "trailing"},
                )
                console.print(
                    f"[cyan]Trailing stop update submitted ({gain:.2f}%): {_symbol(position)}[/cyan]"
                )
            except Exception as e:
                console.print(
                    f"[red]Trailing stop update failed for {_symbol(position)}: {e}[/red]"
                )

    portfolio = _portfolio()
    held = {_instrument_id(p) for p in portfolio.get("positions", [])}
    pending = {
        int(_field(order, "instrumentId", "instrumentID", default=-1))
        for order in portfolio.get("ordersForOpen", []) + portfolio.get("orders", [])
    }
    capital = get_available_capital()
    ideas = filter_results(analyze(str(config.tickers.file_path)), capital)
    for trade in ideas:
        if trade.instrument_id in held or trade.instrument_id in pending:
            console.print(
                f"[dim]Skipping {trade.ticker}: position/order already exists[/dim]"
            )
        else:
            place_bracket_order(trade)
            pending.add(trade.instrument_id)


def calculate_run_times(open_time: datetime, close_time: datetime) -> list[datetime]:
    duration = close_time - open_time
    return [open_time, open_time + duration / 2, close_time - timedelta(minutes=30)]


def sleep_until_tomorrow(now: datetime):
    tomorrow = (now + timedelta(days=1)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    time.sleep(max((tomorrow - now).total_seconds(), 60))


def bot_main():
    """Run three weekday scans across European and US sessions."""
    while True:
        now = datetime.now(AMSTERDAM)
        if now.weekday() >= 5:
            sleep_until_tomorrow(now)
            continue
        run_times = [
            now.replace(hour=h, minute=m, second=0, microsecond=0)
            for h, m in ((9, 15), (16, 0), (20, 30))
        ]
        next_run = next((run for run in run_times if now < run), None)
        if next_run is None:
            sleep_until_tomorrow(now)
            continue
        time.sleep(max((next_run - now).total_seconds(), 0))
        run_trading_cycle()


def main():
    import sys

    if not config.exit.any_exit_enabled:
        console.print("[red]Error: at least one exit mode must be enabled[/red]")
        return
    if not has_valid_credentials:
        console.print(
            "[red]eToro API keys missing; set ETORO_API_KEY and ETORO_USER_KEY[/red]"
        )
        return
    console.print(
        f"[dim]eToro {'Demo' if config.etoro.demo_mode else 'LIVE'} account[/dim]"
    )
    if "--scan" in sys.argv:
        for idea in analyze(str(config.tickers.file_path)):
            console.print(idea.model_dump())
    elif "--now" in sys.argv or "--once" in sys.argv:
        run_trading_cycle()
    else:
        bot_main()


if __name__ == "__main__":
    main()
