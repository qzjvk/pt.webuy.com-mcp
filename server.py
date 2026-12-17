#!/usr/bin/env python3
"""pt.webuy.com MCP server.

Exposes CeX Portugal (pt.webuy.com) prices as MCP tools:

  * search_products - find products (Algolia-backed) with buy + sell prices
  * get_prices      - both price values for one product:
                        - buy  price from https://pt.webuy.com       (retail)
                        - sell price from https://pt.webuy.com/sell  (trade-in)
  * cex_health      - connectivity/config check

Runs on stdio with zero third-party dependencies:

    python3 server.py

Register it with an MCP client, e.g. OpenCode (~/.config/opencode/opencode.json):

    "mcp": { "servers": { "pt-webuy": {
        "type": "local",
        "command": ["python3", "/path/to/pt.webuy.com-mcp/server.py"]
    } } }
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cex_client import CeXClient, CexError  # noqa: E402
from mcp_core import Tool, run_stdio_server  # noqa: E402

SERVER_NAME = "pt-webuy-mcp"
SERVER_VERSION = "1.0.0"

INSTRUCTIONS = (
    "CeX Portugal (pt.webuy.com) price lookup. "
    "Use search_products to find a product, then get_prices with its boxId "
    "(EAN barcode) or name to retrieve the retail buy price "
    "(https://pt.webuy.com) and the trade-in sell price "
    "(https://pt.webuy.com/sell) in EUR."
)

_client: CeXClient | None = None


def client() -> CeXClient:
    global _client
    if _client is None:
        _client = CeXClient(
            timeout=float(os.environ.get("CEX_MCP_TIMEOUT", "15")),
            retries=int(os.environ.get("CEX_MCP_RETRIES", "2")),
        )
    return _client


# --------------------------------------------------------------------- tools
def tool_search_products(args: dict) -> dict:
    query = str(args["query"]).strip()
    limit = int(args.get("limit", 8) or 8)
    hits = client().search(query, limit=limit)
    return {
        "query": query,
        "count": len(hits),
        "priceSources": {
            "buyPrice": "https://pt.webuy.com (retail)",
            "sellCashPrice/sellExchangePrice": "https://pt.webuy.com/sell (trade-in)",
        },
        "products": hits,
    }


def tool_get_prices(args: dict) -> dict:
    product = str(args["product"]).strip()
    return client().resolve_and_price(product)


def tool_cex_health(args: dict) -> dict:
    return client().health()


TOOLS = [
    Tool(
        name="search_products",
        description=(
            "Search CeX Portugal (pt.webuy.com) products by name. Returns matching "
            "items with boxId (EAN), category, retail buy price and trade-in sell "
            "prices in EUR. Use get_prices for authoritative detail on one item."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Product name or keywords, e.g. 'zelda tears of the kingdom'",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results (1-20, default 8)",
                    "minimum": 1,
                    "maximum": 20,
                },
            },
            "required": ["query"],
        },
        handler=tool_search_products,
    ),
    Tool(
        name="get_prices",
        description=(
            "Get BOTH price values for one CeX Portugal product: (1) the buy/retail "
            "price from https://pt.webuy.com and (2) the trade-in sell price from "
            "https://pt.webuy.com/sell (cash and voucher/exchange values), plus stock "
            "and price history. Accepts a boxId/EAN barcode or a product name; if a "
            "name is given the best match is resolved and alternatives are listed."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "product": {
                    "type": "string",
                    "description": "boxId/EAN barcode (e.g. '0045496478766') or product name (e.g. 'PS5 Slim')",
                },
            },
            "required": ["product"],
        },
        handler=tool_get_prices,
    ),
    Tool(
        name="cex_health",
        description="Check connectivity and configuration of the CeX Portugal price services.",
        input_schema={"type": "object", "properties": {}},
        handler=tool_cex_health,
    ),
]


def main() -> int:
    try:
        return run_stdio_server(SERVER_NAME, SERVER_VERSION, INSTRUCTIONS, TOOLS)
    except KeyboardInterrupt:
        return 0
    except CexError as exc:  # pragma: no cover
        sys.stderr.write(f"[pt-webuy-mcp] fatal: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
