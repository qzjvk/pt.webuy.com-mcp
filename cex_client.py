"""Client for the CeX Portugal (pt.webuy.com) price services.

Data sources (reverse-engineered from the site's Nuxt bundle):

* Retail + trade-in search:  Algolia index ``prod_cex_pt`` reached through
  the public search proxy ``https://search.webuy.io``.  Credentials are
  published by the site itself via the prelogin settings endpoint and are
  fetched/cached at runtime (hard-coded values act as a fallback).

* Per-product detail:        ``https://wss2.cex.pt.webuy.io/v3/boxes/{boxId}/detail``
  (the same RPC API the product-detail pages use).

Price semantics (retailer's perspective, verified against the storefront):

* ``sellPrice``       -> retail price: what CeX *sells* the item for on
                         https://pt.webuy.com
* ``cashPrice``       -> trade-in payout (cash) shown on
                         https://pt.webuy.com/sell
* ``exchangePrice``   -> trade-in payout as a voucher/exchange credit
                         (usually >= cash, commonly cash * 1.25)
* ``firstPrice`` / ``previousPrice`` -> price history of the retail price.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

SITE = "https://pt.webuy.com"
SELL_SITE = "https://pt.webuy.com/sell"
WSS_BASE = "https://wss2.cex.pt.webuy.io"
WSS_VERSION = "v3"
PLATFORM_ID = 18
ALGOLIA_PROXY = "https://search.webuy.io"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 pt-webuy-mcp/1.0"
)

# Fallbacks published by the site bundle; only used if the prelogin
# settings endpoint cannot be reached.
_FALLBACK_ALGOLIA = {
    "appId": "LNNFEEWZVA",
    "searchKey": "bf79f2b6699e60a18ae330a1248b452c",
    "index": "prod_cex_pt",
}

_SEARCH_ATTRIBUTES = [
    "boxId",
    "boxName",
    "categoryName",
    "categoryFriendlyName",
    "superCatName",
    "sellPrice",
    "firstPrice",
    "previousPrice",
    "cashPriceCalculated",
    "exchangePriceCalculated",
    "buyPerc",
    "exchangePerc",
    "inStockOnline",
    "webBuyAllowed",
    "webSaleAllowed",
    "priceReduced",
    "imageUrls",
]

_BOX_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,23}$")


class CexError(RuntimeError):
    """Raised for API/transport problems and 'not found' conditions."""


class CeXClient:
    def __init__(
        self,
        timeout: float = 15.0,
        retries: int = 2,
        wss_base: str = WSS_BASE,
        algolia_proxy: str = ALGOLIA_PROXY,
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self.wss_base = wss_base.rstrip("/")
        self.algolia_proxy = algolia_proxy.rstrip("/")
        self._settings: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------------ HTTP
    def _request(
        self,
        url: str,
        method: str = "GET",
        headers: Optional[Dict[str, str]] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if data is not None:
            req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)

        last_exc: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(url, data=data, method=method)
            for key, value in req_headers.items():
                request.add_header(key, value)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                    return json.loads(body)
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:
                    pass
                # Retry on rate limits / server errors only.
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    last_exc = exc
                    time.sleep(0.5 * (2**attempt))
                    continue
                raise CexError(f"HTTP {exc.code} from {url}: {detail or exc.reason}")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt < self.retries:
                    last_exc = exc
                    time.sleep(0.5 * (2**attempt))
                    continue
                raise CexError(f"Network error calling {url}: {exc}")
        raise CexError(f"Request failed: {last_exc}")

    # ------------------------------------------------------------- settings
    def settings(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Public app settings (Algolia credentials, currency, ...)."""
        if self._settings is not None and not force_refresh:
            return self._settings
        merged = dict(_FALLBACK_ALGOLIA)
        merged.update({"currency": "EUR", "currencySymbol": "\u20ac"})
        try:
            raw = self._request(
                f"{self.wss_base}/{WSS_VERSION}/appsettings/prelogin"
                f"?platformId={PLATFORM_ID}"
            )
            pre = (
                raw.get("response", {}).get("data", {}).get("preLoginSettings", {})
            )
            if pre.get("algoliaAppId"):
                merged["appId"] = pre["algoliaAppId"]
            if pre.get("algoliaSearchAppKey"):
                merged["searchKey"] = pre["algoliaSearchAppKey"]
            if pre.get("algoliaIndexName"):
                merged["index"] = pre["algoliaIndexName"]
            if pre.get("currencyCode"):
                merged["currency"] = pre["currencyCode"]
            if pre.get("currencySymbol"):
                merged["currencySymbol"] = pre["currencySymbol"]
            merged["settingsSource"] = "prelogin"
        except CexError as exc:
            merged["settingsSource"] = f"fallback ({exc})"
        self._settings = merged
        return merged

    # --------------------------------------------------------------- search
    def search(self, query: str, limit: int = 8) -> List[Dict[str, Any]]:
        """Search products via Algolia. Returns compact product dicts."""
        cfg = self.settings()
        body = {
            "query": query,
            "hitsPerPage": max(1, min(int(limit), 20)),
            "attributesToRetrieve": _SEARCH_ATTRIBUTES,
            "attributesToHighlight": [],
        }
        headers = {
            "X-Algolia-API-Key": cfg["searchKey"],
            "X-Algolia-Application-Id": cfg["appId"],
        }
        hosts = [
            f"{self.algolia_proxy}/1/indexes/{cfg['index']}/query",
            f"https://{cfg['appId']}-dsn.algolia.net/1/indexes/{cfg['index']}/query",
        ]
        last_exc: Optional[Exception] = None
        for url in hosts:
            try:
                raw = self._request(url, method="POST", headers=headers, payload=body)
                return [map_hit(h, cfg) for h in raw.get("hits", [])]
            except CexError as exc:
                last_exc = exc
        raise CexError(f"Search failed for {query!r}: {last_exc}")

    # ----------------------------------------------------------- box detail
    def box_detail(self, box_id: str) -> Dict[str, Any]:
        """Authoritative per-product data (prices, stock, images)."""
        raw = self._request(f"{self.wss_base}/{WSS_VERSION}/boxes/{box_id}/detail")
        resp = raw.get("response", {})
        if resp.get("ack") != "Success":
            err = resp.get("error", {})
            raise CexError(
                f"box {box_id!r}: {err.get('internal_message') or resp.get('ack') or 'unknown error'}"
            )
        details = resp.get("data", {}).get("boxDetails") or []
        if not details:
            raise CexError(f"box {box_id!r} not found")
        return map_box(details[0])

    # -------------------------------------------------------------- resolve
    def resolve_and_price(self, product: str) -> Dict[str, Any]:
        """Resolve a boxId/EAN/name to a product and return both price sets.

        Buy price  = retail price on https://pt.webuy.com
        Sell price = trade-in payout on https://pt.webuy.com/sell
        """
        product = (product or "").strip()
        if not product:
            raise CexError("Empty product query")

        cfg = self.settings()
        currency = cfg.get("currency", "EUR")
        box: Optional[Dict[str, Any]] = None
        alternatives: List[Dict[str, Any]] = []
        resolved_via = None

        # 1) Looks like a barcode / box id -> try the detail API directly.
        if _BOX_ID_RE.match(product) and " " not in product:
            try:
                box = self.box_detail(product)
                resolved_via = "direct-id"
            except CexError:
                box = None

        # 2) Otherwise search by name and take the best match.
        if box is None:
            hits = self.search(product, limit=6)
            if not hits:
                raise CexError(f"No products found for {product!r}")
            top = hits[0]
            alternatives = hits[1:5]
            resolved_via = "search"
            try:
                box = self.box_detail(top["boxId"])
            except CexError:
                box = top  # fall back to index data

        buy = box.get("buyPrice")
        sell_cash = box.get("sellCashPrice")
        sell_voucher = box.get("sellExchangePrice")
        result: Dict[str, Any] = {
            "resolvedVia": resolved_via,
            "product": {
                "boxId": box.get("boxId"),
                "name": box.get("name"),
                "category": box.get("category"),
                "superCategory": box.get("superCategory"),
                "imageUrl": (box.get("imageUrls") or {}).get("medium")
                or (box.get("imageUrls") or {}).get("large"),
                "url": f"{SITE}/product-detail/?id={box.get('boxId')}",
                "sellPageUrl": f"{SELL_SITE}",
            },
            "prices": {
                "buy": {
                    "value": buy,
                    "currency": currency,
                    "source": SITE,
                    "description": "Retail price - what it costs to buy this item "
                    "new/used from CeX on pt.webuy.com",
                },
                "sell": {
                    "cash": sell_cash,
                    "exchangeVoucher": sell_voucher,
                    "currency": currency,
                    "source": SELL_SITE,
                    "description": "Trade-in values - what CeX pays you when you "
                    "sell this item (cash vs voucher/exchange credit)",
                },
            },
            "availability": {
                "inStockOnline": box.get("inStockOnline"),
                "buyAllowed": box.get("webBuyAllowed"),
                "sellAllowed": box.get("webSaleAllowed"),
            },
        }

        if buy and sell_cash is not None:
            try:
                result["prices"]["sell"]["cashAsPercentOfBuy"] = round(
                    100.0 * float(sell_cash) / float(buy), 1
                )
            except (TypeError, ZeroDivisionError, ValueError):
                pass

        history = {
            k: box.get(k)
            for k in ("firstPrice", "previousPrice", "priceReduced", "lastPriceUpdated")
            if box.get(k) not in (None, "", 0)
        }
        if history:
            result["priceHistory"] = history

        if alternatives:
            result["alternatives"] = [
                {
                    "boxId": a.get("boxId"),
                    "name": a.get("name"),
                    "buyPrice": a.get("buyPrice"),
                    "sellCashPrice": a.get("sellCashPrice"),
                    "sellExchangePrice": a.get("sellExchangePrice"),
                }
                for a in alternatives
            ]
        return result

    # ---------------------------------------------------------------- health
    def health(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"checkedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        cfg = self.settings(force_refresh=True)
        out["currency"] = cfg.get("currency")
        out["algoliaIndex"] = cfg.get("index")
        out["settingsSource"] = cfg.get("settingsSource")

        t0 = time.monotonic()
        try:
            hits = self.search("zelda", limit=1)
            out["algoliaSearch"] = {
                "status": "ok" if hits else "empty",
                "latencyMs": int((time.monotonic() - t0) * 1000),
            }
        except CexError as exc:
            out["algoliaSearch"] = {"status": "error", "error": str(exc)}

        t0 = time.monotonic()
        try:
            box = self.box_detail("0045496478766")
            out["boxDetail"] = {
                "status": "ok",
                "latencyMs": int((time.monotonic() - t0) * 1000),
                "sampleBoxId": box.get("boxId"),
            }
        except CexError as exc:
            out["boxDetail"] = {"status": "error", "error": str(exc)}

        ok = out["algoliaSearch"]["status"] in ("ok", "empty") and out["boxDetail"]["status"] == "ok"
        out["status"] = "healthy" if ok else "degraded"
        return out


# ------------------------------------------------------------------ mapping
def _num(value: Any) -> Optional[float]:
    if value in (None, "", "null"):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return int(f) if f == int(f) else f


def map_hit(hit: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Map an Algolia hit to a compact product dict."""
    box_id = hit.get("boxId")
    return {
        "boxId": box_id,
        "name": hit.get("boxName"),
        "category": hit.get("categoryName") or hit.get("categoryFriendlyName"),
        "superCategory": hit.get("superCatName"),
        "buyPrice": _num(hit.get("sellPrice")),
        "sellCashPrice": _num(hit.get("cashPriceCalculated")),
        "sellExchangePrice": _num(hit.get("exchangePriceCalculated")),
        "currency": (cfg or {}).get("currency", "EUR"),
        "inStockOnline": bool(hit.get("inStockOnline")),
        "webBuyAllowed": bool(hit.get("webBuyAllowed")),
        "webSaleAllowed": bool(hit.get("webSaleAllowed")),
        "priceReduced": bool(hit.get("priceReduced")),
        "imageUrls": hit.get("imageUrls"),
        "url": f"{SITE}/product-detail/?id={box_id}" if box_id else None,
    }


def map_box(box: Dict[str, Any]) -> Dict[str, Any]:
    """Map a boxes/{id}/detail record to the compact product shape."""
    return {
        "boxId": box.get("boxId"),
        "name": box.get("boxName"),
        "category": box.get("categoryName") or box.get("categoryFriendlyName"),
        "superCategory": box.get("superCatName"),
        "buyPrice": _num(box.get("sellPrice")),
        "sellCashPrice": _num(box.get("cashPrice")),
        "sellExchangePrice": _num(box.get("exchangePrice")),
        "firstPrice": _num(box.get("firstPrice")),
        "previousPrice": _num(box.get("previousPrice")),
        "lastPriceUpdated": box.get("lastPriceUpdatedDate"),
        "inStockOnline": bool(box.get("inStockOnline")),
        "webBuyAllowed": bool(box.get("webBuyAllowed")),
        "webSaleAllowed": bool(box.get("webSaleAllowed")),
        "imageUrls": box.get("imageUrls"),
        "rating": box.get("boxRating"),
    }
