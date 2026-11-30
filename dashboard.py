"""
Lightweight monitoring dashboard server for Stonks trading bot.
Serves a zero-dependency HTML/JS/CSS dashboard on LAN and exposes /api/state and /api/history.
Periodically snapshots equity and positions into a local SQLite database (WAL mode).
"""

import collections
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlparse

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import QueryOrderStatus
from alpaca.trading.requests import GetOrdersRequest, GetPortfolioHistoryRequest

from config import config

DB_PATH = Path("stonks.db")
LOG_PATH = Path("bot.log")
HTML_PATH = Path(__file__).parent / "dashboard.html"

# shortcut: unauthenticated client fallback when keys missing, user must set ALPACA_API_KEY and ALPACA_SECRET_KEY in .env
trading_client: TradingClient | None = None
if config.alpaca.api_key and config.alpaca.secret_key:
    try:
        trading_client = TradingClient(
            config.alpaca.api_key,
            config.alpaca.secret_key,
            paper=config.alpaca.paper_trading,
        )
    except Exception as e:
        print(f"Warning: Failed to initialize Alpaca TradingClient: {e}")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db() -> None:
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS equity (
                ts INTEGER PRIMARY KEY,
                equity REAL NOT NULL,
                cash REAL NOT NULL,
                buying_power REAL NOT NULL,
                day_pnl REAL NOT NULL,
                n_positions INTEGER NOT NULL
            );
        """)


def read_recent_logs(max_lines: int = 200) -> list[str]:
    if not LOG_PATH.exists():
        return []
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            return [line.rstrip() for line in collections.deque(f, maxlen=max_lines)]
    except Exception:
        return []


def serialize_position(p) -> dict:
    qty = float(p.qty) if getattr(p, "qty", None) is not None else 0.0
    return {
        "symbol": str(p.symbol),
        "qty": qty,
        "side": "long" if qty > 0 else "short",
        "avg_entry_price": (
            float(p.avg_entry_price)
            if getattr(p, "avg_entry_price", None) is not None
            else 0.0
        ),
        "current_price": (
            float(p.current_price)
            if getattr(p, "current_price", None) is not None
            else 0.0
        ),
        "market_value": (
            float(p.market_value)
            if getattr(p, "market_value", None) is not None
            else 0.0
        ),
        "unrealized_pl": (
            float(p.unrealized_pl)
            if getattr(p, "unrealized_pl", None) is not None
            else 0.0
        ),
        "unrealized_plpc": (
            float(p.unrealized_plpc) * 100
            if getattr(p, "unrealized_plpc", None) is not None
            else 0.0
        ),
    }


def serialize_order(o) -> dict:
    side_val = getattr(o.side, "value", o.side)
    type_obj = getattr(o, "order_type", None) or getattr(o, "type", None)
    type_val = getattr(type_obj, "value", str(type_obj)) if type_obj else "unknown"
    class_obj = getattr(o, "order_class", None)
    class_val = getattr(class_obj, "value", str(class_obj)) if class_obj else "simple"

    return {
        "id": str(o.id),
        "symbol": str(o.symbol),
        "qty": float(o.qty) if getattr(o, "qty", None) is not None else 0.0,
        "side": str(side_val).lower(),
        "type": str(type_val).lower(),
        "order_class": str(class_val).lower(),
        "limit_price": (
            float(o.limit_price)
            if getattr(o, "limit_price", None) is not None
            else None
        ),
        "stop_price": (
            float(o.stop_price) if getattr(o, "stop_price", None) is not None else None
        ),
        "trail_percent": (
            float(o.trail_percent)
            if getattr(o, "trail_percent", None) is not None
            else None
        ),
        "submitted_at": (
            o.submitted_at.isoformat()
            if getattr(o, "submitted_at", None) is not None
            else None
        ),
    }


_cache_lock = threading.Lock()
_state_cache: dict = {
    "data": None,
    "timestamp": 0.0,
}


def fetch_fresh_state() -> dict:
    if trading_client is None:
        return {
            "account": {
                "equity": 0.0,
                "cash": 0.0,
                "buying_power": 0.0,
                "day_pnl": 0.0,
                "day_pnl_pct": 0.0,
                "status": "UNCONFIGURED",
                "currency": "USD",
                "paper": config.alpaca.paper_trading,
            },
            "positions": [],
            "orders": [],
            "logs": read_recent_logs(),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "error": "Alpaca API credentials missing. Set ALPACA_API_KEY and ALPACA_SECRET_KEY in .env",
        }

    account = trading_client.get_account()
    equity_val = getattr(account, "equity", None)
    equity = float(equity_val) if equity_val is not None else 0.0
    cash_val = getattr(account, "cash", None)
    cash = float(cash_val) if cash_val is not None else 0.0
    bp_val = getattr(account, "buying_power", None)
    buying_power = float(bp_val) if bp_val is not None else 0.0
    last_equity_val = getattr(account, "last_equity", None)
    last_equity = float(last_equity_val) if last_equity_val is not None else equity
    day_pnl = equity - last_equity
    day_pnl_pct = (day_pnl / last_equity * 100) if last_equity > 0 else 0.0

    raw_positions = trading_client.get_all_positions()
    positions = [serialize_position(p) for p in raw_positions]

    raw_orders = trading_client.get_orders(
        GetOrdersRequest(status=QueryOrderStatus.OPEN)
    )
    orders = [serialize_order(o) for o in raw_orders]

    return {
        "account": {
            "equity": round(equity, 2),
            "cash": round(cash, 2),
            "buying_power": round(buying_power, 2),
            "day_pnl": round(day_pnl, 2),
            "day_pnl_pct": round(day_pnl_pct, 2),
            "status": str(getattr(account, "status", "ACTIVE")),
            "currency": str(getattr(account, "currency", "USD")),
            "paper": config.alpaca.paper_trading,
        },
        "positions": positions,
        "orders": orders,
        "logs": read_recent_logs(),
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
    }


def get_state(force: bool = False) -> dict:
    now = time.time()
    with _cache_lock:
        if (
            not force
            and _state_cache["data"] is not None
            and (now - _state_cache["timestamp"] < 10.0)
        ):
            cached = dict(_state_cache["data"])
            cached["logs"] = read_recent_logs()
            return cached

    try:
        fresh = fetch_fresh_state()
        with _cache_lock:
            _state_cache["data"] = fresh
            _state_cache["timestamp"] = now
        return fresh
    except Exception as e:
        with _cache_lock:
            if _state_cache["data"] is not None:
                cached = dict(_state_cache["data"])
                cached["error"] = f"Alpaca API error: {e}"
                cached["logs"] = read_recent_logs()
                return cached
            return {
                "account": {
                    "equity": 0.0,
                    "cash": 0.0,
                    "buying_power": 0.0,
                    "day_pnl": 0.0,
                    "day_pnl_pct": 0.0,
                    "status": "ERROR",
                    "currency": "USD",
                    "paper": config.alpaca.paper_trading,
                },
                "positions": [],
                "orders": [],
                "logs": read_recent_logs(),
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "error": str(e),
            }


def get_history(hours: int = 24) -> list[dict]:
    cutoff = int(time.time()) - (hours * 3600)
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT ts, equity, cash, buying_power, day_pnl, n_positions FROM equity WHERE ts >= ? ORDER BY ts ASC",
            (cutoff,),
        )
        rows = [dict(row) for row in cursor.fetchall()]

    # shortcut: simple stride downsampling to max 300 points for canvas chart performance, upgrade to LTTB if shape fidelity suffers
    if len(rows) > 300:
        step = len(rows) // 300
        sampled = rows[::step]
        if rows and sampled[-1] != rows[-1]:
            sampled.append(rows[-1])
        return sampled
    return rows


def backfill_history() -> None:
    """Seeds equity history from Alpaca on startup if database has no records."""
    if trading_client is None:
        return
    try:
        with get_db() as conn:
            count_row = conn.execute("SELECT COUNT(*) FROM equity").fetchone()
            if count_row and count_row[0] > 0:
                return

        req = GetPortfolioHistoryRequest(period="1M", timeframe="1D")
        hist = trading_client.get_portfolio_history(req)
        timestamps = getattr(hist, "timestamp", None)
        equities = getattr(hist, "equity", None)
        profits = getattr(hist, "profit_loss", None)
        if not timestamps or not equities:
            return

        records = []
        for i in range(len(timestamps)):
            ts = int(timestamps[i])
            eq = float(equities[i]) if equities[i] is not None else 0.0
            pnl = (
                float(profits[i])
                if (profits and i < len(profits) and profits[i] is not None)
                else 0.0
            )
            records.append((ts, eq, eq, eq, pnl, 0))

        if records:
            with get_db() as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO equity (ts, equity, cash, buying_power, day_pnl, n_positions) VALUES (?, ?, ?, ?, ?, ?)",
                    records,
                )
            print(
                f"Backfilled {len(records)} equity points from Alpaca portfolio history."
            )
    except Exception as e:
        # shortcut: best-effort history backfill, skips cleanly on error and relies on minute snapshots
        print(f"History backfill skipped: {e}")


def snapshot_worker() -> None:
    """Runs every 60 seconds to store equity snapshot and prune old records."""
    while True:
        try:
            state = get_state(force=True)
            acct = state.get("account", {})
            positions = state.get("positions", [])
            equity = acct.get("equity", 0.0)
            if equity > 0:
                ts = int(time.time())
                with get_db() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO equity (ts, equity, cash, buying_power, day_pnl, n_positions) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            ts,
                            equity,
                            acct.get("cash", 0.0),
                            acct.get("buying_power", 0.0),
                            acct.get("day_pnl", 0.0),
                            len(positions),
                        ),
                    )
                    # Prune records older than 90 days
                    cutoff_90d = ts - (90 * 86400)
                    conn.execute("DELETE FROM equity WHERE ts < ?", (cutoff_90d,))
        except Exception as e:
            print(f"Snapshot worker error: {e}")
        time.sleep(60)


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Silence default stderr request logging to keep console clean
        pass

    def send_json(self, status: int, data: dict | list) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        path = url.path

        if path in ("/", "/index.html"):
            if not HTML_PATH.exists():
                self.send_error(404, "dashboard.html not found")
                return
            content = HTML_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path == "/api/state":
            state = get_state()
            self.send_json(200, state)
            return

        if path == "/api/history":
            params = parse_qs(url.query)
            hours = 24
            if "hours" in params:
                try:
                    hours = int(params["hours"][0])
                except (ValueError, IndexError):
                    hours = 24
            history = get_history(hours=hours)
            self.send_json(200, history)
            return

        self.send_error(404, "Not Found")


def main() -> None:
    init_db()
    backfill_history()

    thread = threading.Thread(target=snapshot_worker, daemon=True)
    thread.start()

    port = int(os.getenv("PORT") or os.getenv("DASHBOARD_PORT") or "8000")
    server_address = ("0.0.0.0", port)
    httpd = ThreadingHTTPServer(server_address, DashboardHandler)
    print(f"Stonks Dashboard running at http://0.0.0.0:{port} (LAN accessible)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard...")
        httpd.server_close()


if __name__ == "__main__":
    main()
