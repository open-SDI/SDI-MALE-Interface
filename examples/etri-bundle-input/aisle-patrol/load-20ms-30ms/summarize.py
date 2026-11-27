"""Summarize the patrol probe's verified JSON output or the published ETRI request CSV."""
import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path


CONDITIONS = ('idle', 'loaded_equal', 'loaded_nice10')
FIELDS = ('condition', 'clearance_n', 'clearance_over10_ms', 'clearance_over30_ms',
          'clearance_p95_ms', 'clearance_max_ms', 'inventory_n', 'inventory_over40_ms',
          'inventory_p95_ms', 'inventory_max_ms')


def read_requests(path):
    with path.open() as source:
        if path.suffix == '.csv':
            for row in csv.DictReader(source):
                met_deadline = {'1': True, '0': False}[row['original_deadline_met']]
                yield row['condition'], row['role'], float(row['release_to_response_ms']), met_deadline
            return
        report = json.load(source)
    if not report['verified']:
        raise ValueError('The probe did not verify all responses and journals.')
    for trial in report['trials']:
        for role, stream in trial['streams'].items():
            if stream['deadline_ms'] != {'clearance': 10, 'inventory': 40}[role]:
                raise ValueError('Expected original probe deadlines of 10 and 40 ms.')
            for row in stream['rows']:
                if not row['correct'] or row['status'] != 200:
                    raise ValueError('Expected correct HTTP 200 responses.')
                yield trial['mode'], role, row['release_to_response_ms'], row['deadline_met']


def summarize(path):
    samples = defaultdict(list)
    for condition, role, duration, met_deadline in read_requests(path):
        if condition not in CONDITIONS or role not in ('clearance', 'inventory'):
            raise ValueError('Unrecognized probe condition or role.')
        if not math.isfinite(duration) or duration < 0:
            raise ValueError('Duration must be finite and nonnegative.')
        if role == 'clearance' and duration == 30:
            raise ValueError('A rounded duration equals 30 ms. Unrounded timestamps are required.')
        samples[condition, role].append((duration, met_deadline))
    for condition in CONDITIONS:
        result = [condition]
        for role in ('clearance', 'inventory'):
            rows = samples[condition, role]
            if not rows:
                raise ValueError(f'No observations for {condition}, {role}.')
            durations = sorted(duration for duration, _ in rows)
            # The probe sets deadline_met before rounding to four decimal places.
            result.extend((len(rows), sum(not met for _, met in rows)))
            if role == 'clearance':
                result.append(sum(duration > 30 for duration in durations))
            result.extend((durations[math.ceil(.95 * len(rows)) - 1], durations[-1]))
        yield result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    args = parser.parse_args()
    rows = list(summarize(args.input))
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(FIELDS)
    writer.writerows(rows)
