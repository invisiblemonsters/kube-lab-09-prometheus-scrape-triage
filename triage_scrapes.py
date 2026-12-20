"""Classify a Kubernetes Service's scrapes from a saved Prometheus target response."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys


NAMESPACE = "__meta_kubernetes_namespace"
SERVICE = "__meta_kubernetes_service_name"
RFC3339 = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})")
EXIT_CODES = {"healthy": 0, "scrape-failed": 1, "dropped-only": 1,
              "unconfirmed-scrapes": 3, "no-matching-targets": 3}
NEXT_CHECK = {
    "healthy": "Check expected endpoint coverage separately if needed.",
    "scrape-failed": "Inspect lastError for the listed active target indexes in the input.",
    "dropped-only": "Inspect target relabeling for the listed dropped target indexes.",
    "unconfirmed-scrapes": "Check scrape cadence and clock skew, then use a newer snapshot.",
    "no-matching-targets": "Check discovery scope, Service identity, and dropped-target retention.",
}


def timestamp(value):
    if not isinstance(value, str) or not RFC3339.fullmatch(value):
        raise ValueError("expected an RFC 3339 timestamp with a timezone")
    # fromisoformat accepts overflowing offset minutes; RFC 3339 does not.
    if not value.endswith("Z") and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
        raise ValueError("invalid timezone offset")
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def object_at(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def service_identity(manifest):
    service = object_at(manifest, "Service")
    if service.get("apiVersion") != "v1" or service.get("kind") != "Service":
        raise ValueError("expected one v1 Service manifest")
    meta = object_at(service.get("metadata"), "Service metadata")
    namespace, name = meta.get("namespace"), meta.get("name")
    if not all(isinstance(s, str) and s.strip() == s and s for s in (namespace, name)):
        raise ValueError("Service needs explicit metadata.namespace and metadata.name")
    return namespace, name


def matching_indexes(data, field, identity):
    targets = data.get(field)
    if not isinstance(targets, list):
        raise ValueError(f"data.{field} must be an array; use state=any")
    for index, entry in enumerate(targets):
        label = f"data.{field}[{index}]"
        target = object_at(entry, label)
        discovery = object_at(target.get("discoveredLabels"), f"{label}.discoveredLabels")
        if (discovery.get(NAMESPACE), discovery.get(SERVICE)) == identity:
            yield index, target


def scrape_state(target, now, max_age):
    value = target.get("lastScrape")
    if value in (None, "", "0001-01-01T00:00:00Z"):
        return "never-scraped"
    try:
        age = now - timestamp(value)
    except (ValueError, OverflowError):
        return "invalid-timestamp"
    if age < timedelta(0):
        return "future-timestamp"
    if age > max_age:
        return "stale"
    health = target.get("health")
    return health if health in ("up", "down") else "unknown-health"


def diagnose(manifest, response, *, now, max_age_seconds):
    identity = service_identity(manifest)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("comparison clock needs a timezone")
    now = now.astimezone(timezone.utc)
    if type(max_age_seconds) is not int or max_age_seconds <= 0:
        raise ValueError("max age must be a positive integer number of seconds")
    max_age = timedelta(seconds=max_age_seconds)
    response = object_at(response, "Prometheus response")
    if response.get("status") != "success":
        raise ValueError("expected a successful Prometheus targets response")
    data = object_at(response.get("data"), "response data")
    active = [{"index": index, "state": scrape_state(target, now, max_age)}
              for index, target in matching_indexes(data, "activeTargets", identity)]
    dropped = [index for index, _ in matching_indexes(data, "droppedTargets", identity)]
    states = {target["state"] for target in active}
    if "down" in states:
        verdict = "scrape-failed"
    elif states == {"up"}:
        verdict = "healthy"
    elif states:
        verdict = "unconfirmed-scrapes"
    else:
        verdict = "dropped-only" if dropped else "no-matching-targets"
    return {
        "service": "/".join(identity),
        "verdict": verdict,
        "evaluatedAt": now.isoformat(),
        "maxAgeSeconds": max_age_seconds,
        "active": active,
        "droppedIndexes": dropped,
        "nextCheck": NEXT_CHECK[verdict],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", type=Path, help="v1 Service JSON with an explicit namespace")
    parser.add_argument("targets", type=Path, help="saved Prometheus /api/v1/targets?state=any JSON")
    parser.add_argument("--at", help="RFC 3339 evaluation time (default: now)")
    parser.add_argument("--max-age-seconds", type=int, default=120, help="freshness limit (default: 120)")
    args = parser.parse_args(argv)
    try:
        now = timestamp(args.at) if args.at is not None else datetime.now(timezone.utc)
        with args.service.open(encoding="utf-8") as service, args.targets.open(encoding="utf-8") as targets:
            report = diagnose(json.load(service), json.load(targets), now=now,
                              max_age_seconds=args.max_age_seconds)
    except (OSError, ValueError, OverflowError) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return EXIT_CODES[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
