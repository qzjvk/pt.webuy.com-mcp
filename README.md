# pt.webuy.com-mcp

A zero-dependency [Model Context Protocol](https://modelcontextprotocol.io) (MCP)
server that exposes **CeX Portugal prices** from two sources:

| Value | Source | Meaning |
|---|---|---|
| **buy price** | https://pt.webuy.com | Retail price — what it costs to buy the item from CeX |
| **sell price** | https://pt.webuy.com/sell | Trade-in values — what CeX pays you (cash & voucher/exchange) |

Prices are in **EUR** and come straight from the live CeX PT services
(Algolia product index + the `wss2` RPC API used by the storefront), so no
API keys or scraping of rendered HTML are required.

## Tools

### `search_products`
Search the CeX PT catalogue by name.

| Param | Type | Description |
|---|---|---|
| `query` | string | Product name / keywords (required) |
| `limit` | integer | Max results, 1–20 (default 8) |

Returns `boxId` (EAN), name, category, `buyPrice`, `sellCashPrice`,
`sellExchangePrice`, stock flags and product URL for each match.

### `get_prices`
Get **both price values** for one product.

| Param | Type | Description |
|---|---|---|
| `product` | string | boxId/EAN barcode (e.g. `0045496478766`) **or** product name (required) |

Returns the retail buy price (`prices.buy`, source `pt.webuy.com`), the
trade-in sell prices (`prices.sell.cash` / `prices.sell.exchangeVoucher`,
source `pt.webuy.com/sell`), stock availability, price history and — when
resolved by name — alternative matches.

### `cex_health`
Connectivity + configuration check for the upstream services.

## Run

Requires only Python **3.8+** (standard library only — no pip installs):

```bash
python3 server.py        # speaks MCP on stdio
```

## Register with OpenCode

Add to `~/.config/opencode/opencode.json`:

```json
{
  "mcp": {
    "servers": {
      "pt-webuy": {
        "type": "local",
        "command": ["python3", "/absolute/path/to/pt.webuy.com-mcp/server.py"]
      }
    }
  }
}
```

Then restart OpenCode and check with `/mcp`.

## Register with Claude Desktop / other MCP clients

```json
{
  "mcpServers": {
    "pt-webuy": {
      "command": "python3",
      "args": ["/absolute/path/to/pt.webuy.com-mcp/server.py"]
    }
  }
}
```

## Tests

```bash
python3 tests/test_smoke.py           # offline protocol + mapping tests
CEX_LIVE=1 python3 tests/test_smoke.py  # also hits the live CeX PT APIs
```

## How it works (data sources)

The storefront is a Nuxt SPA; all data is fetched client-side from:

1. **Algolia search** — index `prod_cex_pt` via the public proxy
   `https://search.webuy.io` (app id / search key are published by the site
   through its prelogin settings endpoint and re-fetched at runtime, with
   hard-coded fallbacks). Hits carry `sellPrice` (retail) plus
   `cashPriceCalculated` / `exchangePriceCalculated` (trade-in).
2. **wss RPC API** — `https://wss2.cex.pt.webuy.io/v3/boxes/{boxId}/detail`
   returns authoritative per-product data: `sellPrice` (retail),
   `cashPrice` / `exchangePrice` (trade-in payout), price history and stock.
3. **Settings** — `https://wss2.cex.pt.webuy.io/v3/appsettings/prelogin`
   provides current Algolia credentials and currency.

Note on field naming (retailer's perspective): `sellPrice` is the price CeX
*sellS to you*; `cashPrice`/`exchangePrice` are the prices CeX *buyS from you*.

## Configuration (environment variables)

| Var | Default | Description |
|---|---|---|
| `CEX_MCP_TIMEOUT` | `15` | HTTP timeout (seconds) |
| `CEX_MCP_RETRIES` | `2` | Retries on 429/5xx/network errors |

## License

MIT
