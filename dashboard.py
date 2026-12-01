"""
Lightweight monitoring dashboard server for Stonks trading bot.
Serves a zero-dependency HTML/JS/CSS dashboard on LAN and exposes /api/state and /api/history.
Periodically snapshots equity and positions into a local SQLite database (WAL mode).
"""

import collections
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlparse

from config import config
from etoro_client import etoro_client

DB_PATH = Path("stonks.db")
LOG_PATH = Path("bot.log")
HTML_PATH = Path(__file__).parent / "dashboard.html"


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
    qty = float(p.get("units", p.get("amount", 0)) or 0)
    pnl_data = p.get("unrealizedPnL", {})
    pnl = (
        float(p.get("pnL", pnl_data.get("pnL", 0)) or 0)
        if isinstance(pnl_data, dict)
        else float(p.get("pnL", pnl_data) or 0)
    )
    entry = float(p.get("openRate", 0) or 0)
    current = float(p.get("closeRate", entry) or entry)
    symbol = str(
        p.get(
            "internalSymbolFull",
            p.get("symbol", p.get("instrumentID", p.get("instrumentId", ""))),
        )
    )
    return {
        "symbol": symbol,
        "qty": qty,
        "side": "long" if p.get("isBuy", True) else "short",
        "avg_entry_price": entry,
        "current_price": current,
        "market_value": float(p.get("amount", 0) or 0),
        "unrealized_pl": pnl,
        "unrealized_plpc": pnl / float(p.get("amount", 1) or 1) * 100,
    }


def serialize_order(o) -> dict:
    return {
        "id": str(o.get("orderId", o.get("orderID", ""))),
        "symbol": str(o.get("internalSymbolFull", o.get("instrumentId", ""))),
        "qty": float(o.get("units", 0) or 0),
        "side": str(o.get("transaction", "buy")).lower(),
        "type": str(o.get("orderType", "mit")).lower(),
        "order_class": "position-protection",
        "limit_price": o.get("triggerRate"),
        "stop_price": o.get("stopLossRate"),
        "trail_percent": None,
        "submitted_at": o.get("createDate"),
    }


_cache_lock = threading.Lock()
_state_cache: dict = {
    "data": None,
    "timestamp": 0.0,
}


def fetch_fresh_state() -> dict:
    if etoro_client is None:
        return {
            "account": {
                "equity": 0.0,
                "cash": 0.0,
                "buying_power": 0.0,
                "day_pnl": 0.0,
                "day_pnl_pct": 0.0,
                "status": "UNCONFIGURED",
                "currency": config.etoro.display_currency,
                "paper": config.etoro.demo_mode,
            },
            "positions": [],
            "orders": [],
            "logs": read_recent_logs(),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "error": "eToro API keys missing. Set ETORO_API_KEY and ETORO_USER_KEY in .env",
        }

    pnl_data = etoro_client.get_pnl()
    portfolio = pnl_data.get("clientPortfolio", pnl_data)
    balance_data = etoro_client.get_balance(config.etoro.display_currency)
    balance = balance_data.get("balance", balance_data)
    details = balance.get("equityDetails", {})
    exchange_rate = float(balance.get("exchangeRate", 1) or 1)
    equity = float(balance.get("displayBalance", balance.get("balance", 0)) or 0)
    cash = float(details.get("available", 0) or 0) * exchange_rate
    reserved = sum(
        float(o.get("amount", 0) or 0) for o in portfolio.get("ordersForOpen", [])
    )
    buying_power = (
        max(0, float(portfolio.get("credit", 0) or 0) - reserved) * exchange_rate
    )
    positions = [serialize_position(p) for p in portfolio.get("positions", [])]
    for position in positions:
        position["market_value"] *= exchange_rate
        position["unrealized_pl"] *= exchange_rate
    orders = [
        serialize_order(o)
        for o in (portfolio.get("ordersForOpen", []) + portfolio.get("orders", []))
    ]

    return {
        "account": {
            "equity": round(equity, 2),
            "cash": round(cash, 2),
            "buying_power": round(buying_power, 2),
            "day_pnl": round(
                float(portfolio.get("unrealizedPnL", 0) or 0) * exchange_rate, 2
            ),
            "day_pnl_pct": 0.0,
            "status": "ACTIVE",
            "currency": config.etoro.display_currency,
            "paper": config.etoro.demo_mode,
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
                cached["error"] = f"eToro API error: {e}"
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
                    "currency": config.etoro.display_currency,
                    "paper": config.etoro.demo_mode,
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
    """eToro exposes daily balance history; minute snapshots fill the recent chart."""
    if etoro_client is None:
        return
    try:
        with get_db() as conn:
            count_row = conn.execute("SELECT COUNT(*) FROM equity").fetchone()
            if count_row and count_row[0] > 0:
                return

        history = etoro_client.get_balance_history(config.etoro.display_currency)
        records = []
        for point in history.get("balances", history.get("history", [])):
            ts = int(datetime.fromisoformat(point["date"][:10]).timestamp())
            eq = float(
                point.get("displayTotalBalance", point.get("totalBalance", 0)) or 0
            )
            pnl = float(point.get("displayTotalPnl", point.get("totalPnl", 0)) or 0)
            records.append((ts, eq, eq, eq, pnl, 0))

        if records:
            with get_db() as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO equity (ts, equity, cash, buying_power, day_pnl, n_positions) VALUES (?, ?, ?, ?, ?, ?)",
                    records,
                )
            print(
                f"Backfilled {len(records)} equity points from eToro balance history."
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
