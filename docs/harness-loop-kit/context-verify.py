#!/usr/bin/env python3
"""
Context Graph — `context-verify` (multi-edge audit).

A durable verifier built on the same Studio primitives as the harness loop. It
audits **context edges** — is a piece of data attributed to / linkable to the
*right* entity? — and writes a queryable **graph-health** document per edge,
instead of a throwaway script result.

Two layers, mirroring the loop's gate + evaluator:
  - deterministic gate (connector `context-verify-tools`): cheap, irrefutable
    checks (identical analyses; a market's options referencing the wrong fixture;
    accent-normalized name linking).
  - semantic layer (prompt, edge-agnostic or edge-specific): turns findings into a
    precise assessment AND, for the linkability edge, RESOLVES the cross-language
    links a deterministic join can't (Egito→Egypt) — the value an LLM adds.

Edges in v0:
  analysis ↔ fixture            sportradar-fixture.pre_match_research  (the #705 class)
  odd ↔ market ↔ fixture        entain-markets-tier3.markets_tier3     (option/fixture consistency)
  market → fixture (linkability) markets PT names ↔ fixtures EN names   (semantic join)

Self-healing: the linkability workflow doesn't just measure the gap — its semantic step
RESOLVES the cross-language links a deterministic join misses and PERSISTS them as
`context_graph_links` documents, feeding the client's centralized semantic layer. The
`context-verify-beat` agent runs the whole sweep on a schedule (self-evolving) — the
harness loop's verify + self-repair (Cap 8/8.2) applied to the data graph.

Slack awareness (analysis<->fixture, odd<->market<->fixture only -- these are the two
edges with a broken_rate_pct verdict; linkability's link-rate isn't inherently good/bad
the same way): posts on a broken-rate TRANSITION for that edge -- clean->broken or
broken->clean -- reusing the eval prompt's own assessment text as the message body (it's
already a specific, human-written summary). Silent while an already-flagged issue stays
open, so it doesn't re-page every scan. Shares the same `slack-notify-config` document /
SLACK_WEBHOOK_URL as surface-verify.py -- one webhook per pod covers both.

Auto-heal for analysis<->fixture (opt-in via ANALYSIS_HEAL_WORKFLOW): when a scan finds
collapsed analysis groups, each affected fixture gets ONE async `context-heal-runner`
dispatch that runs this pod's per-fixture research workflow (fresh web search + LLM
extract + doc update) -- regenerating the misattributed analyses. Async on purpose: a
dozen sequential researches inside one connector execution is the silent-death failure
mode scan_link hit at enterprise scale. Bounded twice: max_fixtures_per_run (default 5)
caps cost per scan and the backlog drains across scheduled scans (verified by the next
scan's broken count), and a no-PROGRESS budget (max_heal_attempts, default 3) stops
re-dispatching when healing isn't working and escalates to Slack instead -- a draining
backlog (13->10->7) never trips it; a stuck one (13->13->13) does.

Investigator (belief state -- belief.py, embedded verbatim into the connector): the heal
step no longer decides "what next" by counting alone. Every scan of a broken edge computes
a distribution over the competing CAUSES (pipeline batch-inheritance, a draining backlog, a
not-live false positive, a failing heal mechanism) from deterministic evidence -- did the
last heal round move the count, are the flagged fixtures the same ones, did the dispatches
error, are the fixtures really upcoming, were the groups written in one pipeline batch --
and persists it as `value.belief` on the health doc. Code decides (hypotheses, priors and
likelihoods are tables in belief.py); the `context-investigate-eval` prompt only narrates
for Slack. The belief can only make healing MORE conservative (skip a heal a not-a-defect
cause explains; escalate earlier WITH a reason); the legacy no-progress budget stays as the
hard cap. `--replay` shows what the investigator would have said at each past scan of the
pod's existing trail (read-only, no provisioning). Catalogs: analysis<->fixture (validated live)
and odd<->market<->fixture (detect-only: id-remap vs merge-collision vs outright markets vs
stale refresh -- written from the scanner's semantics, not from a live incident yet).

Provisions:
  connector context-verify-tools     scan_edges + scan_odds + scan_link
  prompt    context-verify-eval      edge-agnostic assessment (analysis, odds)
  prompt    context-link-eval        semantic resolver/healer for the linkability edge
  prompt    context-investigate-eval narrates the belief state for Slack (code decides, LLM narrates)
  workflow  context-verify / -odds / -link   (-link writes context_graph_health + context_graph_links)
  agent     context-verify-runner    on-demand: every edge audit + heal
  agent     context-verify-beat      scheduled continuous sweep (inactive by default)

Usage:
    CLIENT_API_URL="https://<org>-<project>.org.machina.gg" \\
    API_TOKEN="<project X-Api-Token>" [MODEL="gemini-3.1-flash-lite"] \\
    [FIXTURE_DOC_NAME="sportradar-fixture"] [MARKETS_DOC_NAME="entain-markets-tier3"] \\
    [ANALYSIS_HEAL_WORKFLOW="<per-fixture research workflow, e.g. sportingbot-coverage-fut-enrich-fixtures>"] \\
    python3 context-verify.py            # provision
    python3 context-verify.py --run      # provision, run all audits, print graph health
    python3 context-verify.py --teardown # remove
    python3 context-verify.py --replay   # read-only: the investigator's belief at each past scan
    python3 context-verify.py --scan     # one more audit round, no re-provisioning (watch the belief update)

If this pod stores the same fixture/markets schema under a brand-prefixed doc name
(check with a document/search sample first — same field names, different `name`),
override FIXTURE_DOC_NAME / MARKETS_DOC_NAME instead of assuming the entain default.
Before setting ANALYSIS_HEAL_WORKFLOW, confirm the named workflow accepts a
`fixture_id` input (= metadata.sport_event_id) and re-researches just that fixture.

Runs entirely server-side in the pod — unaffected by the MCP agent-by-name
limitation (machina-client-api#287).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("CLIENT_API_URL", "").rstrip("/")
TOKEN = os.environ.get("API_TOKEN", "")
MODEL = os.environ.get("MODEL", "gemini-3.1-flash-lite")
# Document names are per-tenant: some pods write the same schema (bwin_fixture_id,
# markets_tier3, pre_match_research, ...) under a brand-prefixed doc name instead of
# the entain/sportradar default (e.g. SBOT's own pods use sportingbot-fixture /
# sportingbot-markets-tier3). Verified field-identical before relying on this -- override
# per pod at provision time; the default is unchanged so existing deployments are unaffected.
FIXTURE_DOC_NAME = os.environ.get("FIXTURE_DOC_NAME", "sportradar-fixture")
MARKETS_DOC_NAME = os.environ.get("MARKETS_DOC_NAME", "entain-markets-tier3")
# Auto-heal for the analysis<->fixture edge: name of THIS POD's per-fixture research
# workflow (e.g. sportingbot-coverage-fut-enrich-fixtures on SBOT Prd -- it accepts a
# `fixture_id` = metadata.sport_event_id input and re-researches just that fixture).
# Default EMPTY = heal disabled, detect-only: each tenant's enrich pipeline differs, so
# healing is strictly opt-in at provision time. When set, a `context-heal-runner` agent
# is provisioned and the analysis audit gains a heal step (async dispatch, budgeted).
ANALYSIS_HEAL_WORKFLOW = os.environ.get("ANALYSIS_HEAL_WORKFLOW", "").strip()
HEAL_AGENT_NAME = "context-heal-runner"
KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def _belief_src():
    """belief.py, embedded verbatim into the connector so the pod runs the SAME investigator the
    tests and `--replay` run locally (stdlib-only, no __main__ block -- by contract)."""
    with open(os.path.join(KIT_DIR, "belief.py"), encoding="utf-8") as f:
        return f.read()


GENAI = {
    "command": "invoke_prompt",
    "location": "global",
    "model": MODEL,
    "name": "google-genai",
    "provider": "vertex_ai",
}
CTX_VARS = {
    "debugger": {"enabled": True},
    "google-genai": {
        "credential": "$TEMP_CONTEXT_VARIABLE_VERTEX_AI_CREDENTIAL",
        "project_id": "$TEMP_CONTEXT_VARIABLE_VERTEX_AI_PROJECT_ID",
    },
}


def _req(method, path, body=None):
    url = f"{BASE}/{path.lstrip('/')}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"X-Api-Token": TOKEN, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or "{}")
    except urllib.error.HTTPError as e:
        return {"status": False, "error": {"message": f"HTTP {e.code}: {e.read()[:200]}"}}
    except Exception as e:
        return {"status": False, "error": {"message": str(e)}}


def _delete_by_name(kind, name):
    d = _req("GET", f"{kind}/{name}").get("data", {})
    if isinstance(d, dict) and d.get("_id"):
        _req("DELETE", f"{kind}/{d['_id']}")


def _agent_activation(name):
    """(status, scheduled, config-frequency) of an existing agent, or None. Re-provisioning
    recreates agents from their INACTIVE defaults; on a pod where a beat was promoted to
    active (a direct PUT /agent/<id>), that would silently switch the loop off -- the
    production trap the README warns about. So remember the live activation and restore it."""
    d = _req("GET", f"agent/{name}").get("data", {})
    if not (isinstance(d, dict) and d.get("_id")):
        return None
    return {
        "status": d.get("status"),
        "scheduled": d.get("scheduled"),
        "frequency": (d.get("context") or {}).get("config-frequency"),
    }


def _restore_activation(name, prev):
    """Put an agent's live activation back after it was recreated (only when it was active)."""
    if not prev or prev.get("status") != "active":
        return
    d = _req("GET", f"agent/{name}").get("data", {})
    if not (isinstance(d, dict) and d.get("_id")):
        return
    body = {"status": "active", "scheduled": bool(prev.get("scheduled"))}
    if prev.get("frequency") is not None:
        body["context"] = dict(d.get("context") or {}, **{"config-frequency": prev["frequency"]})
    res = _req("PUT", f"agent/{d['_id']}", body)
    ok = res.get("status") in (True, "success")
    print(
        f"  {'OK ' if ok else 'ERR'} agent/{name}: activation restored (active, scheduled={body['scheduled']})"
        + ("" if ok else f"  -> {json.dumps(res.get('error'))[:120]}")
    )


def _create(kind, body):
    prev = _agent_activation(body["name"]) if kind == "agent" else None
    _delete_by_name(kind, body["name"])
    res = _req("POST", kind, body)
    ok = res.get("status") in (True, "success")
    print(
        f"  {'OK ' if ok else 'ERR'} {kind}/{body['name']}"
        + ("" if ok else f"  -> {json.dumps(res.get('error'))[:120]}")
    )
    if ok and kind == "agent":
        _restore_activation(body["name"], prev)
    return ok


# --- connector source: deterministic edge gates (pyscript, exec'd from the DB) ---
SCAN_SRC = r'''"""Context Graph edge scanners (analysis, odds, linkability)."""
import json, os, re, unicodedata, urllib.request, urllib.error
from collections import defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

def _docs(name, extra, limit):
    from core.document.controller import document_search
    out, page = [], 1
    flt = {"name": name}; flt.update(extra or {})
    # page cap follows the requested limit (was a hard `page <= 8` = max 400 docs, which
    # silently capped the fixture pull at 300 while 2k+ fixtures existed -> false orphans).
    # page_size=500 (was 50): an enterprise-scale pod's full-universe pull (~4k fixtures +
    # ~1.8k markets) took ~115 sequential 50-doc round-trips -- long enough to silently die
    # mid-execution (no health doc, no error) rather than return an honest error. 500/page
    # cuts that to ~12 round-trips; confirmed 1000/page pulls the same data in ~30s total.
    page_size = 500
    while len(out) < limit and page <= (limit // page_size + 2):
        r = document_search(filters=flt, page=page, page_size=page_size, sorters=["_id", -1])
        dd = r.get("data") if isinstance(r, dict) else None
        batch = dd.get("data") if isinstance(dd, dict) else (dd if isinstance(dd, list) else [])
        if not batch: break
        out += batch; page += 1
    return out

def _limit(p):
    try: return int((p or {}).get("limit", 200))
    except Exception: return 200

def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]", "", s).strip()

# Deterministic tier of the semantic layer: national-team names are a finite, known
# set, so a PT/EN/abbrev -> canonical-code map links the bulk of cross-language pairs
# WITHOUT an LLM call and across the FULL fixture universe (no candidate truncation).
# The semantic LLM step is then reserved for the genuine long tail (spelling variants,
# entities not yet in the map). Raised the deterministic link rate 1% -> ~43% on staging.
COUNTRY_MAP = {
    "estados unidos": "us", "usa": "us", "united states": "us", "eua": "us",
    "bosnia": "ba", "bosnia and herzegovina": "ba", "bosnia e herzegovina": "ba",
    "holanda": "nl", "netherlands": "nl", "paises baixos": "nl",
    "marrocos": "ma", "morocco": "ma", "africa do sul": "za", "south africa": "za",
    "canada": "ca", "panama": "pa", "inglaterra": "eng", "england": "eng",
    "alemanha": "de", "germany": "de", "franca": "fr", "france": "fr",
    "suecia": "se", "sweden": "se", "egito": "eg", "egypt": "eg",
    "australia": "au", "austria": "at", "cabo verde": "cv", "cape verde": "cv",
    "argentina": "ar", "paraguai": "py", "paraguay": "py", "brasil": "br", "brazil": "br",
    "espanha": "es", "spain": "es", "uruguai": "uy", "uruguay": "uy",
    "belgica": "be", "belgium": "be", "nova zelandia": "nz", "new zealand": "nz",
    "arabia saudita": "sa", "saudi arabia": "sa", "japao": "jp", "japan": "jp",
    "coreia do sul": "kr", "south korea": "kr", "mexico": "mx", "portugal": "pt",
    "italia": "it", "italy": "it", "croacia": "hr", "croatia": "hr",
    "dinamarca": "dk", "denmark": "dk", "suica": "ch", "switzerland": "ch",
    "equador": "ec", "ecuador": "ec", "catar": "qa", "qatar": "qa",
    "senegal": "sn", "gana": "gh", "ghana": "gh", "camaroes": "cm", "cameroon": "cm",
    "nigeria": "ng", "tunisia": "tn", "argelia": "dz", "algeria": "dz",
    "colombia": "co", "peru": "pe", "chile": "cl", "costa rica": "cr",
    "polonia": "pl", "poland": "pl", "servia": "rs", "serbia": "rs",
    "gales": "wal", "wales": "wal", "escocia": "sco", "scotland": "sco",
    "noruega": "no", "norway": "no", "macedonia do norte": "mk", "north macedonia": "mk",
    "republica dominicana": "do", "dominican republic": "do", "rd congo": "cd",
    "republica democratica do congo": "cd", "dr congo": "cd", "congo dr": "cd",
    "jamaica": "jm", "nicaragua": "ni", "madagascar": "mg", "burundi": "bi",
    "costa do marfim": "ci", "ivory coast": "ci", "cote divoire": "ci", "cote d ivoire": "ci",
    "jordania": "jo", "jordan": "jo", "uzbequistao": "uz", "uzbekistan": "uz",
    "ira": "ir", "iran": "ir", "iraque": "iq", "iraq": "iq", "turquia": "tr", "turkey": "tr",
    "curacao": "cw", "haiti": "ht", "republica tcheca": "cz", "tchequia": "cz",
    "czech republic": "cz", "czechia": "cz", "russia": "ru", "ucrania": "ua", "ukraine": "ua",
    "grecia": "gr", "greece": "gr", "irlanda": "ie", "ireland": "ie", "venezuela": "ve",
    "bolivia": "bo", "honduras": "hn", "guatemala": "gt", "el salvador": "sv",
    "trinidad e tobago": "tt", "trinidad and tobago": "tt", "emirados arabes unidos": "ae",
    "uae": "ae", "nova caledonia": "nc", "new caledonia": "nc",
    # FIFA/fixture-side official name variants (the sportradar side often differs from common PT/EN)
    "korea republic": "kr", "korea dpr": "kp", "north korea": "kp", "coreia do norte": "kp",
    "ir iran": "ir", "china pr": "cn", "china": "cn", "turkiye": "tr", "czech republic": "cz",
}

def _canon(s):
    """Map a team name to a canonical country code when known; else fall back to _norm
    (so cognates still match and non-country names are unaffected)."""
    n = _norm(s)
    return COUNTRY_MAP.get(n, n)

def _sim(x, y):
    """Do two team names plausibly denote the same team? canonical-equal, substring, or
    >=50% token overlap. Used to GATE the LLM's semantic links."""
    if _canon(x) == _canon(y): return True
    nx, ny = _norm(x), _norm(y)
    if nx and ny and (nx in ny or ny in nx): return True
    tx, ty = set(nx.split()), set(ny.split())
    inter = tx & ty
    return bool(inter) and len(inter) / max(1, min(len(tx), len(ty))) >= 0.5

def _valid_link(mk, fx):
    """Deterministic gate over an LLM-proposed market->fixture link: BOTH teams must
    correspond (a bijection). Rejects partial/hallucinated matches like
    'Egito vs Irã' -> 'Australia vs Egypt' (Irã matches neither side)."""
    m, f = str(mk or "").split(" vs "), str(fx or "").split(" vs ")
    if len(m) != 2 or len(f) != 2: return False
    return (_sim(m[0], f[0]) and _sim(m[1], f[1])) or (_sim(m[0], f[1]) and _sim(m[1], f[0]))

def _pairing(v):
    for _mt, md in (v.get("markets_tier3") or {}).items():
        if isinstance(md, dict):
            for o in md.get("options", []) or []:
                if isinstance(o, dict) and (o.get("home_team") or o.get("away_team")):
                    return o.get("home_team"), o.get("away_team")
    return None, None

# A finished match's pre-match analysis is dead content: nobody reads it as a preview
# anymore, so a misattribution there is archival debt, not a live incident -- and
# re-researching it is pure cost. Learned live on SBOT Prd during the World Cup pause:
# the 500 newest researched fixtures were ALL closed (paused league), and the first heal
# cycle re-researched 22 already-played matches. Missing/unknown status counts as
# relevant (never hide a possibly-live page).
FINISHED_STATUSES = ("closed", "ended", "cancelled")

# Investigator evidence: fixtures whose research landed within this window were written by ONE
# pipeline batch -- the signature of the #705 class (one analysis copied across a batch).
BATCH_WINDOW_SECONDS = 900

def _ts(raw):
    """Epoch seconds from an RFC 2822 or ISO 8601 stamp, or None."""
    if not raw: return None
    try: return parsedate_to_datetime(str(raw)).timestamp()
    except Exception: pass
    try: return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except Exception: return None

def _research_ts(v, d):
    """When this fixture's research was written: the pipeline's own stamp when present
    (pre_match_research_at), else the doc's last write."""
    return _ts(v.get("pre_match_research_at")) or _ts(d.get("updated") or d.get("created"))

def _is_placeholder_name(name):
    """Bracket placeholder ('W95', 'L96', '1A', '95'): a short (<=4 chars), space-less token
    with a digit. Mirrors filter_determined_fixtures in the coverage controller, which DROPS
    such fixtures from research -- there is nothing to research until the teams are known."""
    n = str(name or "").strip()
    if not n: return True
    if " " in n: return False
    if not any(ch.isdigit() for ch in n): return False
    return len(n) <= 4

def _undetermined(v, title):
    """At least one side of this fixture is still a bracket slot."""
    home, away = v.get("home_competitor_name"), v.get("away_competitor_name")
    if not (home and away) and " vs " in title:
        home, away = title.split(" vs ", 1)
    return _is_placeholder_name(home) or _is_placeholder_name(away)

def scan_edges(request_data: dict) -> dict:
    """analysis <-> fixture: distinct matches can't share an identical pre-match analysis.

    Alerting/healing metric (broken_edges) covers only groups touching at least one
    not-yet-played, team-determined fixture. Two classes are counted separately, never
    healed and never alerted on: groups made entirely of finished matches
    (broken_played_edges -- integrity debt, no live page to fix) and groups made entirely
    of undetermined bracket slots ('W95 vs W96': broken_placeholder_edges -- they SHARE
    the 'teams not yet known' text by design, and research drops them anyway). Mixed
    groups stay: a real fixture carrying a placeholder's text is a live misattribution,
    and only its team-determined fixtures are handed to the heal (learned live on
    staging: undetermined ids were re-dispatched every round, silently dropped by the
    research workflow, and starved the backlog of heal slots)."""
    p = request_data.get("params", {}) or request_data
    try: docs = _docs("sportradar-fixture", {"value.has_pre_match_research": True}, _limit(p))
    except Exception as ex:
        return {"status": True, "data": {"health": {"edge": "analysis<->fixture", "error": str(ex)}, "flagged": [], "heal_needed": False}}
    enriched = []
    for d in docs:
        v = d.get("value", {}) or {}
        tf = (v.get("pre_match_research") or {}).get("team_form") or {}
        ha = ((tf.get("home") or {}).get("analysis") or "").strip()
        title = re.sub(r"\s*\(\d+\)\s*$", "", str(v.get("title") or "")).strip()
        if ha and title:
            status = str(v.get("status") or "").lower()
            finished = status in FINISHED_STATUSES
            enriched.append((title, v.get("sport_event_id"), finished, re.sub(r"\s+", " ", ha.lower())[:160],
                             bool(status), _research_ts(v, d), _undetermined(v, title)))
    groups = defaultdict(set); group_ids = defaultdict(set); group_live_ids = defaultdict(set)
    group_unknown_ids = defaultdict(set); group_ts = defaultdict(list)
    group_undet_ids = defaultdict(set); group_det_live_ids = defaultdict(set)
    for title, sid, finished, key, status_known, ts, undetermined in enriched:
        groups[key].add(title)
        if ts is not None: group_ts[key].append(ts)
        if sid:
            group_ids[key].add(sid)
            if not finished:
                group_live_ids[key].add(sid)
                if not status_known: group_unknown_ids[key].add(sid)
                if undetermined: group_undet_ids[key].add(sid)
                else: group_det_live_ids[key].add(sid)
    collapsed = {k: sorted(v) for k, v in groups.items() if len(v) > 1}
    played_groups = {k: v for k, v in collapsed.items() if not group_live_ids.get(k)}
    # live but every fixture still a bracket slot: expected to share the placeholder text
    placeholder_groups = {k: v for k, v in collapsed.items()
                          if group_live_ids.get(k) and not group_det_live_ids.get(k)}
    live_groups = {k: v for k, v in collapsed.items() if group_det_live_ids.get(k)}
    broken = sum(len(v) - 1 for v in live_groups.values())
    broken_played = sum(len(v) - 1 for v in played_groups.values())
    broken_placeholder = sum(len(v) - 1 for v in placeholder_groups.values())
    # fixture_ids feed the auto-heal: only the NOT-YET-PLAYED fixtures of live groups get
    # re-researched (we can't tell which fixture rightfully owns the analysis, and
    # re-researching a live owner is harmless -- but re-researching a finished match is
    # cost with no reader).
    # fixture_ids = the team-DETERMINED live fixtures only (the ones research can act on);
    # undetermined ids ride along for transparency but are never dispatched.
    flagged = [{"fixtures": v, "fixture_ids": sorted(group_det_live_ids.get(k, set())),
                "undetermined_ids": sorted(group_undet_ids.get(k, set())), "analysis": k[:120]}
               for k, v in list(live_groups.items())[:10]]
    n = len(enriched)
    # investigator evidence (belief.py): do we KNOW the flagged fixtures are upcoming, and were the
    # collapsed groups written together in one pipeline batch (the #705 signature)?
    live_ids = sum(len(group_live_ids.get(k, ())) for k in live_groups)
    unknown_status_ids = sum(len(group_unknown_ids.get(k, ())) for k in live_groups)
    batch_groups = sum(1 for k in live_groups if len(group_ts.get(k, [])) > 1
                       and (max(group_ts[k]) - min(group_ts[k])) <= BATCH_WINDOW_SECONDS)
    placeholder_ids = sum(len(group_undet_ids.get(k, ())) for k in live_groups)
    health = {"edge": "analysis<->fixture", "sampled": n, "collapsed_groups": len(collapsed),
              "broken_edges": broken, "broken_played_edges": broken_played,
              "broken_placeholder_edges": broken_placeholder, "placeholder_groups": len(placeholder_groups),
              "broken_rate_pct": round(100 * broken / n) if n else 0,
              "live_groups": len(live_groups), "batch_groups": batch_groups,
              "live_ids": live_ids, "unknown_status_ids": unknown_status_ids,
              "placeholder_ids": placeholder_ids}
    return {"status": True, "data": {"health": health, "flagged": flagged, "heal_needed": broken > 0}}

# Market types / labels that legitimately span several fixtures (outrights, group winners,
# top scorer, specials): identical options across fixtures there are not a misattribution.
# Word-bounded on purpose: "match_winner" is a match market ("_" is a word character, so
# \bwinner\b does not fire inside it), while "outright_winner", "tournament winner",
# "Campeão", "Melhor Seleção Africana" are the outright-like labels seen live.
OUTRIGHT_LIKE = re.compile(r"\b(outright\w*|winner|vencedor\w*|campe\w*|group\w*|grupo\w*|top_?scorer|"
                           r"artilheiro\w*|especial|special\w*|futures?|to_?win|qualif\w*|classific\w*|melhor|best)\b", re.I)

def scan_odds(request_data: dict) -> dict:
    """odd <-> market <-> fixture: a market's options must reference the fixture it declares.

    Besides the count, emits the investigator's evidence: how many flagged docs differ from
    their declared fixture by ID ONLY (same teams -- a bookmaker id remap) vs mix content from
    several fixtures (a refresh merge), how many are outright-like markets (expected to span
    fixtures), and how old the newest market doc is (is the refresh even running?)."""
    p = request_data.get("params", {}) or request_data
    try: docs = _docs("entain-markets-tier3", {}, _limit(p))
    except Exception as ex:
        return {"status": True, "data": {"health": {"edge": "odd<->market<->fixture", "error": str(ex)}, "flagged": []}}
    n = broken = id_only_n = outright_n = 0; flagged = []; newest = None
    for d in docs:
        v = d.get("value", {}) or {}; top = v.get("bwin_fixture_id")
        ts = _ts(d.get("updated") or d.get("created"))
        if ts is not None and (newest is None or ts > newest): newest = ts
        fids, teams, mtypes = set(), set(), set()
        for mt, md in (v.get("markets_tier3") or {}).items():
            if not isinstance(md, dict): continue
            mtypes.add(str(mt))
            for o in md.get("options", []) or []:
                if not isinstance(o, dict): continue
                if o.get("fixture_id"): fids.add(o["fixture_id"])
                ht, at = o.get("home_team"), o.get("away_team")
                if ht or at: teams.add((ht, at))
        if not (fids or teams): continue
        n += 1
        bad = (bool(fids) and (len(fids) > 1 or (top and top not in fids))) or (len(teams) > 1)
        if bad:
            broken += 1
            id_only = len(teams) <= 1 and len(fids) == 1 and bool(top) and top not in fids
            outright = any(OUTRIGHT_LIKE.search(str(x)) for x in list(mtypes) + [t for pr in teams for t in pr if t])
            id_only_n += int(id_only); outright_n += int(outright)
            if len(flagged) < 10:
                flagged.append({"declared_fixture": top, "fixture_ids": [top] if top else [],
                                "option_fixtures": sorted(fids)[:4], "pairings": [list(t) for t in list(teams)[:4]],
                                "market_types": sorted(mtypes)[:4], "id_only": id_only, "outright_like": outright})
    health = {"edge": "odd<->market<->fixture", "sampled": n, "misattributed": broken,
              "broken_rate_pct": round(100 * broken / n) if n else 0,
              "flagged_total": broken, "flagged_id_only": id_only_n, "flagged_outright_like": outright_n}
    if newest is not None:
        health["hours_since_refresh"] = round((datetime.now(timezone.utc).timestamp() - newest) / 3600, 1)
    return {"status": True, "data": {"health": health, "flagged": flagged}}

def scan_link(request_data: dict) -> dict:
    """market -> fixture linkability: can each market be linked to a fixture? Deterministic
    (accent-normalized name match) links the cognates; the unresolved set (cross-language
    translations) is handed to the semantic resolver."""
    p = request_data.get("params", {}) or request_data
    lim = _limit(p)
    try:
        # Pull the FULL fixture set (not a 300-doc slice): markets must be linkable against
        # every fixture, not the first page. The 500 cap on markets was sized for the
        # original small datasets ("markets are few") -- an enterprise-scale pod can have
        # 1000s (SBOT Prd: ~1.8k), and unlike the universe/unresolved caps below, this one
        # wasn't reported when it silently dropped markets before they were ever counted.
        # Match the fixture side: pull the full set, no silent pre-count truncation.
        fdocs = _docs("sportradar-fixture", {}, max(lim, 5000))
        mdocs = _docs("entain-markets-tier3", {}, max(lim, 5000))
    except Exception as ex:
        return {"status": True, "data": {"health": {"edge": "market->fixture(link)", "error": str(ex)}, "unresolved_sample": [], "fixture_universe": []}}
    fixture_keys = set(); universe = []; fidx_full = {}; canon_idx = {}
    for d in fdocs:
        v = d.get("value", {}) or {}
        sid = v.get("sport_event_id")
        for hk, ak in (("home_competitor_name", "away_competitor_name"),
                       ("home_competitor_name_original", "away_competitor_name_original")):
            h, a = v.get(hk), v.get(ak)
            if h and a: fixture_keys.add(frozenset([_canon(h), _canon(a)]))
        h, a = v.get("home_competitor_name"), v.get("away_competitor_name")
        if h and a:
            title = f"{h} vs {a}"; universe.append(title)
            if sid:
                fidx_full[title] = sid
                canon_idx[frozenset([_canon(h), _canon(a)])] = (title, sid)
    total = linked = 0; unresolved = []; midx = {}; det_links = []
    for d in mdocs:
        v = d.get("value", {}) or {}
        ht, at = _pairing(v)
        if not (ht and at): continue
        total += 1
        key = frozenset([_canon(ht), _canon(at)])
        if key in fixture_keys:
            linked += 1
            hit = canon_idx.get(key); bid = v.get("bwin_fixture_id")
            if hit and bid:
                det_links.append({"bwin_fixture_id": bid, "sport_event_id": hit[1],
                                  "market": f"{ht} vs {at}", "fixture": hit[0], "source": "deterministic"})
        else:
            pair = f"{ht} vs {at}"; unresolved.append(pair)
            if v.get("bwin_fixture_id"): midx[pair] = v["bwin_fixture_id"]
    # No silent caps: hand the FULL fixture universe + all unresolved markets to the
    # semantic step. Cap only as a prompt-size backstop, and REPORT anything dropped
    # (the old [:150] alphabetical cut silently hid ~half the fixtures -> false orphans).
    UNI_CAP, MKT_CAP = 600, 120
    uni_all = sorted(set(universe))
    uni = uni_all[:UNI_CAP]; sample = unresolved[:MKT_CAP]
    health = {"edge": "market->fixture(link)", "markets": total, "linked_deterministic": linked,
              "det_link_rate_pct": round(100 * linked / total) if total else 0, "unresolved": len(unresolved),
              "universe_dropped": len(uni_all) - len(uni), "unresolved_dropped": len(unresolved) - len(sample)}
    # market_index/fixture_index let a deterministic step attach ids to the semantic matches.
    return {"status": True, "data": {"health": health, "unresolved_sample": sample, "fixture_universe": uni,
            "deterministic_links": det_links,
            "market_index": {k: midx[k] for k in sample if k in midx},
            "fixture_index": {t: fidx_full[t] for t in uni if t in fidx_full}}}

def resolve_link_ids(request_data: dict) -> dict:
    """Attach ids to the semantic matches deterministically (no LLM id-handling):
    market pairing -> bwin_fixture_id, fixture title -> sport_event_id. The result is a
    usable bwin<->sportradar resolution table — the healed edge fed into the graph."""
    p = request_data.get("params", {}) or request_data
    matches = p.get("matches") or []
    mi = p.get("market_index") or {}
    fi = p.get("fixture_index") or {}
    # Start from the deterministic links (already id-resolved by scan_link), then add the
    # semantic recoveries on top -> a COMPLETE bwin<->sportradar resolution table.
    links = [l for l in (p.get("deterministic_links") or []) if isinstance(l, dict)]
    det_n = len(links); rejected = 0
    for m in matches:
        if not isinstance(m, dict): continue
        mk, fx = m.get("market"), m.get("fixture")
        if not _valid_link(mk, fx):   # deterministic gate: drop hallucinated/partial LLM links
            rejected += 1; continue
        bid, sid = mi.get(mk), fi.get(fx)
        if bid and sid:
            links.append({"bwin_fixture_id": bid, "sport_event_id": sid,
                          "market": mk, "fixture": fx, "source": "semantic-heal"})
    return {"status": True, "data": {"links": links, "resolved": len(links),
            "deterministic": det_n, "semantic": len(links) - det_n, "rejected": rejected}}

def _edge_history(edge, n=30):
    """This edge's prior health-doc values, newest first -- the loop's only memory."""
    try:
        from core.document.controller import document_search
        r = document_search(filters={"name": "context_graph_health"}, page=1, page_size=n,
                             sorters=["created", -1])
        dd = r.get("data") if isinstance(r, dict) else None
        rows = dd.get("data") if isinstance(dd, dict) else (dd if isinstance(dd, list) else [])
    except Exception:
        return []
    out = []
    for row in rows or []:
        v = row.get("value") or {}
        if (v.get("health") or {}).get("edge") == edge:
            out.append(v)
    return out

def investigate_edge(request_data: dict) -> dict:
    """Bayesian investigator (belief.py, embedded below): a distribution over the competing
    causes of this edge's broken count, updated from deterministic evidence + the doc trail.
    Runs BEFORE heal (so heal can read `action`) and before save-health (so the history it
    reads is genuinely the prior readings). Never raises: a belief failure must never fail
    the audit -- it degrades to 'no belief', which every consumer treats as unknown."""
    p = request_data.get("params", {}) or request_data
    health = p.get("health") or {}
    edge = health.get("edge") or "unknown"
    heal_agent = (p.get("heal_agent") or "").strip()
    heal_configured = bool(heal_agent) and not heal_agent.startswith("$")
    try: max_attempts = int(p.get("max_heal_attempts", 3) or 3)
    except Exception: max_attempts = 3
    try:
        belief = investigate(edge, health, p.get("flagged") or [], _edge_history(edge),
                             heal_configured, max_attempts)
    except Exception as e:
        belief = {"version": BELIEF_VERSION, "edge": edge, "incident": False, "action": "none",
                  "escalate": False, "error": str(e)[:150]}
    return {"status": True, "data": {"belief": belief}}

def _stuck_heal_attempts(current_broken):
    """How many CONSECUTIVE prior analysis<->fixture scans attempted a heal WITHOUT the
    broken count improving, walking back from now. Progress resets the chain: a backlog
    draining 13 -> 10 -> 7 across scans never trips the budget (each attempt helped);
    13 -> 13 -> 13 does (healing isn't working -- stop dispatching and call a human).
    Read from the persisted health-doc history: each scan is a fresh process, so the
    doc trail is the loop's only memory -- same pattern the transition detection uses."""
    try:
        from core.document.controller import document_search
        r = document_search(filters={"name": "context_graph_health"}, page=1, page_size=30,
                             sorters=["created", -1])
        dd = r.get("data") if isinstance(r, dict) else None
        rows = dd.get("data") if isinstance(dd, dict) else (dd if isinstance(dd, list) else [])
    except Exception:
        return 0
    n, cur = 0, current_broken
    for row in rows or []:
        v = row.get("value") or {}
        h = v.get("health") or {}
        if h.get("edge") != "analysis<->fixture":
            continue
        broken = h.get("broken_edges") or 0
        attempted = ((v.get("healed") or {}).get("heal_count") or 0) > 0
        if broken > 0 and attempted and cur >= broken:
            n += 1; cur = broken
        else:
            break
    return n


def trigger_analysis_heal(request_data: dict) -> dict:
    """Re-research the fixtures in collapsed analysis groups, via async agent dispatches.

    Each affected fixture gets one `context-heal-runner` dispatch (delay=True), which runs
    this pod's per-fixture research workflow (fresh web search + LLM extract + doc update)
    server-side on its own -- the connector only fires the dispatches and returns in ms.
    Deliberately NOT synchronous: each research takes ~a minute, and a dozen sequential
    ones inside one connector execution is exactly the silent-death-mid-run failure mode
    scan_link hit at enterprise scale.

    Bounded twice: max_fixtures_per_run caps cost per scan (the backlog drains across
    scheduled scans, verified by the next scan's broken count), and _stuck_heal_attempts
    stops re-dispatching after max_heal_attempts consecutive no-progress rounds and lets
    notify_slack escalate to a human instead."""
    p = request_data.get("params", {}) or request_data
    if not p.get("heal_needed"):
        return {"status": True, "data": {"healed": [], "heal_count": 0, "skipped": "edge is clean"}}
    heal_agent = (p.get("heal_agent") or "").strip()
    if not heal_agent or heal_agent.startswith("$"):
        return {"status": True, "data": {"healed": [], "heal_count": 0, "skipped": "heal not configured"}}

    # Investigator gate (belief.py): a not-a-defect or heal-mechanism-failing belief skips the
    # dispatch. It can only make healing MORE conservative -- the budget below still caps it.
    belief = p.get("belief") or {}
    if isinstance(belief, dict) and belief.get("action") == "skip_heal":
        return {"status": True, "data": {"healed": [], "heal_count": 0, "belief_action": "skip_heal",
                                          "skipped": "investigator: %s" % (belief.get("explain") or belief.get("top") or "?")}}

    health = p.get("health") or {}
    current_broken = health.get("broken_edges") or 0
    max_attempts = int(p.get("max_heal_attempts", 3) or 3)
    stuck = _stuck_heal_attempts(current_broken)
    if stuck >= max_attempts:
        return {"status": True, "data": {"healed": [], "heal_count": 0, "budget_exceeded": True,
                                          "prior_attempts": stuck, "max_attempts": max_attempts,
                                          "skipped": "no progress after %d heal rounds" % stuck}}

    # unique fixture ids across flagged groups, order-preserving
    ids, seen = [], set()
    for g in (p.get("flagged") or []):
        for fid in (g.get("fixture_ids") or []) if isinstance(g, dict) else []:
            if fid and fid not in seen:
                seen.add(fid); ids.append(fid)
    cap = int(p.get("max_fixtures_per_run", 5) or 5)
    batch, backlog = ids[:cap], max(0, len(ids) - cap)

    token = os.environ.get("MACHINA_PROJECT_KEY", "")
    out = []
    for fid in batch:
        try:
            req = urllib.request.Request("http://localhost:5003/agent/executor/" + heal_agent,
                data=json.dumps({"context-agent": {"fixture_id": fid},
                                 "agent-config": {"delay": True}}).encode(), method="POST",
                headers={"X-Api-Token": token, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            out.append({"fixture_id": fid, "status": "dispatched"})
        except Exception as e:
            out.append({"fixture_id": fid, "error": str(e)[:120]})
    return {"status": True, "data": {"healed": out, "heal_count": len([o for o in out if not o.get("error")]),
                                      "backlog": backlog}}


# Raw broken-COUNT field per edge, not the rounded broken_rate_pct: round(100*1/500) is
# 0, so a genuine single broken record can silently round down to a "clean" 0% and never
# alert. The count is exact; the percentage is just for display.
BROKEN_COUNT_FIELD = {"analysis<->fixture": "broken_edges", "odd<->market<->fixture": "misattributed"}

def notify_slack(request_data: dict) -> dict:
    """Post to Slack on a broken TRANSITION for one edge -- entering a broken state (0
    broken -> some) or recovering (some -> 0). Silent while unchanged, so an
    already-flagged, still-open issue doesn't re-page every scan. Only covers edges in
    BROKEN_COUNT_FIELD (analysis<->fixture, odd<->market<->fixture) -- the linkability
    edge's link-rate isn't inherently good/bad the same way (many markets are
    structurally unlinkable outrights), so it has no verdict to alert on here; this
    no-ops cleanly if wired to it anyway. Reuses the assessment the eval prompt already
    wrote -- it's already a specific, human-written summary, better than anything a
    template string could produce. Best-effort: never raises (a notify failure must
    never fail the audit)."""
    p = request_data.get("params", {}) or request_data
    health = p.get("health") or {}
    edge = health.get("edge", "unknown")
    count_field = BROKEN_COUNT_FIELD.get(edge)
    if count_field is None:
        return {"status": True, "data": {"notified": False, "skipped": "edge has no broken-count signal"}}
    count = health.get(count_field)
    rate = health.get("broken_rate_pct")
    if count is None:
        return {"status": True, "data": {"notified": False, "skipped": "no %s on this edge" % count_field}}

    webhook = (p.get("webhook_url") or "").strip()
    if not webhook or webhook.startswith("$"):
        try:
            from core.document.controller import document_search
            r = document_search(filters={"name": "slack-notify-config"}, page=1, page_size=1)
            dd = r.get("data") if isinstance(r, dict) else None
            rows = dd.get("data") if isinstance(dd, dict) else (dd if isinstance(dd, list) else [])
            if rows:
                webhook = ((rows[0].get("value") or {}).get("webhook_url") or "").strip()
        except Exception:
            pass
    if not webhook:
        return {"status": True, "data": {"notified": False, "skipped": "no webhook configured"}}

    # context_graph_health holds every edge under the same document name, so filter by
    # name then walk client-side to the first (most recent) match for THIS edge. This
    # task runs before save-health persists the current run, so the first match found
    # here is genuinely the prior reading -- same trick surface-verify uses.
    # One history read serves both needs: the immediately-prior reading (transition
    # detection) AND, on recovery, the whole incident's stats -- consecutive broken
    # readings walking back from now (peak count, heal rounds, fixtures re-researched).
    # Without the incident walk, the recovered message reports only the last reading
    # ("was 1" after a 13->10->7->4->1 drain) and the story is invisible to the reader.
    prev_count, prev_budget_exceeded, prev_belief_escalate = None, False, False
    peak, healed_total, heal_rounds = 0, 0, 0
    try:
        from core.document.controller import document_search
        r = document_search(filters={"name": "context_graph_health"}, page=1, page_size=50,
                             sorters=["created", -1])
        dd = r.get("data") if isinstance(r, dict) else None
        rows = dd.get("data") if isinstance(dd, dict) else (dd if isinstance(dd, list) else [])
        first = True
        for row in rows or []:
            rv = row.get("value") or {}
            if (rv.get("health") or {}).get("edge") != edge:
                continue
            b = (rv.get("health") or {}).get(count_field) or 0
            if first:
                prev_count = (rv.get("health") or {}).get(count_field)
                prev_budget_exceeded = bool((rv.get("healed") or {}).get("budget_exceeded"))
                prev_belief_escalate = bool((rv.get("belief") or {}).get("escalate"))
                first = False
            if b <= 0:
                break  # incident start reached
            peak = max(peak, b)
            hc = (rv.get("healed") or {}).get("heal_count") or 0
            if hc:
                healed_total += hc; heal_rounds += 1
    except Exception:
        pass

    healed = p.get("healed") or {}
    heal_count = healed.get("heal_count") or 0
    budget_exceeded = bool(healed.get("budget_exceeded"))
    belief = p.get("belief") if isinstance(p.get("belief"), dict) else {}
    narrative = (p.get("narrative") or "").strip()

    was_broken = bool(prev_count and prev_count > 0)
    is_broken = count > 0
    # Hitting the heal budget is news even when the broken count itself didn't move --
    # auto-heal just gave up, which is exactly when a human must take over.
    newly_exhausted = is_broken and budget_exceeded and not prev_budget_exceeded
    # The investigator escalating is news too: the count may not have moved, but the belief now
    # says a human is needed -- and WHY -- before the blind budget would have paged.
    newly_escalated = is_broken and bool(belief.get("escalate")) and not prev_belief_escalate
    if is_broken == was_broken and not newly_exhausted and not newly_escalated:
        return {"status": True, "data": {"notified": False, "skipped": "unchanged"}}

    # Plain-language meaning of a broken edge, so the reader doesn't need to know the
    # edge taxonomy to understand what users are actually seeing.
    meaning = {
        "analysis<->fixture": "%s upcoming match page(s) are showing a pre-match analysis that belongs to a DIFFERENT match.",
        "odd<->market<->fixture": "%s market(s) reference odds/options from the wrong fixture.",
    }.get(edge, "%s record(s) are attributed to the wrong entity.")
    played = health.get("broken_played_edges") or 0
    played_note = (" (%s more on already-played matches -- archival debt, not healed)" % played) if played else ""
    undet = health.get("broken_placeholder_edges") or 0
    if undet:
        played_note += (" (%s more between undetermined bracket slots -- they share the 'teams not yet known' "
                        "text by design, not healed)" % undet)

    assessment = (p.get("assessment") or "").strip()
    # Investigator block: the most likely cause with its probability, WHY (the evidence), the next
    # check -- narrated by the prompt when available, deterministic otherwise.
    investigator = ""
    if belief.get("incident") and belief.get("hypotheses"):
        top = belief["hypotheses"][0]
        pct = int(round((top.get("p") or 0) * 100))
        investigator = "\n>:mag: *Investigator:* most likely `%s` (%s%%) -- %s" % (
            top.get("cause"), pct, narrative or belief.get("explain") or "")
        if belief.get("escalate_reason"):
            investigator += "\n>*Why a human:* %s" % belief["escalate_reason"]
    if is_broken and budget_exceeded:
        headline = ":rotating_light: *Context Graph -- could NOT self-heal* (`%s`)" % edge
        body = ("Still %s broken after %s heal rounds with no progress -- auto-heal is pausing. "
                 "*Needs a human.*" % (count, healed.get("prior_attempts", "?")))
        if assessment: body += "\n>%s" % assessment
        body += investigator
    elif is_broken and healed.get("belief_action") == "skip_heal":
        headline = ":mag: *Context Graph -- data issue found, heal skipped by the investigator* (`%s`)" % edge
        body = (meaning % count) + played_note + (("\n>" + assessment) if assessment else "") + investigator
    elif is_broken and newly_escalated and was_broken:
        headline = ":mag: *Context Graph -- investigator escalated* (`%s`)" % edge
        body = (meaning % count) + played_note + investigator
        if heal_count:
            body += ("\n>Auto-heal keeps re-researching (%d dispatched this round) while a human "
                     "looks at the root cause." % heal_count)
    elif is_broken and heal_count > 0:
        backlog = healed.get("backlog") or 0
        tail = " (%d more queued for the next scans)" % backlog if backlog else ""
        headline = ":adhesive_bandage: *Context Graph -- data issue found, self-healing* (`%s`)" % edge
        body = (meaning % count) + played_note + \
               (("\n>" + assessment) if assessment else "") + \
               ("\n>Auto-heal is re-researching each affected fixture (fresh web search + AI extraction "
                "replaces the misattributed text) -- %d dispatched%s; the next scans verify." % (heal_count, tail))
        body += investigator
    elif is_broken:
        headline = ":rotating_light: *Context Graph -- data issue found* (`%s`)" % edge
        body = (meaning % count) + played_note + \
               (("\n>" + assessment) if assessment else "") + \
               "\n>*Needs a human* -- auto-heal is not configured for this edge here."
        body += investigator
    else:
        headline = ":white_check_mark: *Context Graph -- recovered* (`%s`)" % edge
        if healed_total:
            body = ("Back to 0 broken -- the incident peaked at %s; auto-heal re-researched %s fixture(s) "
                     "across %s round(s) (fresh web search + AI extraction per fixture), no human needed."
                     % (peak, healed_total, heal_rounds))
        else:
            body = "Back to 0 broken (incident peaked at %s)." % (peak or prev_count)

    text = "%s\n>%s" % (headline, body)
    body_bytes = json.dumps({"text": text}).encode()
    req = urllib.request.Request(webhook, data=body_bytes, method="POST",
                                  headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
        return {"status": True, "data": {"notified": True, "edge": edge, "rate": rate}}
    except Exception as e:
        return {"status": True, "data": {"notified": False, "error": str(e)[:150]}}
'''

EVAL_SCHEMA = {
    "title": "ContextGraphAssessment",
    "type": "object",
    "properties": {"assessment": {"type": "string"}},
    "required": ["assessment"],
}
EVAL_INSTR = (
    "You audit a sports **Context Graph**. You receive edge-health counts (_1-health) and a list of "
    "flagged broken edges (_2-flagged) for ONE edge type. A broken edge means data attributed to the "
    "WRONG entity — e.g. a pre-match analysis or an odds line filed under the wrong fixture.\n"
    "Write a precise 2-3 sentence assessment for an engineering/exec reader: name the edge, how many "
    "are broken and the rate, plus ONE concrete example drawn from _2-flagged. If nothing is broken, "
    "state plainly that the edge is internally consistent. Be terse and factual — no advice, no fluff."
)

LINK_SCHEMA = {
    "title": "ContextGraphLink",
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"market": {"type": "string"}, "fixture": {"type": "string"}},
                "required": ["market", "fixture"],
            },
        },
        "orphans": {"type": "array", "items": {"type": "string"}},
        "assessment": {"type": "string"},
    },
    "required": ["matches", "orphans", "assessment"],
}
LINK_INSTR = (
    "You HEAL a Context Graph **linkability** edge — the value a semantic layer adds over a deterministic "
    "join.\n"
    "_1-unresolved is a list of betting-market team pairings (often Portuguese, from the bookmaker) that a "
    "deterministic accent-normalized match could NOT link to a fixture. _2-fixtures is the list of real "
    "fixtures (team names, often English).\n"
    "For EACH unresolved pairing, decide whether the SAME match exists in _2-fixtures, accounting for "
    "language and spelling (e.g. 'Egito vs Austrália' = 'Egypt vs Australia'; 'Alemanha vs Paraguai' = "
    "'Germany vs Paraguay').\n"
    "Output `matches`: for every pairing you can confidently link, an object {market: <the unresolved "
    "pairing, verbatim>, fixture: <the matching fixture from _2-fixtures, verbatim>}. Put pairings with NO "
    "matching fixture into `orphans` (verbatim). Do not invent fixtures — only link to entries present in "
    "_2-fixtures. Also a 2-sentence `assessment` naming ONE recovered example (PT→EN) — the link a "
    "deterministic join misses."
)

INVESTIGATE_SCHEMA = {
    "title": "ContextGraphInvestigation",
    "type": "object",
    "properties": {"narrative": {"type": "string"}},
    "required": ["narrative"],
}
INVESTIGATE_INSTR = (
    "You NARRATE a Context Graph investigator's belief state for an engineer reading Slack. "
    "_1-belief is a JSON belief: ranked hypotheses (cause, p, remedy, next_check), the evidence lines "
    "that produced them, and the decision (action, escalate, escalate_reason). _2-health is the edge's "
    "raw counts. The numbers were computed deterministically -- you do NOT re-estimate them.\n"
    "Write a 2-3 sentence `narrative`: (1) the most likely cause with its probability, (2) WHY, citing the "
    "evidence lines in plain words (which signals moved the belief), (3) the single next check that would "
    "most change the picture, and the runner-up cause with its probability. If escalate is true, say in "
    "one clause why a human is needed. Terse, factual, no advice beyond the next check, no invented "
    "evidence, no numbers that are not in _1-belief."
)

# --- workflow fragments ---
HVAL = (
    "{'edge':$.get('cg_health', {}).get('edge','?'),'health':$.get('cg_health', {}),"
    "'flagged':$.get('cg_flagged', []),'assessment':$.get('cg_summary', {}).get('assessment',''),"
    # heal attempts ride the history doc: the stuck-heal budget and the timeline both
    # reconstruct from this trail (each scan is a fresh process with no other memory).
    "'healed':$.get('cg_healed', {}),"
    # investigator: the belief state + the LLM's narration ride the same trail doc.
    "'belief':$.get('cg_belief', {}),"
    "'investigation':$.get('cg_investigation', {}).get('narrative',''),"
    "'generator':'context-verify v0.1 (investigator)'}"
)
LINKVAL = (
    "{'edge':'market->fixture(link)','health':$.get('cg_health', {}),"
    "'recovered_by_semantic':len($.get('cg_link', {}).get('matches', [])),"
    "'orphans':len($.get('cg_link', {}).get('orphans', [])),"
    "'assessment':$.get('cg_link', {}).get('assessment',''),"
    "'unresolved_sample':$.get('cg_unresolved', []),'generator':'context-verify link v0'}"
)
# The self-HEAL output: the recovered links, persisted back into the graph. This is the
# repaired sub-graph the loop feeds into the client's centralized semantic layer.
HEALVAL = (
    "{'edge':'market->fixture','links':$.get('cg_links', []),"
    "'healed_count':$.get('cg_resolved', 0),"
    "'deterministic_count':$.get('cg_det_count', 0),'semantic_count':$.get('cg_sem_count', 0),"
    "'rejected_count':$.get('cg_rejected', 0),"
    "'orphan_count':len($.get('cg_link', {}).get('orphans', [])),"
    "'orphans':$.get('cg_link', {}).get('orphans', []),"
    "'source':'deterministic+semantic','generator':'context-heal v2 (country-map + full universe)'}"
)


def _audit_workflow(name, title, desc, scan_command, with_heal=False):
    tasks = [
        {
            "name": "scan",
            "type": "connector",
            "connector": {"command": scan_command, "name": "context-verify-tools"},
            "inputs": {"limit": "$.get('limit', 200)"},
            "outputs": {
                "cg_health": "$.get('health')",
                "cg_flagged": "$.get('flagged')",
                "cg_heal": "$.get('heal_needed', False)",
            },
        },
        # investigator (belief.py): deterministic belief over the causes of a broken count. Runs
        # BEFORE heal (heal reads `action`) and before save-health (its history read is genuinely
        # the prior readings). heal_agent empty = detect-only pod.
        {
            "name": "investigate",
            "type": "connector",
            "connector": {"command": "investigate_edge", "name": "context-verify-tools"},
            "inputs": {
                "health": "$.get('cg_health', {})",
                "flagged": "$.get('cg_flagged', [])",
                "heal_agent": "'%s'" % (HEAL_AGENT_NAME if with_heal else ""),
                "max_heal_attempts": "$.get('max_heal_attempts', 3)",
            },
            "outputs": {"cg_belief": "$.get('belief', {})"},
        },
        {
            "name": "context-verify-eval",
            "type": "prompt",
            "connector": GENAI,
            "inputs": {
                "_1-health": "$.get('cg_health', {})",
                "_2-flagged": "$.get('cg_flagged', [])",
            },
            "outputs": {"cg_summary": "$"},
        },
        # the LLM narrates the belief for Slack -- only when there is an incident (saves tokens).
        {
            "name": "context-investigate-eval",
            "type": "prompt",
            "connector": GENAI,
            # only when there is an incident AND a hypothesis catalog for the edge (the odds edge has
            # a count but no catalog yet -- nothing to narrate, no LLM call)
            "condition": "len($.get('cg_belief', {}).get('hypotheses', [])) > 0",
            "inputs": {
                "_1-belief": "$.get('cg_belief', {})",
                "_2-health": "$.get('cg_health', {})",
            },
            "outputs": {"cg_investigation": "$"},
        },
    ]
    if with_heal:
        # async re-research dispatches for the collapsed fixtures; the workflow name it
        # runs is tenant-specific, baked in at provision time via ANALYSIS_HEAL_WORKFLOW.
        tasks.append(
            {
                "name": "heal",
                "type": "connector",
                "condition": "$.get('cg_heal', False) == True",
                "connector": {"command": "trigger_analysis_heal", "name": "context-verify-tools"},
                "inputs": {
                    "heal_needed": "$.get('cg_heal', False)",
                    "health": "$.get('cg_health', {})",
                    "flagged": "$.get('cg_flagged', [])",
                    "heal_agent": "'%s'" % HEAL_AGENT_NAME,
                    "belief": "$.get('cg_belief', {})",
                    "max_heal_attempts": "$.get('max_heal_attempts', 3)",
                    "max_fixtures_per_run": "$.get('max_fixtures_per_run', 5)",
                },
                "outputs": {"cg_healed": "$"},
            }
        )
    tasks += [
        # runs before save-health so it still reads the PREVIOUS reading for this
        # edge (transition detection) -- see notify_slack's docstring. Always runs
        # (no condition): it also fires the "recovered" message.
        {
            "name": "notify",
            "type": "connector",
            "connector": {"command": "notify_slack", "name": "context-verify-tools"},
            "inputs": {
                "health": "$.get('cg_health', {})",
                "assessment": "$.get('cg_summary', {}).get('assessment','')",
                "healed": "$.get('cg_healed', {})",
                "belief": "$.get('cg_belief', {})",
                "narrative": "$.get('cg_investigation', {}).get('narrative', '')",
                "webhook_url": "$TEMP_CONTEXT_VARIABLE_SLACK_WEBHOOK_URL",
            },
            "outputs": {"cg_notified": "$"},
        },
        {
            "name": "save-health",
            "type": "document",
            "config": {"action": "save", "embed-vector": False, "force-update": True},
            "documents": {"context_graph_health": HVAL},
        },
    ]
    return {
        "name": name,
        "title": title,
        "status": "active",
        "description": desc,
        "context-variables": CTX_VARS,
        "inputs": {"limit": "$.get('limit', 200)"},
        "outputs": {
            "health": "$.get('cg_health', {})",
            "assessment": "$.get('cg_summary', {}).get('assessment','')",
            "workflow-status": "'executed'",
        },
        "tasks": tasks,
    }


def _link_workflow():
    return {
        "name": "context-verify-link",
        "title": "Context Verify Link",
        "status": "active",
        "description": "heal market->fixture linkability (deterministic + semantic recovery, then persist the links)",
        "context-variables": CTX_VARS,
        "inputs": {"limit": "$.get('limit', 200)"},
        "outputs": {
            "health": "$.get('cg_health', {})",
            "healed": "len($.get('cg_link', {}).get('matches', []))",
            "workflow-status": "'executed'",
        },
        "tasks": [
            {
                "name": "scan",
                "type": "connector",
                "connector": {"command": "scan_link", "name": "context-verify-tools"},
                "inputs": {"limit": "$.get('limit', 200)"},
                "outputs": {
                    "cg_health": "$.get('health')",
                    "cg_unresolved": "$.get('unresolved_sample')",
                    "cg_fixtures": "$.get('fixture_universe')",
                    "cg_market_index": "$.get('market_index')",
                    "cg_fixture_index": "$.get('fixture_index')",
                    "cg_det_links": "$.get('deterministic_links')",
                },
            },
            {
                "name": "context-link-eval",
                "type": "prompt",
                "connector": GENAI,
                "inputs": {
                    "_1-unresolved": "$.get('cg_unresolved', [])",
                    "_2-fixtures": "$.get('cg_fixtures', [])",
                },
                "outputs": {"cg_link": "$"},
            },
            # deterministic id-resolution: attach bwin_fixture_id + sport_event_id to the matches
            {
                "name": "resolve-ids",
                "type": "connector",
                "connector": {"command": "resolve_link_ids", "name": "context-verify-tools"},
                "inputs": {
                    "matches": "$.get('cg_link', {}).get('matches', [])",
                    "deterministic_links": "$.get('cg_det_links', [])",
                    "market_index": "$.get('cg_market_index', {})",
                    "fixture_index": "$.get('cg_fixture_index', {})",
                },
                "outputs": {
                    "cg_links": "$.get('links')",
                    "cg_resolved": "$.get('resolved')",
                    "cg_det_count": "$.get('deterministic')",
                    "cg_sem_count": "$.get('semantic')",
                    "cg_rejected": "$.get('rejected')",
                },
            },
            {
                "name": "save-health",
                "type": "document",
                "config": {"action": "save", "embed-vector": False, "force-update": True},
                "documents": {"context_graph_health": LINKVAL},
            },
            # self-heal: persist the recovered links back into the graph
            {
                "name": "save-links",
                "type": "document",
                "config": {"action": "save", "embed-vector": False, "force-update": True},
                "documents": {"context_graph_links": HEALVAL},
            },
        ],
    }


def _scan_src_for_tenant():
    """SCAN_SRC with the two entain-specific doc names swapped for this pod's config.
    Plain string substitution (not .format()/f-string) because SCAN_SRC is full of
    literal { } from dict literals/comprehensions that would collide with either.
    json.dumps() re-quotes safely; with the defaults, this is a no-op (identical output)."""
    src = SCAN_SRC.replace('"sportradar-fixture"', json.dumps(FIXTURE_DOC_NAME))
    src = src.replace('"entain-markets-tier3"', json.dumps(MARKETS_DOC_NAME))
    return src


def definitions():
    tools = {
        "name": "context-verify-tools",
        "title": "Context Verify Tools",
        "status": "active",
        "description": "deterministic edge scanners (analysis + odds + linkability)",
        "filename": "context_verify.py",
        "filetype": "pyscript",
        "filecontent": _scan_src_for_tenant()
        + "\n\n# --- embedded verbatim from belief.py (investigator) ---\n"
        + _belief_src(),
        "commands": [
            {"name": "Scan", "value": "scan_edges"},
            {"name": "ScanOdds", "value": "scan_odds"},
            {"name": "ScanLink", "value": "scan_link"},
            {"name": "ResolveIds", "value": "resolve_link_ids"},
            {"name": "NotifySlack", "value": "notify_slack"},
            {"name": "TriggerAnalysisHeal", "value": "trigger_analysis_heal"},
            {"name": "Investigate", "value": "investigate_edge"},
        ],
    }
    evaluate = {
        "name": "context-verify-eval",
        "title": "Context Verify Eval",
        "type": "prompt",
        "status": "active",
        "description": "edge-agnostic semantic lens over graph-health findings",
        "instruction": EVAL_INSTR,
        "schema": EVAL_SCHEMA,
    }
    link_eval = {
        "name": "context-link-eval",
        "title": "Context Link Eval",
        "type": "prompt",
        "status": "active",
        "description": "semantic resolver for the market->fixture linkability edge",
        "instruction": LINK_INSTR,
        "schema": LINK_SCHEMA,
    }
    investigate_eval = {
        "name": "context-investigate-eval",
        "title": "Context Investigate Eval",
        "type": "prompt",
        "status": "active",
        "description": "narrates the investigator's belief state (code decides, LLM narrates)",
        "instruction": INVESTIGATE_INSTR,
        "schema": INVESTIGATE_SCHEMA,
    }
    wf_a = _audit_workflow(
        "context-verify",
        "Context Verify",
        "audit the analysis<->fixture edge",
        "scan_edges",
        with_heal=bool(ANALYSIS_HEAL_WORKFLOW),
    )
    wf_o = _audit_workflow(
        "context-verify-odds",
        "Context Verify Odds",
        "audit the odd<->market<->fixture edge",
        "scan_odds",
    )
    wf_l = _link_workflow()
    edge_workflows = [
        {
            "name": "context-verify",
            "description": "analysis<->fixture",
            "inputs": {"limit": "$.get('limit', 200)"},
            "outputs": {"health": "$.get('health', {})"},
        },
        {
            "name": "context-verify-odds",
            "description": "odd<->market<->fixture",
            "inputs": {"limit": "$.get('limit', 200)"},
            "outputs": {"health": "$.get('health', {})"},
        },
        {
            "name": "context-verify-link",
            "description": "market->fixture linkability (heal)",
            "inputs": {"limit": "$.get('limit', 200)"},
            "outputs": {"health": "$.get('health', {})"},
        },
    ]
    runner = {
        "name": "context-verify-runner",
        "title": "Context Verify Runner",
        "status": "inactive",
        "scheduled": False,
        "description": "on-demand executor — runs every edge audit + heal",
        "context-agent": {"limit": "$.get('limit', 200)"},
        "workflows": edge_workflows,
    }
    # self-evolving: a frequency sweep that keeps the graph healed as new data lands.
    # Created INACTIVE (shared pod) — set status:active + tune config-frequency to enable.
    # scheduled MUST be False: the platform dispatcher only fires scheduled=False agents
    # (scheduled=True is the cron path and, without a real cron, is silently never
    # dispatched) — same contract as loop-beat / surface-watch-beat.
    beat = {
        "name": "context-verify-beat",
        "title": "Context Verify Beat",
        "status": "inactive",
        "scheduled": False,
        "description": "continuous self-healing sweep of the context graph (set status:active to enable)",
        "context": {"config-frequency": 60},
        "context-agent": {"limit": "$.get('limit', 200)"},
        "workflows": edge_workflows,
    }
    defs = [
        ("connector", tools),
        ("prompt", evaluate),
        ("prompt", link_eval),
        ("prompt", investigate_eval),
        ("workflow", wf_a),
        ("workflow", wf_o),
        ("workflow", wf_l),
        ("agent", runner),
        ("agent", beat),
    ]
    if ANALYSIS_HEAL_WORKFLOW:
        # One async dispatch per fixture to heal: trigger_analysis_heal fires
        # agent/executor/<this> with {"fixture_id": ...} and the pod's own per-fixture
        # research workflow does the actual work server-side (fresh search + LLM +
        # doc update). Inactive/unscheduled -- executor-dispatched only.
        heal_runner = {
            "name": HEAL_AGENT_NAME,
            "title": "Context Heal Runner",
            "status": "inactive",
            "scheduled": False,
            "description": "re-researches one fixture (dispatched by the analysis<->fixture heal)",
            "context-agent": {"fixture_id": "$.get('fixture_id')"},
            "workflows": [
                {
                    "name": ANALYSIS_HEAL_WORKFLOW,
                    "description": "per-fixture research regeneration",
                    "inputs": {"fixture_id": "$.get('fixture_id')"},
                    "outputs": {"workflow-status": "$.get('workflow-status', 'executed')"},
                }
            ],
        }
        defs.append(("agent", heal_runner))
    return defs


def _run_once():
    print("\nRunning context-verify (all edges, async) ...")
    _req(
        "POST",
        "agent/executor/context-verify-runner",
        {"context-agent": {"limit": 200}, "agent-config": {"delay": True}},
    )
    seen = {}
    waited = 0
    while waited < 150 and len(seen) < 3:
        time.sleep(7)
        waited += 7
        d = _req(
            "POST",
            "document/search",
            {
                "filters": {"name": "context_graph_health"},
                "sorters": ["created", -1],
                "page_size": 8,
            },
        ).get("data", [])
        for doc in d:
            v = doc.get("value") or {}
            edge = (v.get("health") or {}).get("edge")
            if edge and edge not in seen:
                seen[edge] = v
    if not seen:
        print("  (no health docs yet — re-run, or check the pod)")
        return
    print("\n=== Context Graph — edge health (saved in the pod) ===")
    for edge, v in seen.items():
        h = v.get("health") or {}
        extra = ""
        if "recovered_by_semantic" in v:
            extra = f"  recovered by semantic: {v.get('recovered_by_semantic')} | orphans: {v.get('orphans')}"
        print(f"\n  edge       : {edge}")
        print(
            f"  health     : {json.dumps({k: h[k] for k in h if k != 'edge'}, ensure_ascii=False)}"
        )
        if extra:
            print(extra)
        print(f"  assessment : {v.get('assessment', '')}")
        bl = v.get("belief") or {}
        if bl.get("incident"):
            print(f"  investigator: {bl.get('explain', '')}")
            print(
                f"  decision   : action={bl.get('action')} escalate={bl.get('escalate')} "
                f"{bl.get('escalate_reason') or ''}"
            )
            if v.get("investigation"):
                print(f"  narrative  : {v.get('investigation')}")
    # self-heal: the persisted recovered links feeding the graph
    hl = _req(
        "POST",
        "document/search",
        {"filters": {"name": "context_graph_links"}, "sorters": ["created", -1], "page_size": 1},
    ).get("data", [])
    if hl:
        hv = hl[0].get("value") or {}
        links = hv.get("links") or []
        print(
            f"\n  >> self-heal: {hv.get('healed_count', len(links))} links persisted to context_graph_links "
            f"({hv.get('orphan_count', 0)} orphans)"
        )
        for lk in links[:3]:
            print(
                f"       healed: {lk.get('bwin_fixture_id')} -> {lk.get('sport_event_id')}  ({lk.get('market')} -> {lk.get('fixture')})"
            )


def _replay():
    """Read-only: what the investigator would have said at each past scan of THIS pod's
    analysis<->fixture trail. Runs belief.py locally over the persisted history -- the same
    function the connector runs -- so the POC is demonstrable on any pod with history."""
    import importlib.util
    from email.utils import parsedate_to_datetime

    spec = importlib.util.spec_from_file_location("kit_belief", os.path.join(KIT_DIR, "belief.py"))
    belief = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(belief)
    edge = "analysis<->fixture"
    docs = []
    for page in range(1, 7):
        d = (
            _req(
                "POST",
                "document/search",
                {
                    "filters": {"name": "context_graph_health"},
                    "sorters": ["created", -1],
                    "page": page,
                    "page_size": 100,
                },
            ).get("data", [])
            or []
        )
        docs += [x for x in d if ((x.get("value") or {}).get("health") or {}).get("edge") == edge]
        if len(d) < 100:
            break

    def _created(x):
        try:
            return parsedate_to_datetime(x.get("created")).timestamp()
        except Exception:
            return 0.0

    docs.sort(key=_created)
    heal_configured = bool(ANALYSIS_HEAL_WORKFLOW) or any(
        ((x.get("value") or {}).get("healed") or {}).get("heal_count") for x in docs
    )
    beliefs = belief.replay([x.get("value") or {} for x in docs], edge, heal_configured, 3)
    print(
        f"\n=== Investigator replay -- {edge} -- {len(docs)} scan(s) on {BASE} "
        f"(heal_configured={heal_configured}) ==="
    )
    print(
        f"{'created (UTC)':20} {'broken':>6} {'heal':>4} {'stuck':>5}  {'most likely cause':28} {'p':>5}  "
        f"{'action':10} esc  evidence"
    )
    for x, bl in zip(docs, beliefs):
        v = x.get("value") or {}
        h = v.get("health") or {}
        hc = (v.get("healed") or {}).get("heal_count") or 0
        when = str(x.get("created") or "")[5:25]
        if not bl.get("incident"):
            print(f"{when:20} {h.get('broken_edges', 0):>6} {hc:>4} {'-':>5}  {'(clean)':28}")
            continue
        ev = (
            ",".join(e.split(" (", 1)[0].split("=", 1)[-1] for e in bl.get("evidence") or [])
            or "priors"
        )
        print(
            f"{when:20} {bl['broken']:>6} {hc:>4} {bl['stuck_rounds']:>5}  {bl.get('top', '?'):28} "
            f"{bl.get('top_p', 0):>5.2f}  {bl['action']:10} {'YES' if bl['escalate'] else 'no ':4} {ev}"
        )
    esc = [(x, bl) for x, bl in zip(docs, beliefs) if bl.get("escalate")]
    if esc:
        x, bl = esc[0]
        print(
            f"\n  first escalation would have been at {str(x.get('created'))[5:25]}: {bl.get('escalate_reason')}"
        )
    if beliefs and beliefs[-1].get("incident"):
        print(f"\n  latest: {beliefs[-1].get('explain')}")
    elif docs:
        print("\n  latest scan is clean -- no open incident on this edge.")


def main():
    if not BASE or not TOKEN:
        sys.exit("Set CLIENT_API_URL and API_TOKEN environment variables.")
    if "--replay" in sys.argv:
        _replay()
        return
    if "--scan" in sys.argv:
        # one more audit round on an already-provisioned pod (no re-provisioning): the way to
        # watch the investigator update its belief scan after scan (heal rounds in between).
        _run_once()
        return
    defs = definitions()
    if "--teardown" in sys.argv:
        print(f"Tearing down context-verify on {BASE} ...")
        for kind, body in reversed(defs):
            _delete_by_name(kind, body["name"])
            print(f"  removed {kind}/{body['name']}")
        return
    print(f"Provisioning context-verify on {BASE} (model={MODEL}) ...")
    ok = all(_create(kind, body) for kind, body in defs)
    print("\nDone." if ok else "\nDone with errors — check output above.")
    if "--run" in sys.argv:
        _run_once()
    else:
        print("Run it:  python3 context-verify.py --run   (or trigger context-verify-runner)")


if __name__ == "__main__":
    main()
