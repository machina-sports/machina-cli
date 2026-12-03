# org

Manage the organizations you belong to and set the default used by every other command.

## Usage

```bash
machina org list                       # list organizations
machina org list --limit 5             # paginate (5 per page)
machina org list --page 2              # page 2
machina org list --json                # output as JSON
machina org create <name>              # create an organization
machina org use <org-id>               # set the default organization
machina org usage                      # LLM token consumption (last 30d)
machina org usage --days 7 --top 5     # rolling window + top-5 agents
machina org usage --org "$ORG_ID" --month 2026-06 --json  # one UTC calendar month
machina org usage --org "$ORG_ID" --last-month --json    # previous UTC calendar month
```

## Subcommands

| Command | Description |
|---------|-------------|
| `org list` | List organizations you belong to |
| `org create <name>` | Create a new organization |
| `org use <org-id>` | Set the default organization (writes `default_organization_id` to config) |
| `org usage` | Report LLM token consumption from the organization's usage ledger |

`list` supports the global `--limit`, `--page`, and `--json` flags — see [Configuration → Global flags](/guide/configuration#global-flags).

## usage — token consumption

`machina org usage` answers **"how many LLM tokens did this organization consume in this window?"**

It reads the organization's **central usage ledger** (`source: "organization_ledger"`), the same record the Studio usage view uses. It does **not** scan projects one by one. The data comes from two calls:

1. **Headline and by-day (exact).** The server computes the input/output token totals, the metered call count, and the daily series over the full window. If this call fails or times out, the command exits `1` with an error. It never prints a partial headline.
2. **By-project and by-agent breakdown (best effort).** These are built from the individual ledger rows in a second call. If that call fails or times out (most likely on a very large organization), the command still **exits `0`** with exact totals and by-day, but sets `breakdown_available: false` and leaves `by_project` and `by_agent` empty.

| Flag | Purpose | Default |
|------|---------|---------|
| `--org`, `-o` | Organization ID | selected org |
| `--project`, `-p` | Use one project's ledger instead of the whole organization | whole org |
| `--days`, `-d` | Rolling window: today (UTC) minus N days, through today | `30` |
| `--month`, `-m` | One full calendar month, `YYYY-MM`. Overrides `--days` | — |
| `--last-month` | The previous full calendar month. Overrides `--days` | — |
| `--top` | How many agents the console table shows (JSON always includes every agent) | `10` |
| `--json`, `-j` | Machine-readable output (see [JSON output](#json-output)) | — |

If you pass both, `--month` wins over `--last-month`. Calendar months run in **UTC** and include both ends: 00:00:00 on day 1 through 23:59:59 on the last day. `--last-month` means the month before the current UTC date. A badly formed `--month` (for example `2026-13`) exits `1`.

Ledger rows that have no agent name, such as non-LLM metered API calls, show up under `(unnamed)` in `by_agent`. Rows with no project show up under `(no project)` in `by_project`. They are never dropped, and never added to a real project.

### Monthly reporting

Before pulling monthly usage for billing, set `ORG_ID` to the billing organization's ID:

```bash
machina auth whoami --json                                   # 1. confirm the identity in use
machina org usage --org "$ORG_ID" --month 2026-06 --json    # 2. explicit org + explicit month
```

1. **Check who you are signed in as.** Run `machina auth whoami --json` and check `authenticated` and `auth_method`. Usage is read with whatever credential is active, so make sure it's the one you meant to use.
2. **Pass the organization and the month explicitly.** Don't rely on the selected default org. Pass `--org`, then check that `organization_id` in the output matches it. Use `--month YYYY-MM`, or `--last-month` for "the month that just ended", and check that `window.from` and `window.to` are the UTC month bounds you expected.
3. **Use exact token totals.** `totals.prompt` (input), `totals.completion` (output) and `totals.total` (`prompt + completion`) are integer token counts from the ledger. Use them as they are; don't round them or recompute them from `by_day`.
4. **Don't treat exit `0` as proof that everything is there.** Check `breakdown_available`. If it's `false`, the totals are still exact, but no per-project or per-agent figure is known. Empty `by_project` and `by_agent` mean "unknown", not "zero".
5. **Reconcile the breakdown before splitting usage by project.** Add up `by_project[*].total`. The sum must equal `totals.total`. If it doesn't, don't use the breakdown. If `by_project["(no project)"]` has a nonzero total, that usage can't be assigned to a project from this output. Reject or escalate the per-project split; don't spread that usage across projects or quietly drop it.

::: warning Usage is not an invoice
`org usage` reports **metered token consumption** from the ledger. It doesn't apply prices, plans, credits or adjustments, and it doesn't show whether an invoice has been issued or paid. Use it as input to reconciliation. It's not a statement of what was billed.
:::

### JSON output

```json
{
  "organization_id": "<org-id>",
  "project_id": null,
  "source": "organization_ledger",
  "window": { "from": "2026-06-01", "to": "2026-06-30", "label": "June 2026", "days": 30 },
  "totals": { "prompt": 7200, "completion": 240, "total": 7440, "count": 5 },
  "by_project": { "<project name>": { "prompt": 7200, "completion": 240, "total": 7440, "count": 5 } },
  "by_agent": { "<agent name>": { "prompt": 7200, "completion": 240, "total": 7440, "count": 5 } },
  "by_day": { "2026-06-28": { "total": 7440, "count": 5 } },
  "breakdown_available": true,
  "incomplete": false,
  "projects_errored": [],
  "projects_skipped": [],
  "projects_truncated": []
}
```

- `totals.count` is the number of metered ledger calls in the window.
- `window.from` and `window.to` are the authoritative bounds. `window.label` is for display only. `window.days` repeats the `--days` value even when you use `--month` or `--last-month`, so ignore it for calendar months.
- `by_project` keys are project names when the name can be resolved, and the raw project ID when it can't.
- `incomplete`, `projects_errored`, `projects_skipped` and `projects_truncated` are left over from the old per-project scan and are kept so existing parsers don't break. They are always `false` or empty now. Check `breakdown_available`, then reconcile the project totals before using the breakdown.
