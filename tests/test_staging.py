from dataclasses import asdict

import pytest

from machina_cli.commerce import staging as st
from machina_cli.commerce.replay import Grant, Journal, reconcile


def catalog():
    paths = {st.FREE: {"post": {"security": [], "x-payment-info": {"access": "free"}}}}
    for path, (service, meter, price) in (st.LIVE | st.PROPOSED).items():
        op = {
            "responses": {"200": {}},
            "requestBody": {"content": {"application/json": {"schema": {"type": "object"}}}},
        }
        if meter == "market_link_snapshot":
            op["x-machina-storefront"] = {
                "service_slug": service,
                "meter_slug": meter,
                "price": {"currency": "USD", "amount": "0.05"},
            }
        else:
            op["x-zeroclick-services"] = [service]
            op["x-payment-info"] = {
                "price": {"currency": "USD", "mode": "fixed", "amount": price},
                "rates": [
                    {
                        "service": service,
                        "meter": meter,
                        "priceUsd": price,
                        "unit": "call",
                        "unitSize": 1,
                        "includedUnits": 0,
                    }
                ],
                "offers": [{"amount": str(st.PRICES[meter])}],
            }
        paths[path] = {"post": op}
    return {"paths": paths, "x-publication": {"status": "draft", "approved": False}}


def test_pending_and_bound_evidence():
    doc = catalog()
    result = st.preflight(doc)
    assert result["status"] == "blocked" and len(result["missing_evidence"]) == 8
    proof = {
        "catalog_sha256": st.digest(doc),
        "paths": {
            path: dict.fromkeys(checks, "synthetic")
            for path, checks in result["missing_evidence"].items()
        },
    }
    assert st.preflight(doc, proof)["status"] == "ready_for_review"
    doc["info"] = {"version": "changed"}
    with pytest.raises(ValueError):
        st.preflight(doc, proof)


@pytest.mark.parametrize("path", list(st.PROPOSED) + list(st.LIVE) + [st.FREE])
def test_missing_operation(path):
    doc = catalog()
    del doc["paths"][path]
    with pytest.raises(ValueError):
        st.preflight(doc)


@pytest.mark.parametrize("meter,price", st.PRICES.items())
def test_meter_bound_receipts(meter, price):
    grant = Grant("tenant", "buyer", "example", "request", price, 30, meter=meter)
    with Journal(":memory:") as db:
        assert db.reserve(grant, grant, 1)
        base = {
            "binding": st.digest(asdict(grant)),
            "meter": meter,
            "amount": price,
            "quantity": 1,
            "currency": "USD",
        }
        with pytest.raises(ValueError):
            reconcile(db, grant, dict(base, kind="usage", id="u", amount=price + 1))
        for kind in ("artifact", "delivered"):
            reconcile(db, grant, dict(base, kind=kind, sha256="a" * 64))
        for kind in ("usage", "settlement"):
            reconcile(db, grant, dict(base, kind=kind, id=kind))
        db.record(grant, cost=100)
        assert db.result(grant) == {"status": "matched", "margin_micros": price - 100}


def test_standalone_analysis_requires_customer_and_review_evidence():
    doc = catalog()
    paths = doc["paths"]
    for key in [*st.PROPOSED, st.FREE]:
        del paths[key]
    from copy import deepcopy

    path = "/markets/v1/analyze"
    op = deepcopy(catalog()["paths"]["/trends/v1/market-history"]["post"])
    paths[path] = {"post": op}
    payment = op["x-payment-info"]
    payment["access"] = "payg"
    payment["rates"][0].update(service="market-analysis", meter="market_analysis")
    op["x-zeroclick-services"] = ["market-analysis"]
    props = {
        "markets": {"minItems": 2, "maxItems": 2, "items": {"required": ["terms"]}},
        "threshold_bps": {},
        "authorized_for_processing": {"const": True},
    }
    op["requestBody"]["content"]["application/json"]["schema"].update(
        required=list(props), properties=props, additionalProperties=False
    )
    result = st.preflight(doc)
    assert result["status"] == "blocked" and result["draft_meters"] == 1
    assert "settlement_mismatch_check" in result["missing_evidence"][path]
    assert st.PRICES["market_analysis"] == 20_000
    props["authorized_for_processing"]["const"] = False
    with pytest.raises(ValueError):
        st.preflight(doc)
