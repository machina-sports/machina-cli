# Replaying schedule incidents

Use trusted sibling checkouts of machina-cli, sports-skills, sportsclaw, sportsclaw-machina,
sportsclaw-ios and machina-sports-intelligence. Install their development dependencies
and Swift first. Run from the sibling directory. Use --env-root DIR if Python virtual
environments live under DIR/repository instead of repository/.venv.

```sh
machina verify repair --matrix --output rehearsal
machina verify repair --incidents rehearsal/after.json --check --output followup
```

The synthetic matrix follows the sports-skills registries. Dynamic competitions take
the exact league key from the capture. The matrix includes named cricket and volleyball
competitions and representative open circuits. It makes no claim about venue availability.

To capture one supported scheduled listing, run this in sports-skills with its virtual
environment active. Keep restricted captures local.

```sh
umask 077
PYTHONPATH=src python -m scripts.repair_event --url "$EVENT_URL" > ../cases.json
cd ..
machina verify repair --incidents cases.json --output candidate
```

Each case contains a trusted `source` and the disputed `observed` projections.
An empty observed object requests a baseline. For an incident, populate the relevant
mapping, provider, answer, bridge, ios and timeline fields using the shape in
rehearsal/after.json. Missing projections count as changes. Never copy identities
from a disputed answer into the source. A venue capture verifies a venue-native
binding only. For ESPN, supply a separate provider scoreboard with league and
provider_namespace, a comparison with the venue contract, independently verified
entrant_ids in ESPN's namespace and observed_at. Ambiguous or conflicting inputs
hold the batch. Split captures to isolate failures.

Optional recording data requires the same canonical event ID, a clip ID,
duration_ms, ordered anchors with elapsed_ms and video_ms, and actions with
action_id and elapsed_ms. Use an independently synchronized continuous recording.
A missing recording leaves video unavailable and blocks any submitted timeline.
The rehearsal uses simulated marks. Scheduled time alone provides no video offset.

Review before.json, after.json, report.json and steps.log. A second projection
must be stable before after.json is written. With --check, changes exit 1.
Invalid evidence or failed tools exit 2. Replay writes local candidates only.
It never edits provider records, publishes answers, routes commercial feed cards,
modifies footage or deploys changes.

## Live observations

Run `machina verify repair --live-matrix --output live-rehearsal` for the same
competition registry with synthetic in-progress facts. For ESPN team scoreboards,
capture a current slate from sports-skills, then review the projected answers.

```sh
umask 077
PYTHONPATH=src python -m scripts.live_facts cbb > ../games.json
cd ..
machina verify repair --incidents games.json --output live-results
machina verify repair --incidents live-results/after.json --check --output live-followup
```

For a correction, pair a newer source with the prior observed object for that event.
The exact input shape is in live-rehearsal/before.json. Use a trusted scoreboard, a
target with provider namespace, sport, league, event ID and entrant IDs, and
timezone-aware observed_at and as_of timestamps. The replay accepts captures up to
120 seconds old at the incident time. It can replay historical incidents. The
timestamp records observation time, with no guarantee about upstream feed latency.

Supply a live status and status_detail or an ESPN in-progress status with shortDetail.
Every entrant needs a stable ID and name. Teams require explicit home and away roles.
Supply score for each entrant, including explicit zeros, cricket runs/wickets,
tennis score strings or signed golf scores. Racing and athletics use position.
MMA uses stage only. For other providers normalize into this shape before replay.
An unsupported reading holds the batch. A live recording requires exactly one
independently synchronized action stamped with the same observed_at. Answers are
timestamped snapshots. The tool neither predicts results nor edits production feeds.

## Non-ESPN live verification

Run from the trusted sibling workspace with network access. The command reads
public scoreboards and builds the local clients. Keep evidence private.

```sh
machina verify repair --providers --output today
machina verify repair --incidents today/after.json --check --output replay
```

The first command queries NCAA division I men's basketball and FBS, NBA and G League
CDNs, MLB Stats, NHL scores, OpenF1, the Polymarket sports catalog and live
events, and Kalshi cricket and soccer milestones. Venue adapters read scores
and identities only. The soccer adapter joins participant IDs to contract names.
Prices, odds and contract outcomes never establish scores. The sweep keeps
different sources separate even when they cover the same game.

Read providers.json for source acceptance and failures. Registered entries follow
the sports-skills competition matrix. Dynamic series appear separately. An
observed row has accepted at least one capture. A no_verified_observation row
can mean inactivity, an incomplete response, stale data or an outage. A
capture_required row has no matching automatic provider in this run. See issues
for failures. A successful run requires at least one accepted case and a stable
end-to-end replay. Only report.json confirms that replay succeeded.

Snapshots use provider update timestamps where available and local receipt time
otherwise. Venue updates can lag gameplay or concern listing metadata. These
timestamps do not establish the exact time of a play. The second command replays
the same evidence without requesting new games.

For a competition without public live coverage, pass --providers --sources FILE.
Use a JSON array of trusted, normalized source objects as described above,
without the surrounding observed object. The target must use a distinct
sports-skills/provider namespace. The sweep checks freshness against both the
capture and the current time. ESPN and fixture namespaces are excluded.
Only use feeds you are authorized to read. Private snapshots and synthetic runs
should never be represented as independently verified public coverage.
