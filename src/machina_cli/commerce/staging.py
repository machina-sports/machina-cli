"""Offline draft preflight. No credential access, public registration or purchase."""

from decimal import Decimal

from .discovery import CATALOG, digest, require

FREE = "/leagues/v1/resolve"
ANALYSIS = {"/markets/v1/analyze": ("market-analysis", "market_analysis", "0.020000")}
PROPOSED = {
    **{
        "/leagues/v1/get-" + k: ("league-intelligence", "league_" + k.replace("-", "_"), "0.010000")
        for k in ("schedule", "standings", "injuries", "event-context")
    },
    **{
        "/trends/v1/" + k: ("sports-trends", k.replace("-", "_"), "0.020000")
        for k in ("market-history", "market-movers", "player-trend")
    },
}
LIVE = {m["path"]: (m["serviceSlug"], m["meterSlug"], m["priceUsd"]) for m in CATALOG}
PRICES = {
    meter: int(Decimal(price) * 1_000_000)
    for _, meter, price in (LIVE | PROPOSED | ANALYSIS).values()
}


def preflight(doc, evidence=None):
    paths = doc["paths"]
    require(doc["x-publication"] == {"status": "draft", "approved": False}, "unmarked draft")
    standalone = set(paths) == set(LIVE) | set(ANALYSIS)
    proposed = ANALYSIS if standalone else PROPOSED
    pending_paths = set(proposed)
    if standalone:
        operation = paths["/markets/v1/analyze"]["post"]
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        props = schema["properties"]
        require(
            schema["additionalProperties"] is False
            and set(schema["required"]) == {"markets", "threshold_bps", "authorized_for_processing"}
            and props["authorized_for_processing"]["const"] is True
            and props["markets"]["minItems"] == props["markets"]["maxItems"] == 2
            and "terms" in props["markets"]["items"]["required"]
            and operation["x-payment-info"]["access"] == "payg",
            "analysis contract drift",
        )
    else:
        pending_paths.add(FREE)
        require(set(paths) == set(LIVE) | set(PROPOSED) | {FREE}, "path drift")
        free = paths[FREE]["post"]
        require(
            free["security"] == []
            and free["x-payment-info"] == {"access": "free"}
            and not free.get("x-zeroclick-services"),
            "resolver must stay free",
        )
    for path, (service, meter, price) in (LIVE | proposed).items():
        op = paths[path]["post"]
        require(
            "200" in op["responses"] and op["requestBody"]["content"]["application/json"]["schema"],
            "missing contract",
        )
        if meter == "market_link_snapshot":
            s = op["x-machina-storefront"]
            require(
                (
                    s["service_slug"],
                    s["meter_slug"],
                    s["price"]["currency"],
                    Decimal(s["price"]["amount"]),
                )
                == (service, meter, "USD", Decimal(price)),
                "snapshot drift",
            )
            continue
        payment = op["x-payment-info"]
        (rate,) = payment["rates"]
        require(
            op["x-zeroclick-services"] == [service]
            and payment.get("access", "payg") == "payg"
            and payment["price"] == {"amount": price, "currency": "USD", "mode": "fixed"}
            and rate
            == {
                "service": service,
                "meter": meter,
                "priceUsd": price,
                "unit": "call",
                "unitSize": 1,
                "includedUnits": 0,
            }
            and payment["offers"][0]["amount"] == str(PRICES[meter]),
            "meter drift",
        )
    fingerprint = digest(doc)
    evidence = evidence or {}
    if evidence:
        require(evidence["catalog_sha256"] == fingerprint, "evidence for another catalog")
    pending = {}
    for path in sorted(pending_paths):
        proof = evidence.get("paths", {}).get(path, {})
        checks = ["source_approval", "ingress_check", "identity_check", "owner_approval"]
        if standalone:
            checks += ["input_authorization_check", "settlement_mismatch_check", "retention_review"]
        if path != FREE:
            checks += ["signed_replay_check", "unbilled_error_check", "price_approval"]
        missing = [
            key for key in checks if not isinstance(proof.get(key), str) or not proof[key].strip()
        ]
        if missing:
            pending[path] = missing
    return {
        "status": "blocked" if pending else "ready_for_review",
        "catalog_sha256": fingerprint,
        "live_meters": len(LIVE),
        "draft_meters": len(proposed),
        "free_resolver": None if standalone else FREE,
        "missing_evidence": pending,
        "published": False,
        "source": "operator-supplied",
    }
