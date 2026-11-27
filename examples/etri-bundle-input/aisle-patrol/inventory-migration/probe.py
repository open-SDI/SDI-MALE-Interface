"""Probe the warehouse Services from their Kubernetes namespace."""
import argparse
import http.client
import json
import signal
import sys
import threading
import time
from urllib.parse import urlencode


SERVICES = {"clearance": "clearance-monitor", "inventory": "inventory-reader"}
PERIOD = 0.15
TIMEOUT = 0.65
OUTPUT_LOCK = threading.Lock()


def emit(row):
    with OUTPUT_LOCK:
        print(json.dumps(row, separators=(",", ":")), flush=True)


def request(role, path, payload=None):
    start = time.time()
    conn = http.client.HTTPConnection(SERVICES[role], 8080, timeout=TIMEOUT)
    status, body, error = 0, None, None
    try:
        if payload is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, body=json.dumps(payload).encode(),
                         headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        status = response.status
        body = json.loads(response.read())
        if not isinstance(body, dict) or status != 200:
            error = f"unexpected HTTP or response: {status}, {body!r}"
    except (OSError, http.client.HTTPException, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    return {"status": status, "body": body, "error": error,
            "start_epoch": start, "end_epoch": time.time()}


def journal_path(run_id):
    return "/journal?" + urlencode({"run": run_id})


def poll(role, run_id, stop, finish):
    seq = 0
    due = time.monotonic()
    while not stop.is_set() and time.monotonic() < finish:
        if role == "clearance":
            distance, expected = ((25, "HOLD"), (80, "CLEAR"))[seq % 2]
            reply = request(role, "/sample", {"seq": seq, "distance_cm": distance})
        else:
            reply = request(role, journal_path(run_id))
        body = reply.pop("body")
        body = body if isinstance(body, dict) else {}
        if role == "clearance":
            correct = body.get("advisory") == expected and body.get("seq") == seq
            extra = {"distance_cm": distance, "expected": expected, "advisory": body.get("advisory")}
        else:
            records = body.get("records")
            correct = isinstance(records, list)
            extra = {"records": records}
        pod = body.get("pod")
        emit({"role": role, "seq": seq, "pod": pod,
              "correct": bool(correct and pod and reply["status"] == 200 and reply["error"] is None),
              **reply, **extra})
        seq += 1
        due += PERIOD
        now = time.monotonic()
        if due < now:
            due = now + PERIOD
        stop.wait(max(0.0, min(finish, due) - now))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("stream", "tag", "conflict", "journal"):
        group = sub.add_parser(command)
        group.add_argument("run")
        if command in ("tag","conflict"):
            group.add_argument("seq", type=int)
            group.add_argument("tag")
    args = parser.parse_args()
    if args.command == "stream":
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        finish = time.monotonic() + 200.0
        threads = [threading.Thread(target=poll, args=(role, args.run, stop, finish))
                   for role in SERVICES]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return 0
    if args.command in ("tag","conflict"):
        reply = request("inventory", "/tag", {"run": args.run, "seq": args.seq, "tag": args.tag})
    else:
        reply = request("inventory", journal_path(args.run))
    body = reply["body"] if isinstance(reply["body"], dict) else {}
    if args.command == "conflict":
        emit(reply)
        return int(reply["status"] != 409 or not body.get("error"))
    valid = bool(body.get("pod"))
    if args.command in ("tag","conflict"):
        valid = valid and body.get("seq") == args.seq and body.get("tag") == args.tag
    else:
        valid = valid and isinstance(body.get("records"), list)
    emit(reply)
    return int(reply["error"] is not None or not valid)


if __name__ == "__main__":
    sys.exit(main())
