from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from machina_cli.commerce import discovery as d
from machina_cli.commerce.replay import Grant, Journal, replay


def test_discover_mock_and_reject_drift():
    docs = d.example()
    assert d.inspect(docs.__getitem__)["operations"] == 12
    s = docs[d.URL]["services"][0]
    docs[s["openapi"]]["paths"]["/unsafe"] = {}
    with pytest.raises(ValueError):
        d.inspect(docs.__getitem__)


@pytest.mark.parametrize(
    "field,value",
    [("priceUsd", "0.51"), ("unit", "game"), ("unitSize", 2), ("defaultMaxQuantity", 2)],
)
def test_stale_quote(field, value):
    docs = d.example()
    docs[d.URL]["plans"][0]["prices"][0][field] = value
    with pytest.raises(ValueError):
        d.inspect(docs.__getitem__)


def test_external_link_is_never_fetched():
    docs = d.example()
    docs[d.URL]["services"][0]["openapi"] = "https://evil.invalid/api"
    with pytest.raises(ValueError):
        d.inspect(docs.__getitem__)


def test_concurrent_and_restarted_reservation(tmp_path):
    path = tmp_path / "orders"
    grant = Grant("team", "agent", "approval", "input", 50000, 30)

    def claim(_):
        with Journal(path) as db:
            return db.reserve(grant, grant, 10)

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(claim, range(8))) == 1
    with Journal(path) as db:
        assert not db.reserve(grant, grant, 15)
        for key in ("tenant", "buyer", "digest", "approval"):
            assert not db.reserve(grant, replace(grant, **{key: "other"}), 10)
        assert not db.reserve(grant, grant, 30)
        assert db.result(grant)["status"] == "pending"


def test_no_payments_in_replay(monkeypatch):
    monkeypatch.setattr(d, "fetch", lambda *_: pytest.fail("network during replay"))
    result = replay()
    assert result["settled_external"] == 0
    assert result["duplicate_dispatches"] == 0


def sample():
    from dataclasses import asdict

    g = asdict(
        Grant(
            "demo",
            "external",
            "approval",
            d.digest("synthetic-input"),
            50000,
            30,
            accepts_partial=True,
        )
    )
    amount = {"meter": g["meter"], "currency": g["currency"], "quantity": 1, "amount": 50000}
    evidence = [dict(kind=k, id=k, **amount) for k in ("usage", "settlement")]
    evidence.extend({"kind": k, "sha256": d.digest("answer")} for k in ("artifact", "delivered"))
    return {
        "grant": g,
        "request": g.copy(),
        "submitted_at": 15,
        "receipts": [dict(row, binding=d.digest(g)) for row in evidence],
    }


def test_evidence_reconciliation():
    from machina_cli.commerce.replay import audit

    packet = sample()
    assert audit(packet)["reconciliation"] == {"status": "matched", "margin_micros": None}
    packet["direct_cost_micros"] = 10000
    assert audit(packet)["reconciliation"]["margin_micros"] == 40000
    packet["receipts"][-1]["sha256"] = d.digest("wrong")
    assert audit(packet)["reconciliation"]["status"] == "disputed"
    packet["receipts"].pop()
    assert audit(packet)["reconciliation"]["status"] == "charged_without_delivery"
    packet["receipts"][0]["amount"] = 60000
    with pytest.raises(ValueError):
        audit(packet)


def test_canary_never_dispatches(tmp_path, monkeypatch):
    import json
    import sys

    from machina_cli.commerce.__main__ import main

    monkeypatch.setattr(d, "fetch", lambda *_: pytest.fail("no network"))
    report = tmp_path / "receipt"
    monkeypatch.setattr(sys, "argv", ["verify-commerce", "canary", "--report", str(report)])
    assert main() == 2
    assert json.loads(report.read_text())["paid"] == "not-run"


def test_replay_is_executable(monkeypatch):
    import sys

    from machina_cli.commerce.__main__ import main

    monkeypatch.setattr(sys, "argv", ["verify-commerce", "replay"])
    assert main() == 0


def test_scope_mismatch_and_opaque_session():
    docs = d.example()
    s = next(x for x in docs[d.URL]["services"] if x["slug"] == "market-link-snapshot")
    operation = docs[s["openapi"]]["paths"]["/markets/v1/link-snapshot"]["post"]
    operation["requestBody"]["description"] = "https://polymarket.com/sports/ucl/<slug>"
    assert d.inspect(docs.__getitem__)["blockers"] == ["ucl_scope_mismatch"]
    operation["x-payment-info"]["price"]["currency"] = "EUR"
    with pytest.raises(ValueError):
        d.inspect(docs.__getitem__)


def test_duplicate_provider_receipt_disputes_both_orders():
    with Journal(":memory:") as db:
        one = Grant("demo", "external", "a", "request", 50000, 50)
        two = replace(one, approval="b")
        for grant in (one, two):
            assert db.reserve(grant, grant, 1)
            db.record(grant, settlement="same")
        assert db.result(one)["status"] == db.result(two)["status"] == "disputed"


def test_reconciliation_cli_redacts_identifiers(tmp_path, monkeypatch):
    import json
    import sys

    from machina_cli.commerce.__main__ import main

    evidence = tmp_path / "bundle"
    report = tmp_path / "report"
    monkeypatch.setattr(
        sys,
        "argv",
        ["verify-commerce", "reconcile", "--evidence", str(evidence), "--report", str(report)],
    )
    bundle = sample()
    evidence.write_text(json.dumps(bundle))
    assert main() == 0
    assert "external" not in report.read_text()
    bundle["receipts"].pop()
    evidence.write_text(json.dumps(bundle))
    assert main() == 1
    assert json.loads(report.read_text())["reconciliation"]["status"] == "charged_without_delivery"


def test_partial_needs_specific_consent_and_valid_quotes():
    import json
    from pathlib import Path

    from machina_cli.commerce.replay import snapshot

    doc = json.loads(Path(d.__file__).with_name("snapshot.json").read_text())["document"]
    grant = Grant("demo", "agent", "id", d.digest(doc["request"]), 50000, 30)
    with pytest.raises(ValueError):
        snapshot(doc, grant)
    doc["reference_prices"]["home"]["quotes"][0]["implied_probability"] = 1.1
    with pytest.raises(ValueError):
        snapshot(doc, replace(grant, accepts_partial=True))


@pytest.mark.parametrize(
    "change", [{"cap": 49999}, {"quantity": 2}, {"currency": "EUR"}, {"meter": "unknown"}]
)
def test_deny_invalid_approval(change):
    grant = replace(Grant("demo", "agent", "a", "x", 50000, 30), **change)
    with Journal(":memory:") as db:
        assert not db.reserve(grant, grant, 1)


def test_only_anonymous_public_documents(monkeypatch):
    from contextlib import contextmanager

    import httpx

    calls = []

    @contextmanager
    def read(method, url, **options):
        calls.append((method, url, options))
        yield httpx.Response(200, json={"key": "value"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "stream", read)
    assert d.fetch(d.URL) == {"key": "value"}
    for link in (
        "http://agents.machina.gg/manifest.json",
        d.SELLER + "?token=x",
        "https://agents.machina.gg/other",
    ):
        with pytest.raises(ValueError):
            d.fetch(link)
    assert calls == [("GET", d.URL, {"timeout": 10, "follow_redirects": False, "trust_env": False})]


def test_market_comparison_expansion():
    docs = d.example()
    slug = "market-analysis"
    link = f"https://agents.machina.gg/zcj/session/services/{slug}/openapi.json"
    docs[d.URL]["services"].append(
        {
            "slug": slug,
            "openapi": link,
            "meters": [{"key": "market_analysis", "unit": "call", "plans": ["payg"]}],
        }
    )
    docs[d.URL]["plans"][0]["prices"].append(d.ANALYSIS.copy())
    fields = {
        "authorized_for_processing": {"const": True},
        "markets": {
            "minItems": 2,
            "maxItems": 2,
            "items": {"required": ["terms", "points", "event_urn", "outcome"]},
        },
        "threshold_bps": {},
    }
    body = {"properties": fields, "required": list(fields)}
    docs[link] = {
        "paths": {
            d.ANALYSIS["path"]: {
                "post": {
                    "x-zeroclick-services": [slug],
                    "x-payment-info": {"access": "payg", "price": d.price(d.ANALYSIS)},
                    "requestBody": {"content": {"application/json": {"schema": body}}},
                    "responses": {"200": {}},
                }
            }
        }
    }
    assert d.inspect(docs.__getitem__)["operations"] == 13
    fields["authorized_for_processing"]["const"] = False
    with pytest.raises(d.Drift):
        d.inspect(docs.__getitem__)
