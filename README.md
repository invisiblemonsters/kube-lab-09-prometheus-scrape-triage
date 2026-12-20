# Kubernetes Lab 09: Prometheus Scrape Triage

A Service can route traffic correctly and still produce no metrics. Given a Service manifest and a saved Prometheus target response, this CLI distinguishes a fresh scrape failure, discovered targets dropped before scraping, and a snapshot that cannot establish health.

[Lab 08](https://github.com/invisiblemonsters/kube-lab-08-pdb-status-triage) checked whether PDB status had caught up to the resource generation before interpreting its eviction allowance. Here the same principle applies to monitoring: an old `up` value is not evidence of a successful recent scrape. Lab 01 checked Service port wiring; this lab checks what the monitoring system actually observed.

## Try it offline

Python 3.11+; no dependencies or network access. From the repo root:

```sh
python triage_scrapes.py examples/service.json examples/healthy.json --at 2025-01-15T12:00:00Z
```

This reports `healthy`. Swap in `examples/failed.json` for a recent HTTP scrape error or `examples/dropped.json` for a target seen in discovery but missing from the active list. Use the supplied `--at` for these fixed-time examples; it defaults to now for recent snapshots. Set `--max-age-seconds` (default 120) for your scrape cadence and reasonable scheduling delay. Scrape ages from zero through the limit are fresh, at microsecond precision.

Use saved JSON from `/api/v1/targets?state=any` and a `v1` Service JSON object with explicit `metadata.namespace` (including `default` if applicable) and `metadata.name`. Matching uses both Kubernetes identity fields in `discoveredLabels`, not the mutable post-relabel `labels`. Output indexes refer to the original `data.activeTargets` and `data.droppedTargets` arrays. The report does not copy scrape URLs or error bodies; inspect the referenced input entry for details.

| Exit | Verdict | Meaning |
| --- | --- | --- |
| 0 | `healthy` | At least one active match; all matching active targets report a fresh `up`. |
| 1 | `scrape-failed` | At least one matching active target reports a fresh `down`, even if others look healthy or uncertain. |
| 1 | `dropped-only` | No active matches, but at least one matching dropped target was retained in the response. |
| 2 | Input error | Invalid input, schema shape, or arguments. |
| 3 | `unconfirmed-scrapes` | Active matches exist, but at least one result is stale, from the future, missing, or unknown, with no fresh `down`. |
| 3 | `no-matching-targets` | Neither array contains a match. This does not prove discovery failed. |

## Tests

```sh
python -m unittest discover -s tests -v
```

Tests use synthetic manifests and saved-format responses. They never contact Kubernetes or Prometheus.

## Limitations

This is a snapshot diagnostic, not a live probe, an endpoint coverage audit, or a monitor config linter. It groups all matches across ports and scrape pools and does not deduplicate them. A healthy result says nothing about dropped targets, missing replicas, application readiness, or ingestion after scraping. Discovery roles without both Service labels are out of scope. Prometheus may limit dropped-target retention; an active-only response can look like a full response with no drops, so obtain an unfiltered snapshot. See the [Prometheus targets API](https://prometheus.io/docs/prometheus/latest/querying/api/#targets).

MIT licensed.
