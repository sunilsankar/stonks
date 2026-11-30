"""
Self-check test for dashboard server, endpoints, and TeeConsole logging.
"""

import http.client
import json
import os
from pathlib import Path
import threading
import time

from main import TeeConsole
import dashboard


def test_tee_console():
    test_log = "test_run.log"
    if os.path.exists(test_log):
        os.remove(test_log)

    c = TeeConsole(log_path=test_log, max_bytes=1000, backup_count=1)
    c.print("[green]System initialized[/green]")
    c.print("[bold red]Simulated trade warning[/bold red]")

    with open(test_log, "r", encoding="utf-8") as f:
        content = f.read()
    assert "System initialized" in content, (
        f"Expected initialization message in log, got: {content}"
    )
    assert "Simulated trade warning" in content, (
        f"Expected warning in log, got: {content}"
    )
    assert "[green]" not in content, "ANSI tags should be stripped in log file"
    os.remove(test_log)
    print("✓ TeeConsole test passed")


def test_db_and_endpoints():
    dashboard.init_db()
    with dashboard.get_db() as conn:
        conn.execute("DELETE FROM equity")
        now = int(time.time())
        # Insert 10 synthetic points
        for i in range(10):
            conn.execute(
                "INSERT INTO equity (ts, equity, cash, buying_power, day_pnl, n_positions) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    now - (10 - i) * 60,
                    100000.0 + i * 100,
                    50000.0,
                    100000.0,
                    i * 100,
                    1,
                ),
            )

    history = dashboard.get_history(hours=24)
    assert len(history) == 10, f"Expected 10 history rows, got {len(history)}"
    assert history[-1]["equity"] == 100900.0, f"Unexpected latest equity: {history[-1]}"
    print("✓ SQLite history query passed")

    # Start test HTTP server on port 8999
    server = dashboard.ThreadingHTTPServer(
        ("127.0.0.1", 8999), dashboard.DashboardHandler
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    time.sleep(0.5)

    try:
        conn = http.client.HTTPConnection("127.0.0.1", 8999, timeout=5)

        # 1. Test GET /
        conn.request("GET", "/")
        resp = conn.getresponse()
        assert resp.status == 200, f"GET / status: {resp.status}"
        html_body = resp.read().decode("utf-8")
        assert "<title>Stonks Trading Dashboard</title>" in html_body
        print("✓ GET / returned dashboard HTML")

        # 2. Test GET /api/state
        conn.request("GET", "/api/state")
        resp = conn.getresponse()
        assert resp.status == 200, f"GET /api/state status: {resp.status}"
        state_data = json.loads(resp.read().decode("utf-8"))
        assert "account" in state_data
        assert "positions" in state_data
        assert "orders" in state_data
        assert "logs" in state_data
        print("✓ GET /api/state returned valid JSON schema")

        # 3. Test GET /api/history?hours=24
        conn.request("GET", "/api/history?hours=24")
        resp = conn.getresponse()
        assert resp.status == 200, f"GET /api/history status: {resp.status}"
        hist_data = json.loads(resp.read().decode("utf-8"))
        assert len(hist_data) == 10
        print("✓ GET /api/history returned expected snapshot rows")

    finally:
        server.shutdown()
        server.server_close()
        # Clean up test DB artifacts
        if Path("stonks.db").exists():
            try:
                os.remove("stonks.db")
            except Exception:
                pass


if __name__ == "__main__":
    test_tee_console()
    test_db_and_endpoints()
    print("\nALL VERIFICATION CHECKS PASSED SUCCESSFULLY!")
