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
