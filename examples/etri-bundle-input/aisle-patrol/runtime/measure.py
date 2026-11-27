"""ClusterIP probe for release-to-response timing of a synthetic warehouse mission."""
import argparse
import http.client
import json
import math
import os
import socket
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit


RANGES = (120, 35, None, 100, 110, 95)
TAGS = ('S-01', 'S-02', None, 'S-03')
DEADLINES = {'clearance': 10, 'inventory': 40}
MODES = ('idle', 'loaded_equal', 'loaded_nice10')


def fetch_json(base, path, data=None):
    target = urlsplit(base)
    conn = http.client.HTTPConnection(target.hostname, target.port or 80, timeout=5)
    try:
        body = json.dumps(data) if data is not None else None
        conn.request('GET' if body is None else 'POST', path, body=body,
                     headers={'Content-Type':'application/json'})
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def checked(base, path, data=None):
    status, body = fetch_json(base, path, data)
    if status != 200:
        raise RuntimeError(f'{path}: HTTP {status} {body}')
    return body


def ms(ns):
    return round(ns / 1e6, 4)


def metric(values):
    if not values:
        return {}
    ordered = sorted(values)
    return {'p50': ordered[math.ceil(len(ordered) * .50) - 1],
            'p95': ordered[math.ceil(len(ordered) * .95) - 1],
            'max': ordered[-1]}


def stream(role, url, run_id, origin, n):
    clearance = role == 'clearance'
    interval = 20 if clearance else 40
    offset = 0 if clearance else 4
    count = n if clearance else (n + 1) // 2
    rows = []
    for seq in range(count):
        planned = origin + (offset + seq * interval) * 1_000_000
        if clearance:
            distance = RANGES[seq % len(RANGES)]
            sample = {'seq': seq, 'distance_cm': distance}
            expected = 'HOLD_NO_READING' if distance is None else 'HOLD' if distance < 50 else 'CLEAR'
        else:
            sample = {'seq': seq, 'run': run_id, 'tag': TAGS[seq % len(TAGS)]}
            expected = sample['tag']
        remaining = (planned - time.perf_counter_ns()) / 1e9
        if remaining > 0:
            time.sleep(remaining)
        start = time.perf_counter_ns()
        try:
            status, response = fetch_json(url, '/sample' if clearance else '/tag', sample)
            correct = (status == 200 and response.get('seq') == seq
                       and response.get('advisory' if clearance else 'tag', object()) == expected)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            status, response, correct = 0, {'error': repr(exc)}, False
        finish = time.perf_counter_ns()
        row = {'seq':seq, 'release_ms': offset + seq * interval, 'dispatch_lag_ms':ms(start-planned),
               'rpc_ms':ms(finish-start), 'release_to_response_ms':ms(finish-planned),
               'status':status, 'correct':correct, 'deadline_met':correct and finish-planned <= DEADLINES[role]*1_000_000,
               'reply':response}
        rows.append(row)
    on_time = sum(r['deadline_met'] for r in rows)
    return {'scheduled': count, 'attempted':len(rows), 'http_200':sum(r['status']==200 for r in rows),
            'correct':sum(r['correct'] for r in rows), 'on_time':on_time, 'misses_including_errors':count-on_time,
            'deadline_ms':DEADLINES[role], 'rpc_ms':metric([r['rpc_ms'] for r in rows]),
            'dispatch_lag_ms':metric([r['dispatch_lag_ms'] for r in rows]),
            'release_to_response_ms':metric([r['release_to_response_ms'] for r in rows]), 'rows':rows}


def measure(urls, run_id, mode, options):
    info_before = {r:checked(u, '/healthz') for r,u in urls.items()}
    started_load = False
    load_result = {}
    try:
        if mode != 'idle':
            # Reserve enough time for startup and measurement; automatic stop is bounded.
            started_load = True
            checked(urls['inventory'], '/test/load/start',
                    {'workers':options.workers, 'seconds':50, 'nice_increment':10 if mode=='loaded_nice10' else 0})
        with ThreadPoolExecutor(max_workers=2) as pool:
            origin = time.perf_counter_ns() + 150_000_000
            futures = {r:pool.submit(stream, r, u, run_id, origin, options.samples) for r,u in urls.items()}
            streams = {r:future.result() for r,future in futures.items()}
        sampling_wall_s = (time.perf_counter_ns()-origin)/1e9
    finally:
        if started_load:
            load_result = checked(urls['inventory'], '/test/load/stop', {})
    info_after = {r:checked(u, '/healthz') for r,u in urls.items()}
    journal = checked(urls['inventory'], '/journal?run=' + run_id)
    expected = [[i,TAGS[i%len(TAGS)]] for i in range((options.samples+1)//2)]
    counters = {}
    for r in urls:
        before, after = info_before[r], info_after[r]
        assert before['pod'] == after['pod'], 'Pod changed during a trial'
        counters[r] = {k:v - before['cgroup_cpu'][k] for k,v in after['cgroup_cpu'].items() if k in before['cgroup_cpu']}
        counters[r]['server_cpu_s'] = after['process_cpu_s']-before['process_cpu_s']
    return {'mode':mode, 'run':run_id,'streams':streams, 'cpu_delta_with_load_setup_and_teardown':counters,
            'worker_metrics_whole_lifetime':load_result,'sampling_wall_s':sampling_wall_s,
            'journal_matches_in_order':journal['records']==expected,'journal_count':len(journal['records']),
            'pods_before':info_before,'pods_after':info_after}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--clearance-url', required=True)
    parser.add_argument('--inventory-url', required=True)
    parser.add_argument('--shared-cpu', default='none', help="'auto', explicit CPU ID, or 'none'")
    parser.add_argument('--samples', type=int, default=90)
    parser.add_argument('--workers', type=int, default=3)
    parser.add_argument('--repetitions', type=int, default=3)
    options = parser.parse_args()
    if not 6 <= options.samples <= 600 or not 1 <= options.workers <= 4 or not 1 <= options.repetitions <= 12:
        parser.error('samples 6..600, workers 1..4, repetitions 1..12')
    urls = {'clearance': options.clearance_url, 'inventory': options.inventory_url}
    info = {r:checked(u,'/healthz') for r,u in urls.items()}
    assert all(i['role']==r for r,i in info.items())
    saved = {r:i['affinity'] for r,i in info.items()}
    probe_cpus = os.sched_getaffinity(0)
    changed = []
    report = {'probe_pod':socket.gethostname(),'settings':vars(options),'workloads_before':info,
              'probe_initial_affinity':sorted(probe_cpus), 'trials':[]}
    try:
        if options.shared_cpu != 'none':
            common = set(saved['clearance']) & set(saved['inventory'])
            if not common:
                raise ValueError('workload CPU sets do not intersect')
            cpu = min(common) if options.shared_cpu=='auto' else int(options.shared_cpu)
            if cpu not in common:
                raise ValueError('requested CPU is not shared')
            if probe_cpus-{cpu}:
                os.sched_setaffinity(0, probe_cpus-{cpu})
            for r,u in urls.items():
                changed.append(r)
                applied = checked(u,'/test/affinity',{'cpus':[cpu]})
                assert applied['affinity']==[cpu]
            report['workload_shared_cpu'] = cpu
        report['probe_test_affinity'] = sorted(os.sched_getaffinity(0))
        prefix = uuid.uuid4().hex
        for iteration in range(options.repetitions):
            # Rotate which phase executes first to avoid fixing all idle trials first.
            modes = MODES[iteration%3:]+MODES[:iteration%3]
            for mode in modes:
                run = f'{prefix}_{iteration}_{mode}'
                report['trials'].append(measure(urls,run,mode,options))
    finally:
        try:
            for r in reversed(changed):
                restored = checked(urls[r],'/test/affinity',{'cpus':saved[r]})
                assert restored['affinity']==saved[r]
        finally:
            os.sched_setaffinity(0, probe_cpus)
    ok = True
    for trial in report['trials']:
        for r,s in trial['streams'].items():
            ok &= s['scheduled']==s['attempted']==s['correct']
            pod = trial['pods_before'][r]['pod']
            ok &= all(row['reply'].get('pod')==pod for row in s['rows'])
        ok &= trial['journal_matches_in_order']
        worker_nice = trial['pods_before']['inventory']['nice']+(10 if trial['mode']=='loaded_nice10' else 0)
        for w in trial['worker_metrics_whole_lifetime'].get('workers',[]):
            ok &= w['exit']==0 and w['active_at_stop'] and w['batches']>0 and w['nice']==worker_nice
            if 'workload_shared_cpu' in report:
                ok &= w['affinity']==[report['workload_shared_cpu']]
    report['verified'] = bool(ok)
    print(json.dumps(report,separators=(',',':')))
    return 0 if ok else 1


if __name__=='__main__':
    sys.exit(main())
