# Local verification

In any participating repository with its development dependencies installed, run
`./scripts/verify-sdlc`. Python uses the active environment. Browser checks
need Chromium (set `CHROMIUM_PATH` to its executable), and replay needs FFmpeg
and ffprobe. Local servers need loopback access.

The iOS checkout needs macOS, Xcode and XcodeGen. It executes the Swift
follow-list cases and builds the app and tests for a generic simulator.
Set `IOS_TEST_DESTINATION='platform=iOS Simulator,name=iPhone 17'` to run
XCTest on an installed simulator instead.

For a workspace of trusted sibling checkouts, run from machina-cli:

```sh
python3 scripts/verify_workspace.py --task local-smoke --report ../checks.jsonl
```

This executes each checkout's code with your permissions. Use a clean test
environment without production credentials. The default root is the parent of
machina-cli. Virtual environments default to each repo's .venv, or use
`--env-root DIR` for DIR/repository-name/bin/python3. Use `--only sports-skills
sportsclaw sportsclaw-machina` for a subset. Contracts compare the selected copies whenever
at least two participants are included. A missing fixture, divergent bytes or failed command fails the run.
The suppression count includes comments and test strings. It is an inventory.

## Replaying a reported failure

Give the case a short anonymized ID. Add a minimized fixture and a failing
assertion to a suite selected by the local command. Run with `--task CASE
--attempt 1` and the affected repositories. Fix the source, rerun with
`--attempt 2` against the same report, and attach both receipts and the relevant
test artifact. Keep the fixture in that suite. If the same failure recurs, check
whether the API can make it impossible. Check the release signal for the same
case before closing the incident.

Each JSONL row records commit and dirty state, verification seconds, exit status
and contract hashes. Use unique task IDs per change. Count first-attempt passes
among attempt 1 rows for a fixed scope. Supply observed session totals with
`--agent-seconds`, `--cost-usd`, `--regressions` and `--interventions`. Missing
values are unknown. Never infer model time or cost from test duration.

## Paired mechanical controls

With the CLI development environment active, run
`python3 scripts/paired_checks.py ../controls.jsonl` from a trusted checkout.
Each pair uses fresh archives of the same commit and alternates which variant
runs first. The three controls cover non-interactive JSON, rejection of an
invalid renderer prop, and replay order and narration. Factory uses its already
installed TypeScript dependencies. This checks that mechanical enforcement
survives a missing reminder. It cannot measure how a model reads instructions
or justify deleting guidance on its own.

## Local live NBA journey

Run from the trusted sibling workspace with this CLI installed, Node builds
installed in both SportsClaw repos and a Mac with XcodeGen and an iPhone 17
simulator runtime. Install Templates requirements-iptc-validator.txt, Sports
Skills and their dependencies in each .venv or pass --env-root as above.
The workspace video gate also needs numpy and opencv-python-headless.

```sh
machina verify journey live-sports --sport nba
```

The dated directory under evidence contains private prototype data. Keep it
local. The command selects an in-progress game when available, otherwise
the first game on today's Eastern slate. An empty day fails explicitly.
Market discovery is league-wide, independent of the selected matchup.
Templates regenerates the envelope and verifies production refusal. The
SportsClaw deterministic answer and the authenticated local bridge use
the same normalized ESPN read. No model, hosted customer or production
feed is contacted. A disposable simulator opens the debug card directly.
Inspect ios.png against the report. The receipt verifies card identity,
not pixels. Use a fresh --output directory for every attempt.

## Publishing a local GitHub status

From a trusted machina-cli checkout, review the exact PR commit first. Use a clean,
isolated sibling checkout named after the target repository with its current base
already included. Run the command with a full commit hash and a GitHub CLI
keychain login on a machine without production credentials.

```sh
python3 -m scripts.verify_github ../sports-skills 373 "$REVIEWED_SHA" --env-root ../env
```

This runs the checkout's scripts/verify-sdlc with your permissions. Only use
trusted code. The command refuses fork PRs, drafts, dirty trees and stale heads,
then rechecks the head and base before reporting success. The operator's GitHub
account posts machina/local-verify-sdlc. Verify the status author and base before
relying on it. This status covers the local gate only. Release checks, approvals
and required GitHub Actions checks remain separate.

## Commerce and editorial rehearsal

Install the CLI from this checkout, or run `PYTHONPATH=src python3 -m machina_cli.commerce`
with the same arguments. These commands do not purchase, trade, or handle wallet keys.

```sh
verify-commerce replay --report /tmp/replay.json
verify-commerce reconcile --evidence tests/fixtures/commerce-receipt.json
verify-commerce discover --report /tmp/discovery.json
verify-commerce canary
```

Exit 0 means the selected check passed, 1 means a failed invariant or invalid input,
and 2 means blocked or missing evidence. Every report marks the paid stage as not run.
The canary is deliberately disabled and makes no network request. A separately reviewed
buyer transport and explicit spend approval are required before any live payment.

- Replay uses the Client API contract fixture
  `docs/contracts/sports-markets/v1/examples/market-link-snapshot-billable-partial.json`.
  It binds a simulated single-use grant, reopens the journal after a simulated interruption,
  flags settlement without delivery, and matches the delivered artifact by digest.
- Reconcile checks consistency of one redacted operator-supplied evidence bundle.
  Use opaque identifiers, UTC epoch seconds and integer millionths of USD. The binding
  is SHA-256 over compact, sorted JSON of the grant. Copy the same binding to each event.
  The cost field is optional and must include all direct costs. This command cannot
  authenticate a receipt or prove a buyer paid. Never supply raw payment credentials.
- Discover uses anonymous GETs only. The storefront manifest and four session-specific
  service schemas are compared against the reviewed pay-as-you-go catalog. Seller discovery
  is a separate GET. A UCL scope discrepancy blocks readiness. Schema hashes refer to the
  observed bytes after JSON normalization and may vary with session URLs. Do not refresh
  expectations from unreviewed live values. Do not run discovery on the five-minute monitor.

Run `scripts/verify-editorial` with trusted sibling sports-skills and machina-templates
checkouts. Set SKILLS_PYTHON and TEMPLATES_PYTHON to their absolute development
interpreter paths. The script verifies fixture parity and exercises two synthetic finals
through a persistent editor review, including a refused stale export. No publishing occurs.
