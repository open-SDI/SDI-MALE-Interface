"""Measure and verify journal continuity through the inventory frontend Service."""

import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
from typing import NamedTuple


# Repeated tag values are different scan events when their sequence IDs differ.
PRE = [(0, "rack-C"), (1, "rack-A"), (2, "rack-C"), (3, "rack-B"), (4, "rack-F")]
POST = [(5, "rack-A"), (6, "rack-E"), (7, "rack-D"), (8, "rack-A"), (9, "rack-G")]
SAME_KEY = PRE[1]


class Op(NamedTuple):
    name: str
    mode: str
    args: tuple = ()
    records: tuple = ()
    compatibility_file: str = ""


def journal(name, records, compatibility_file=""):
    return Op(name, "journal", records=tuple(records), compatibility_file=compatibility_file)


def writes(records, first_file):
    return [Op(f"write-{seq}", "tag", (str(seq), tag),
               compatibility_file=first_file if index == 0 else "")
            for index, (seq, tag) in enumerate(records)]


def plan(phase):
    if phase == "before":
        return [journal("empty", []), *writes(PRE, "tag-before"),
                journal("old-journal", PRE, "journal-before")]
    if phase == "after":
        seq, tag = SAME_KEY
        return [
            journal("new-journal-before-writes", PRE, "journal-after-move"),
            Op("retry-acknowledged-key", "tag", (str(seq), tag)),
            Op("reject-conflicting-key", "conflict", (str(seq), "conflicting-payload")),
            journal("no-change-after-retries", PRE), *writes(POST, "tag-after"),
            journal("final", PRE + POST, "journal-after-new-tag"),
        ]
    raise ValueError(f"unknown phase: {phase}")


def pod_name(pod):
    return pod["name"] if isinstance(pod, dict) else pod


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def checked_reply(event, op, run_id, pod):
    request = {"name": op.name, "mode": op.mode, "args": list(op.args), "runId": run_id}
    if event["request"] != request:
        raise ValueError(f"{op.name}: request or run ID mismatch")
    r = event["reply"]
    start, end = r["start_epoch"], r["end_epoch"]
    if not (math.isfinite(start) and math.isfinite(end) and end >= start):
        raise ValueError(f"{op.name}: invalid receipt times")
    status = 409 if op.mode == "conflict" else 200
    if r["status"] != status:
        raise ValueError(f"{op.name}: expected HTTP {status}, received {r['status']}")
    body = r["body"]
    if not isinstance(body, dict):
        raise ValueError(f"{op.name}: missing response body")
    if op.mode == "conflict":
        if body.get("pod", pod) != pod:
            raise ValueError(f"{op.name}: conflict from unexpected Pod")
        return
    if r.get("error") is not None or body.get("pod") != pod:
        raise ValueError(f"{op.name}: unsuccessful request or unexpected Pod")
    if op.mode == "tag":
        if type(body.get("seq")) is not int or (str(body["seq"]), body.get("tag")) != op.args:
            raise ValueError(f"{op.name}: acknowledgment differs from submitted event")
        return
    rows = body.get("records")
    if (not isinstance(rows, list)
            or any(not isinstance(row, list) or len(row) != 2
                   or type(row[0]) is not int or not isinstance(row[1], str) for row in rows)
            or [tuple(row) for row in rows] != list(op.records)):
        raise ValueError(f"{op.name}: journal differs from the exact ordered input: {rows!r}")


def record_phase(call, run_id, pod, out, phase):
    out = Path(out)
    pod = pod_name(pod)
    events = []
    for op in plan(phase):
        reply = call(op.mode, *op.args)
        request = dict(name=op.name, mode=op.mode, args=list(op.args), runId=run_id)
        event = dict(request=request, reply=reply)
        events.append(event)
        write_json(out / f"durability-{phase}.json", events)
        if op.compatibility_file:
            write_json(out / f"{op.compatibility_file}.json", reply)
        checked_reply(event, op, run_id, pod)
    return events


def before_move(call, run_id, old_pod, out):
    return record_phase(call, run_id, old_pod, out, "before")


def after_move(call, run_id, new_pod, out):
    return record_phase(call, run_id, new_pod, out, "after")


def negative_controls(events, run_id, pod):
    """Make four independent corrupted replies, keeping the original data intact."""
    final = events[-1]
    op = plan("after")[-1]
    expected = final["reply"]["body"]["records"]
    swapped = deepcopy(expected)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    conflicting = deepcopy(expected)
    conflicting[SAME_KEY[0]][1] = "conflicting-payload"
    rejected = {}
    for name, bad in (("missing", expected[1:]), ("duplicate", expected + [expected[-1]]),
                      ("swapped", swapped), ("overwritten", conflicting)):
        changed = deepcopy(final)
        changed["reply"]["body"]["records"] = bad
        try:
            checked_reply(changed, op, run_id, pod)
        except ValueError:
            rejected[name] = True
        else:
            raise ValueError(f"negative control accepted: {name}")
    return rejected


def verify_storage(first, last, old, new):
    keys = ("claim", "volume", "volumeName", "storageClass", "serviceIP")
    for key in keys:
        value = first[key]
        if not isinstance(value, str) or not value or last[key] != value:
            raise ValueError(f"changed or missing journal storage field: {key}")
    a, b = first["pod"], last["pod"]
    for key in ("uid", "name", "node"):
        if not isinstance(a[key], str) or not a[key] or a[key] != b[key]:
            raise ValueError(f"changed or missing journal Pod field: {key}")
    if a["ready"] is not True or b["ready"] is not True:
        raise ValueError("journal Pod must be Ready before and after the move")
    if a["node"] != old["node"] or a["node"] == new["node"] or a["uid"] in (old["uid"], new["uid"]):
        raise ValueError("journal must stay separate from both inventory Pods on the original node")
    return {**{key: first[key] for key in keys}, "podName": a["name"], "podUid": a["uid"],
            "node": a["node"], "stableBeforeAndAfter": True}


def verify_polled_journals(stream, writes, old, new):
    expected = [list(row) for row in PRE + POST]
    successes, lengths, responders = 0, [], set()
    previous_length = len(PRE)
    last_end = None
    for line in stream.splitlines():
        row = json.loads(line)
        if row["role"] != "inventory" or row["status"] != 200:
            continue
        start, end = row["start_epoch"], row["end_epoch"]
        if (not math.isfinite(start) or not math.isfinite(end) or end < start
                or (last_end is not None and start < last_end)):
            raise ValueError("inventory poll timestamps are inconsistent")
        last_end = end
        body = row["records"]
        if (row.get("error") is not None or row["correct"] is not True or row["pod"] not in (old, new)
                or not isinstance(body, list) or any(not isinstance(item, list) or len(item) != 2
                    or type(item[0]) is not int or not isinstance(item[1], str) for item in body)):
            raise ValueError("invalid HTTP 200 inventory journal observation")
        # A read may overlap a write whose commit occurs before the HTTP ACK.
        # Non-overlapping, already-acknowledged writes must always be visible.
        minimum = sum(reply["end_epoch"] <= start for reply in writes)
        maximum = sum(reply["start_epoch"] <= end for reply in writes)
        size = len(body)
        if (body != expected[:size] or size < previous_length or not minimum <= size <= maximum):
            raise ValueError(f"inventory poll {row['seq']} contains a stale or unexpected journal")
        if not lengths or size != previous_length:
            lengths.append(size)
        previous_length = size
        responders.add(row["pod"])
        successes += 1
    if responders != {old, new} or not lengths or lengths[0] != len(PRE) or lengths[-1] != len(expected):
        raise ValueError("stream lacks exact initial or final journal on the two inventory Pods")
    return {"successfulSamples": successes, "observedPrefixLengths": lengths,
            "allMonotonicOrderedPrefixes": True, "matchesAcknowledgedWriteWindows": True}


def verify(directory):
    directory = Path(directory)
    def read(name):
        return json.loads((directory / (name + ".json")).read_text())
    operations = read("operations")
    run_id = operations["runId"]
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("missing run ID")
    old, new = (read(k)["inventory"] for k in ("before", "after"))
    if old["uid"] == new["uid"] or old["node"] == new["node"] or old["name"] == new["name"]:
        raise ValueError("inventory replacement on a different node required")
    storage = verify_storage(read("storage-before"), read("storage-after"), old, new)
    last_end = None
    write_replies = []
    for phase, pod in (("before", old), ("after", new)):
        events = read("durability-" + phase)
        ops = plan(phase)
        if not isinstance(events, list) or len(events) != len(ops):
            raise ValueError(f"incomplete operation log: {phase}")
        for event, op in zip(events, ops):
            checked_reply(event, op, run_id, pod["name"])
            r = event["reply"]
            if op.name.startswith("write-"):
                write_replies.append(r)
            if last_end is not None and r["start_epoch"] < last_end:
                raise ValueError(f"{op.name}: observed operation order is inconsistent")
            last_end = r["end_epoch"]
            if phase == "before" and last_end > operations["evictionStart"]:
                raise ValueError(f"{op.name}: ended after eviction")
            if phase == "after" and r["start_epoch"] < operations["evictionStart"]:
                raise ValueError(f"{op.name}: started before eviction")
            if op.compatibility_file and r != read(op.compatibility_file):
                raise ValueError(f"{op.name}: compatibility receipt differs")
    final = events[-1]["reply"]["body"]["records"]
    controls = negative_controls(events, run_id, new["name"])
    stream = verify_polled_journals((directory / "stream.jsonl").read_text(), write_replies,
                                    old["name"], new["name"])
    return {
        "result": "pass", "runId": run_id, "oldPod": old["name"], "newPod": new["name"],
        "oldNode": old["node"], "newNode": new["node"], "preMoveCount": len(PRE),
        "postMoveCount": len(POST), "expectedRows": [list(r) for r in PRE + POST],
        "finalRows": final, "exactOrderedJournal": True, "missing": 0, "duplicates": 0,
        "identicalReplayHttp": 200, "conflictHttp": 409, "negativeControlsRejected": controls,
        "journalStorage": storage, "polledJournalContinuity": stream,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    d = parser.parse_args().directory
    try:
        result = verify(d)
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        result = {"result": "fail", "error": str(exc)}
    write_json(d / "durability-summary.json", result)
    print(json.dumps(result))
    raise SystemExit(0 if result["result"] == "pass" else 1)
