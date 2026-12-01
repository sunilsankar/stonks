"""Small HTTP client for the eToro Public API."""

from uuid import uuid4

import httpx

from config import config


class EtoroClient:
    def __init__(
        self,
        api_key: str,
        user_key: str,
        demo: bool = True,
        http: httpx.Client | None = None,
    ):
        self.demo = demo
        self.http = http or httpx.Client(
            base_url="https://public-api.etoro.com",
            headers={"x-api-key": api_key, "x-user-key": user_key},
            timeout=20,
        )

    def request(self, method: str, path: str, **kwargs) -> dict:
        headers = kwargs.pop("headers", {})
        headers["x-request-id"] = str(uuid4())
        response = self.http.request(method, path, headers=headers, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    @property
    def environment(self) -> str:
        return "demo/" if self.demo else ""

    def get_pnl(self) -> dict:
        return self.request("GET", f"/api/v1/trading/info/{self.environment}pnl")

    def get_balance(self, currency: str = "EUR") -> dict:
        return self.request(
            "GET",
            "/api/v1/balances",
            params={"displayCurrency": currency, "expand": "equityDetails"},
        )

    def get_balance_history(self, currency: str = "EUR") -> dict:
        return self.request(
            "GET", "/api/v1/balances/history", params={"displayCurrency": currency}
        )

    def search_instrument(self, symbol: str) -> dict | None:
        data = self.request(
            "GET",
            "/api/v1/market-data/search",
            params={
                "fields": (
                    "instrumentId,internalSymbolFull,displayname,isCurrentlyTradable,"
                    "isExchangeOpen,currentRate"
                ),
                "pageSize": 100,
                "pageNumber": 1,
                "internalSymbolFull": symbol,
            },
        )
        items = data.get("items", [])
        return next(
            (
                item
                for item in items
                if str(item.get("internalSymbolFull", "")).upper() == symbol.upper()
            ),
            None,
        )

    def get_instruments(self, symbols: list[str]) -> list[dict]:
        instruments = []
        for start in range(0, len(symbols), 100):
            batch = symbols[start : start + 100]
            data = self.request(
                "GET",
                "/api/v2/market-data/instruments",
                params={"symbols": ",".join(batch)},
            )
            instruments.extend(data.get("instruments", []))
        return instruments

    def get_instruments_by_ids(self, instrument_ids: list[int]) -> list[dict]:
        instruments = []
        for start in range(0, len(instrument_ids), 100):
            batch = instrument_ids[start : start + 100]
            data = self.request(
                "GET",
                "/api/v2/market-data/instruments",
                params={"instrumentIds": ",".join(map(str, batch))},
            )
            instruments.extend(data.get("instruments", []))
        return instruments

    def get_rates(self, instrument_ids: list[int]) -> dict[int, dict]:
        rates = {}
        for start in range(0, len(instrument_ids), 100):
            batch = instrument_ids[start : start + 100]
            data = self.request(
                "GET",
                "/api/v1/market-data/instruments/rates",
                params={"instrumentIds": ",".join(map(str, batch))},
            )
            for rate in data.get("rates", []):
                rates[int(rate.get("instrumentID", rate.get("instrumentId")))] = rate
        return rates

    def get_eligibility(self, instrument_ids: list[int]) -> dict[int, dict]:
        eligibilities = {}
        for start in range(0, len(instrument_ids), 100):
            batch = instrument_ids[start : start + 100]
            data = self.request(
                "POST",
                f"/api/v2/trading/info/{self.environment}eligibility",
                json={"instrumentIds": batch, "currency": "USD"},
            )
            eligibilities.update(
                {
                    int(item["instrumentId"]): item
                    for item in data.get("eligibilities", [])
                }
            )
        return eligibilities

    def place_order(self, payload: dict) -> dict:
        return self.request(
            "POST",
            f"/api/v3/trading/execution/{self.environment}orders",
            json=payload,
        )

    def lookup_order(self, order_id: int) -> dict:
        return self.request(
            "GET",
            f"/api/v2/trading/info/{self.environment}orders:lookup",
            params={"orderId": order_id},
        )

    def cancel_order(self, order_id: int) -> dict:
        return self.request(
            "DELETE",
            f"/api/v3/trading/execution/{self.environment}orders/{order_id}",
        )

    def update_position(self, position_id: int, payload: dict) -> dict:
        return self.request(
            "PATCH",
            f"/api/v2/trading/{self.environment}positions/{position_id}",
            json=payload,
        )

    def close_position(self, position_id: int, instrument_id: int) -> dict:
        return self.request(
            "POST",
            f"/api/v1/trading/execution/{self.environment}"
            f"market-close-orders/positions/{position_id}",
            json={"InstrumentId": instrument_id, "UnitsToDeduct": None},
        )


etoro_client = (
    EtoroClient(
        config.etoro.api_key,
        config.etoro.user_key,
        demo=config.etoro.demo_mode,
    )
    if config.etoro.api_key and config.etoro.user_key
    else None
)
