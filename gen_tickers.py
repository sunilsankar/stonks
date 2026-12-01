"""Generate eToro-tradable ARK holdings; eToro API rate limits apply."""

import time

import httpx

from config import config
from etoro_client import etoro_client

if etoro_client is None:
    raise SystemExit("Set ETORO_API_KEY and ETORO_USER_KEY before generating tickers")

symbols = set()
for fund in config.tickers.ark_funds:
    response = httpx.get(config.tickers.ark_api_url + fund, timeout=20)
    response.raise_for_status()
    symbols.update(
        str(holding.get("ticker", "")).upper()
        for holding in response.json()["holdings"]
        if holding.get("ticker")
    )

tradable = []
for symbol in sorted(symbols):
    instrument = etoro_client.search_instrument(symbol)
    if instrument and instrument.get("isCurrentlyTradable", False):
        tradable.append(symbol)
    time.sleep(0.55)

with open("ark_tickers.txt", "w") as file:
    file.write("\n".join(tradable) + "\n")
