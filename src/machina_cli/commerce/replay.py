"""Offline buyer-side reservation and receipt matching. No payment transport."""

import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .discovery import digest
from .staging import PRICES

METER = "market_link_snapshot"
PRICE = 50_000  # USD millionths


@dataclass(frozen=True)
class Grant:
    tenant: str
    buyer: str
    approval: str
    digest: str
    cap: int
    expires: int
    meter: str = METER
    currency: str = "USD"
    quantity: int = 1
    accepts_partial: bool = False


class Journal:
    """A durable claim survives a timeout or process restart. No automatic retry."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=10)
        self.db.execute("""CREATE TABLE IF NOT EXISTS claims (
            approval TEXT PRIMARY KEY, binding TEXT UNIQUE NOT NULL,
            artifact TEXT, delivered TEXT, usage TEXT UNIQUE, settlement TEXT UNIQUE,
            cost INTEGER, disputed INTEGER DEFAULT 0)""")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def reserve(self, grant, request, now):
        if (
            digest(asdict(grant)) != digest(asdict(request))
            or not all(
                isinstance(v, str) and v
                for v in (grant.tenant, grant.buyer, grant.approval, grant.digest)
            )
            or grant.currency != "USD"
            or not isinstance(grant.meter, str)
            or grant.meter not in PRICES
            or type(grant.quantity) != int
            or grant.quantity != 1
            or type(grant.cap) != int
            or grant.cap < PRICES[grant.meter]
            or type(grant.expires) != int
            or grant.expires <= now
        ):
            return False
        with self.db:
            return (
                self.db.execute(
                    "INSERT INTO claims(approval,binding) VALUES (?,?) ON CONFLICT DO NOTHING",
                    (digest(grant.approval), digest(asdict(grant))),
                ).rowcount
                == 1
            )

    def record(
        self, grant, *, artifact=None, delivered=None, usage=None, settlement=None, cost=None
    ):
        key = digest(asdict(grant))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.db.execute(
                "SELECT artifact,delivered,usage,settlement,cost FROM claims WHERE binding=?",
                (key,),
            ).fetchone()
            if not previous:
                raise ValueError("unknown order")
            values = (artifact, delivered, usage, settlement, cost)
            if any(
                old is not None and new is not None and old != new
                for old, new in zip(previous, values)
            ):
                self.db.execute("UPDATE claims SET disputed=1 WHERE binding=?", (key,))
                return
            try:
                self.db.execute(
                    """UPDATE claims SET artifact=coalesce(artifact,?),delivered=coalesce(delivered,?),
                usage=coalesce(usage,?),settlement=coalesce(settlement,?),cost=coalesce(cost,?) WHERE binding=?""",
                    (*values, key),
                )
            except sqlite3.IntegrityError:
                self.db.execute(
                    "UPDATE claims SET disputed=1 WHERE binding=? or usage=? or settlement=?",
                    (key, usage, settlement),
                )

    def result(self, grant):
        row = self.db.execute(
            "SELECT artifact,delivered,usage,settlement,cost,disputed FROM claims WHERE binding=?",
            (digest(asdict(grant)),),
        ).fetchone()
        if not row:
            raise ValueError("unknown order")
        artifact, received, usage, settlement, cost, conflict = row
        status = "pending"
        if conflict or (received and artifact and received != artifact):
            status = "disputed"
        elif settlement and not received:
            status = "charged_without_delivery"
        elif settlement and usage and artifact and received == artifact:
            status = "matched"
        return {
            "status": status,
            "margin_micros": PRICES[grant.meter] - cost
            if status == "matched" and cost is not None
            else None,
        }


def reconcile(db, grant, receipt):
    if receipt["binding"] != digest(asdict(grant)):
        raise ValueError("order mismatch")
    if receipt["kind"] in ("usage", "settlement"):
        if (
            receipt["meter"] != grant.meter
            or receipt["currency"] != "USD"
            or type(receipt["amount"]) != int
            or receipt["amount"] != PRICES[grant.meter]
            or type(receipt["quantity"]) != int
            or receipt["quantity"] != 1
            or not isinstance(receipt["id"], str)
            or not receipt["id"]
        ):
            raise ValueError("charge mismatch")
        db.record(grant, **{receipt["kind"]: digest(receipt["id"])})
    elif receipt["kind"] in ("artifact", "delivered"):
        if not re.fullmatch("[a-f0-9]{64}", receipt["sha256"]):
            raise ValueError("missing artifact")
        db.record(grant, **{receipt["kind"]: receipt["sha256"]})
    else:
        raise ValueError("unexpected evidence")


def snapshot(doc, grant):
    coverage = doc["coverage"]
    missing = [r["venue"] for r in coverage["missing"]]
    if (
        grant.meter != METER
        or doc["service"] != "market-link-snapshot"
        or doc["contract"] != "sports-market-link-snapshot/1"
        or doc["billable"] is not True
        or doc["execution_guaranteed"] is not False
        or digest(doc["request"]) != grant.digest
        or doc["status"] != ("partial" if missing else "ok")
        or coverage["complete"] is not (not missing)
        or (missing and grant.accepts_partial is not True)
    ):
        raise ValueError("snapshot scope")
    venues = set(coverage["usable_sources"])
    if (
        not venues
        or venues.intersection(missing)
        or venues.union(missing) != set(coverage["attempted_sources"])
    ):
        raise ValueError("coverage mismatch")
    quotes = [q for side in ("home", "away") for q in doc["reference_prices"][side]["quotes"]]
    if {q["venue"] for q in quotes} != venues or any(
        q["price_basis"] != "reference"
        or not q["observed_at"]
        or q["execution_guaranteed"] is not False
        or not 0 <= q["implied_probability"] <= 1
        for q in quotes
    ):
        raise ValueError("invalid quotes")
    return digest(doc)


def replay():
    doc = json.loads(Path(__file__).with_name("snapshot.json").read_text())["document"]
    grant = Grant(
        "synthetic", "buyer", "one", digest(doc["request"]), PRICE, 30, accepts_partial=True
    )
    artifact = snapshot(doc, grant)
    with TemporaryDirectory() as root:
        path = Path(root) / "simulated.sqlite"
        with Journal(path) as db:
            if not db.reserve(grant, grant, 10):
                raise ValueError("claim failed")
        with Journal(path) as db:
            duplicate = db.reserve(grant, grant, 20)
            amount = {"meter": METER, "currency": "USD", "amount": PRICE, "quantity": 1}
            evidence = [
                dict(kind="usage", id="u1", **amount),
                {"kind": "artifact", "sha256": artifact},
                dict(kind="settlement", id="s1", **amount),
                dict(kind="settlement", id="s1", **amount),
            ]
            for e in evidence:
                reconcile(db, grant, dict(e, binding=digest(asdict(grant))))
            interim = db.result(grant)["status"]
            reconcile(
                db,
                grant,
                {"kind": "delivered", "sha256": artifact, "binding": digest(asdict(grant))},
            )
            final = db.result(grant)
            if duplicate or interim != "charged_without_delivery" or final["status"] != "matched":
                raise ValueError("reconciliation failed")
            return dict(
                simulated=True,
                artifact_sha256=artifact,
                coverage=doc["status"],
                duplicate_dispatches=int(duplicate),
                settled_external=0,
                interim=interim,
                **final,
            )


def audit(bundle):
    """Check operator-supplied redacted evidence, never authenticate it as a payment."""
    grant = Grant(**bundle["grant"])
    request = Grant(**bundle["request"])
    with Journal(":memory:") as db:
        if type(bundle["submitted_at"]) is not int or not db.reserve(
            grant, request, bundle["submitted_at"]
        ):
            raise ValueError("grant mismatch")
        for receipt in bundle["receipts"]:
            reconcile(db, grant, receipt)
        cost = bundle.get("direct_cost_micros")
        if cost is not None:
            if type(cost) is not int or cost < 0:
                raise ValueError("invalid cost")
            db.record(grant, cost=cost)
        return {
            "reconciliation": db.result(grant),
            "evidence_sha256": digest(bundle),
            "source": "operator-supplied",
        }
