"""Anonymous GETs for the manifest, service descriptions and seller discovery."""

import hashlib
import json
import re
from pathlib import Path

import httpx

URL = "https://agents.machina.gg/manifest.json"
SELLER = "https://api.machina.gg/markets/v1/link-snapshot"
BASE = json.loads(Path(__file__).with_name("catalog.json").read_text())
CATALOG = BASE["meters"]
ANALYSIS = {
    "meterSlug": "market_analysis",
    "serviceSlug": "market-analysis",
    "priceUsd": "0.020000",
    "unit": "call",
    "unitSize": 1,
    "path": "/markets/v1/analyze",
    "defaultMaxQuantity": 1,
}


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def fetch(url):
    if url not in (URL, SELLER) and not re.fullmatch(
        r"https://agents\.machina\.gg/zcj/[a-zA-Z0-9_-]+/services/[a-z-]+/openapi\.json", url
    ):
        raise ValueError("unapproved discovery URL")
    with httpx.stream("GET", url, timeout=10, follow_redirects=False, trust_env=False) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes():
            if len(data) + len(chunk) > 2_000_000:
                raise ValueError("document exceeds limit")
            data.extend(chunk)
        return json.loads(data)


def index(rows, key):
    result = {row[key]: row for row in rows}
    if len(rows) != len(result):
        raise ValueError("duplicate catalog key")
    return result


class Drift(ValueError):
    """A static, safe-to-report contract check failed."""


def require(ok, stage):
    if not ok:
        raise Drift(stage)


def price(m):
    return {"mode": "fixed", "currency": "USD", "amount": m["priceUsd"]}


def inspect(read):
    manifest = read(URL)
    services = index(manifest["services"], "slug")
    catalog = [*CATALOG, ANALYSIS] if ANALYSIS["serviceSlug"] in services else CATALOG
    require(
        manifest["acceptingOrders"] is True
        and set(services) == {m["serviceSlug"] for m in catalog},
        "services",
    )
    plan = index(manifest["plans"], "slug")["payg"]
    prices = index(plan["prices"], "meterSlug")
    require(plan["billingMode"] == "payg" and len(prices) == len(catalog), "payg")
    ucl = False
    schemas = {}
    for slug, service in services.items():
        meters = [m for m in catalog if m["serviceSlug"] == slug]
        listing = index(service["meters"], "key")
        require(len(listing) == len(meters), "service meter count")
        link = service["openapi"]
        require(
            re.fullmatch(
                r"https://agents\.machina\.gg/zcj/[a-zA-Z0-9_-]+/services/"
                + slug
                + r"/openapi\.json",
                link,
            ),
            "schema origin",
        )
        schema = read(link)
        require(set(schema["paths"]) == {m["path"] for m in meters}, "paths")
        schemas[slug] = digest(schema)
        for m in meters:
            key = m["meterSlug"]
            require(
                listing[key]["unit"] == m["unit"] and "payg" in listing[key]["plans"], "meter unit"
            )
            require(
                all(
                    type(prices[key][k]) is type(v) and prices[key][k] == v
                    for k, v in m.items()
                    if k != "path"
                ),
                "quote",
            )
            operation = schema["paths"][m["path"]]["post"]
            require(operation["x-zeroclick-services"] == [slug], "service binding")
            if key == "market_link_snapshot":
                ucl = "/sports/ucl/" in json.dumps(operation["requestBody"])
            if key == "market_analysis":
                body = operation["requestBody"]["content"]["application/json"]["schema"]
                props = body["properties"]
                markets = props["markets"]
                require(
                    {"authorized_for_processing", "markets", "threshold_bps"}
                    <= set(body["required"])
                    and props["authorized_for_processing"]["const"] is True
                    and markets["minItems"] == markets["maxItems"] == 2
                    and {"terms", "points", "event_urn", "outcome"}
                    <= set(markets["items"]["required"]),
                    "market analysis input",
                )
            payment = operation["x-payment-info"]
            require(payment["access"] == "payg" and payment["price"] == price(m), "operation price")
            require(
                operation["requestBody"]["content"]["application/json"]["schema"]
                and "200" in operation["responses"],
                "contract",
            )
    seller = read(SELLER)
    require(
        seller["meter"] == "market_link_snapshot"
        and seller["service"] == "market-link-snapshot"
        and seller["operation"]
        == {
            "path": "/markets/v1/link-snapshot",
            "method": "POST",
            "auth": "zeroclick_signed_request",
            "body": {"url": "string"},
        }
        and seller["price"] == {"amount": "0.05", "currency": "USD", "per": "billable_snapshot"},
        "seller terms",
    )
    advertised = "sports-market-link-snapshot/2" in seller["billable_when"] and any(
        "/sports/ucl/" in path for path in seller["accepted_urls"]
    )
    return {
        "seller_contract": seller["contract"]
        if seller["contract"] == "sports-market-link-snapshot/1"
        else "unknown",
        "seller_prototype": seller["availability"] == "prototype",
        "blockers": ([] if ucl == advertised else ["ucl_scope_mismatch"])
        + ([] if seller["contract"] == "sports-market-link-snapshot/1" else ["unknown_contract"]),
        "catalog_sha256": digest(catalog),
        "schema_sha256": schemas,
        "operations": len(prices),
        "services": len(services),
    }


def example():
    services = []
    docs = {
        URL: {
            "services": services,
            "acceptingOrders": True,
            "plans": [
                {"slug": "payg", "billingMode": "payg", "prices": [m.copy() for m in CATALOG]}
            ],
        }
    }
    for slug in BASE["services"]:
        link = f"https://agents.machina.gg/zcj/session/services/{slug}/openapi.json"
        keys = []
        services.append({"slug": slug, "openapi": link, "meters": keys})
        paths = {}
        docs[link] = {"paths": paths}
        for m in CATALOG:
            if m["serviceSlug"] == slug:
                keys.append({"key": m["meterSlug"], "unit": m["unit"], "plans": ["payg"]})
                paths[m["path"]] = {
                    "post": {
                        "x-zeroclick-services": [slug],
                        "x-payment-info": {"access": "payg", "price": price(m)},
                        "requestBody": {
                            "content": {"application/json": {"schema": {"type": "object"}}}
                        },
                        "responses": {"200": {}},
                    }
                }
    docs[SELLER] = {
        "service": "market-link-snapshot",
        "meter": "market_link_snapshot",
        "contract": "sports-market-link-snapshot/1",
        "availability": "prototype",
        "operation": {
            "path": "/markets/v1/link-snapshot",
            "method": "POST",
            "auth": "zeroclick_signed_request",
            "body": {"url": "string"},
        },
        "price": {"amount": "0.05", "currency": "USD", "per": "billable_snapshot"},
        "accepted_urls": [],
        "billable_when": "two-way",
    }
    return docs
