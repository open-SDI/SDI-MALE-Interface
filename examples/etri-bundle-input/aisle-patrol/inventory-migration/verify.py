"""Verify one controlled Kubernetes evacuation from saved receipts only."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path


def read(directory, name):
    return json.loads((directory / name).read_text())


def pod_identity(pod):
    return all(isinstance(pod[k], str) and bool(pod[k]) for k in ("name", "uid", "node")) and pod["ready"] is True


def service_targets(snapshot):
    targets = []
    for item in snapshot["items"]:
        if item["metadata"]["labels"].get("kubernetes.io/service-name") != "inventory-reader":
            raise ValueError("unexpected service in inventory EndpointSlice snapshot")
        for ep in item.get("endpoints", []):
            ref = ep.get("targetRef", {})
            targets.append({"name": ref.get("name"), "uid": ref.get("uid"), "kind": ref.get("kind"),
                            "node": ep.get("nodeName"), "ready": ep.get("conditions", {}).get("ready"),
                            "addresses": ep.get("addresses", [])})
    return targets


def routes_only_to(targets, pod):
    active = [t for t in targets if t["ready"] is True]
    return bool(active) and all(t["kind"] == "Pod" and t["uid"] == pod["uid"]
                                and t["name"] == pod["name"] and t["addresses"] for t in active)


def valid_reply(row):
    return row["status"] == 200 and row.get("error") is None and isinstance(row["body"], dict)


def validated_sample(row):
    seq = row["seq"]
    if row["status"] != 200 or row.get("error") is not None or not row.get("pod") or row["correct"] is not True:
        return False
    if row["role"] == "clearance":
        cm, advisory = ((25, "HOLD"), (80, "CLEAR"))[seq % 2]
        return row["distance_cm"] == cm and row["advisory"] == advisory
    return isinstance(row["records"], list)


def elapsed(a, b):
    return round(b - a, 4)


def stream_metrics(rows, role, old, new, start, end):
    rows = sorted((x for x in rows if x["role"] == role), key=lambda x: x["seq"])
    for x in rows:
        if not all(math.isfinite(x[t]) for t in ("start_epoch", "end_epoch")) or x["end_epoch"] < x["start_epoch"]:
            raise ValueError(f"invalid {role} timestamps")
    ok = [x for x in rows if validated_sample(x)]
    windows = {"before": [x for x in rows if x["end_epoch"] < start],
               "transition": [x for x in rows if x["end_epoch"] >= start and x["start_epoch"] <= end],
               "after": [x for x in rows if x["start_epoch"] > end]}
    counts = {}
    for key, sample in windows.items():
        good = [x for x in sample if validated_sample(x)]
        counts[key] = {"samples": len(sample), "correct": len(good),
                       "errors": dict(Counter(x.get("error") or f"invalid reply HTTP {x['status']}"
                                              for x in sample if not validated_sample(x))),
                       "httpStatus": dict(Counter(str(x["status"]) for x in sample))}
    before = [x for x in ok if x["end_epoch"] < start and x["pod"] == old]
    after = [x for x in ok if x["start_epoch"] > end and x["pod"] == new]
    middle = [x for x in ok if start <= x["start_epoch"] <= x["end_epoch"] <= end and x["pod"] == old]
    result = {"windows": counts, "sampleCount": len(rows), "correctCount": len(ok),
              "respondingPods": dict(Counter(x["pod"] for x in ok)),
              "maxCorrectCompletionIntervalSeconds": max((elapsed(a["end_epoch"], b["end_epoch"])
                                                           for a, b in zip(ok, ok[1:])), default=None)}
    checks = {f"{role}SequenceComplete": bool(rows) and [x["seq"] for x in rows] == list(range(len(rows))),
              f"{role}PreAndPostVerified": bool(before and after),
              f"{role}CorrectRepliesFromExpectedPods": all(x["pod"] in (old, new) for x in ok)}
    if role == "clearance":
        checks["clearanceObservedDuringTransition"] = bool(middle)
    else:
        first_new = next((x for x in ok if x["pod"] == new and x["start_epoch"] >= start), None)
        if first_new:
            last_old = next((x for x in reversed(ok)
                             if x["pod"] == old and x["end_epoch"] <= first_new["start_epoch"]), None)
            checks["inventoryOrderedCutover"] = bool(last_old) and all(
                x["pod"] == new for x in ok if x["seq"] >= first_new["seq"])
            result["newPodFirstCorrectCompletionSecondsFromEviction"] = elapsed(start, first_new["end_epoch"])
            result["oldLastToNewFirstCorrectCompletionSeconds"] = (
                elapsed(last_old["end_epoch"], first_new["end_epoch"]) if last_old else None)
        else:
            checks["inventoryOrderedCutover"] = False
    return result, checks


def verify(directory):
    before = read(directory, "before.json")
    after = read(directory, "after.json")
    ops = read(directory, "operations.json")
    start, ack, end = (ops[k] for k in ("evictionStart", "evictionAck", "postReadyEnd"))
    if not all(math.isfinite(x) for x in (start, ack, end)) or not start <= ack <= end or not ops["runId"]:
        raise ValueError("invalid operation timestamps or run ID")
    inv0, inv1 = before["inventory"], after["inventory"]
    hc0, hc1 = before["clearance"], after["clearance"]
    ep0, ep1 = (service_targets(read(directory, f"endpoints-{k}.json")) for k in ("before", "after"))
    checks = {"readySnapshots": all(pod_identity(p) for p in (inv0, inv1, hc0, hc1)),
              "inventoryMovedNodes": inv0["node"] != inv1["node"],
              "inventoryPodReplaced": inv0["uid"] != inv1["uid"] and inv0["name"] != inv1["name"],
              "clearancePodStayed": all(hc0[k] == hc1[k] for k in ("name", "node", "uid")),
              "serviceIpStable": bool(before["serviceIP"]) and before["serviceIP"] == after["serviceIP"],
              "endpointsBefore": routes_only_to(ep0, inv0), "endpointsAfter": routes_only_to(ep1, inv1),
              "inventoryDeploymentGenerationUnchanged": before["inventoryGeneration"] == after["inventoryGeneration"]}
    tags = [read(directory, f"tag-{k}.json") for k in ("before", "after")]
    journals = [read(directory, f"journal-{k}.json") for k in ("before", "after-move", "after-new-tag")]
    for doc, pod in zip(tags + journals, [inv0, inv1, inv0, inv1, inv1]):
        if not valid_reply(doc) or doc["body"].get("pod") != pod["name"]:
            raise ValueError("tag or journal reply missing or attributed to unexpected Pod")
    sent = [[t["body"]["seq"], t["body"]["tag"]] for t in tags]
    pre, moved, final = [j["body"]["records"] for j in journals]
    if not all(isinstance(x, list) for x in (pre, moved, final)):
        raise ValueError("invalid journal")
    checks["earlierTagRecordedBeforeMove"] = sent[0] in pre
    checks["newTagRecordedAfterMove"] = sent[1] in final and sent[1] not in moved and sent[0][0] != sent[1][0]
    rows = [json.loads(x) for x in (directory / "stream.jsonl").read_text().splitlines() if x.strip()]
    if any(x["role"] not in ("clearance", "inventory") for x in rows):
        raise ValueError("invalid role")
    summary = {"runId": ops["runId"], "checks": checks,
               "scope": "Kubernetes Pod replacement across two nodes; sampled Service reachability. Runtime deadline guarantees, KETI scheduling decisions and exact outage duration are outside this measurement.",
               "before": before, "after": after, "endpointTargets": {"before": ep0, "after": ep1},
               "durationsSeconds": {"evictionAck": elapsed(start, ack), "throughPostReadyEvidence": elapsed(start, end)},
               "journal": {"preMoveRecords": pre, "onNewPodBeforeWrite": moved, "onNewPodAfterWrite": final,
                           "earlierTagVisibleOnNewPod": sent[0] in moved, "preservedRecords": [r for r in pre if r in moved]},
               "streams": {}}
    for role in ("clearance", "inventory"):
        metrics, status = stream_metrics(rows, role, before[role]["name"], after[role]["name"], start, end)
        summary["streams"][role] = metrics
        checks.update(status)
    summary["result"] = "pass" if all(checks.values()) else "fail"
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("evidence_dir", type=Path)
    directory = cli.parse_args().evidence_dir
    try:
        summary = verify(directory)
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        summary = {"result": "invalid", "error": str(exc)}
    (directory / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(summary["result"])
    raise SystemExit(0 if summary["result"] == "pass" else 1)
