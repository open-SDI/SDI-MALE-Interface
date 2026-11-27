"""Pool per-request observations and retain per-trial deadline counts from measure.py."""
import argparse
import json
import sys
from pathlib import Path
from measure import metric


def summarize(data):
    grouped = {}
    for trial in data['trials']:
        grouped.setdefault(trial['mode'], []).append(trial)
    out = {'verified': data['verified'], 'probe_affinity':data['probe_test_affinity'],
           'workload_shared_cpu': data.get('workload_shared_cpu'), 'modes':{}}
    for mode, trials in grouped.items():
        phases = {}
        for role in ('clearance', 'inventory'):
            streams = [t['streams'][role] for t in trials]
            rows = [r for s in streams for r in s['rows']]
            phase = {key: sum(s[key] for s in streams) for key in
                     ('scheduled','attempted','http_200','correct','on_time','misses_including_errors')}
            phase['per_trial_misses'] = [s['misses_including_errors'] for s in streams]
            for key in ('release_to_response_ms', 'dispatch_lag_ms', 'rpc_ms'):
                phase[key] = metric([row[key] for row in rows])
            phases[role] = phase
        phases['journal_rows'] = sum(t['journal_count'] for t in trials)
        phases['all_journals_in_order'] = all(t['journal_matches_in_order'] for t in trials)
        periods = [t['worker_metrics_whole_lifetime'].get('workers', []) for t in trials]
        phases['trial_load_worker_cpu_seconds'] = [round(sum(w['process_cpu_s'] for w in workers), 3) for workers in periods]
        phases['trial_load_worker_batches'] = [sum(w['batches'] for w in workers) for workers in periods]
        phases['trial_load_worker_nice'] = [sorted(set(w['nice'] for w in workers)) for workers in periods]
        out['modes'][mode] = phases
    return out


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('input',type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text())
    print(json.dumps(summarize(data), indent=2))
    sys.exit(0 if data['verified'] else 1)
