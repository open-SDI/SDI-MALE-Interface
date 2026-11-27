"""Synthetic warehouse patrol endpoints. All test controls are bounded."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit


def cgroup_cpu():
    for root in (Path('/sys/fs/cgroup'), Path('/sys/fs/cgroup/cpu')):
        path = root / 'cpu.stat'
        if path.is_file():
            pairs = dict(line.split() for line in path.read_text().splitlines())
            return {key: int(value) for key, value in pairs.items()}
    return {}


def cpu_demand(ms):
    end = time.thread_time_ns() + ms * 1_000_000
    block = b'aisle-sample' * 400
    while time.thread_time_ns() < end:
        hashlib.sha256(block).digest()


def scan_batch(seconds, nice_increment):
    # Synthetic background validation of batches of inventory observations.
    nice = os.nice(nice_increment)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *args: stopping.set())
    block = b'S-01,S-02,S-03\n' * 1024
    until = time.monotonic() + seconds
    batches = 0
    print('ready', flush=True)
    while not stopping.is_set() and time.monotonic() < until:
        hashlib.sha256(block).digest()
        batches += 1
    print(json.dumps({'batches': batches, 'process_cpu_s': time.process_time(), 'nice': nice,
                      'affinity': sorted(os.sched_getaffinity(0))}))


class TagConflict(Exception):
    """A committed sequence already names a different tag."""


class JournalUnavailable(Exception):
    """The configured journal could not confirm the operation."""


class Runtime:
    def __init__(self, role, db_path, journal_url=None):
        self.role = role
        self.db_path = db_path
        self.original_cpus = os.sched_getaffinity(os.getpid())
        self.control_lock = threading.Lock()
        self.workers = []
        self.journal_address = None
        if role == 'inventory' and journal_url is not None:
            url = urlsplit(journal_url)
            if (url.scheme != 'http' or not url.hostname or url.username is not None
                    or url.password is not None or url.path not in ('', '/') or url.query or url.fragment):
                raise ValueError('PATROL_JOURNAL_URL must be an HTTP service origin')
            self.journal_address = (url.hostname, url.port or 80)
        elif role in ('inventory', 'journal'):
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE IF NOT EXISTS scans (run TEXT, seq INTEGER, tag TEXT, PRIMARY KEY(run,seq))')

    def journal_request(self, path, payload=None):
        connection = http.client.HTTPConnection(*self.journal_address, timeout=5)
        try:
            if payload is None:
                connection.request('GET', path)
            else:
                connection.request('POST', path, body=json.dumps(payload).encode(),
                                   headers={'Content-Type': 'application/json'})
            response = connection.getresponse()
            body = json.loads(response.read())
            if response.status == 409 and payload is not None:
                raise TagConflict('sequence already contains a different tag')
            if response.status != 200 or not isinstance(body, dict):
                raise JournalUnavailable('unexpected journal response')
            return body
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise JournalUnavailable('journal unavailable') from exc
        finally:
            connection.close()

    def records(self, run):
        if self.journal_address is not None:
            body = self.journal_request('/journal?' + urlencode({'run': run}))
            if not isinstance(body.get('records'), list):
                raise JournalUnavailable('invalid journal response')
            return body['records']
        with closing(sqlite3.connect(self.db_path)) as db:
            return db.execute('SELECT seq,tag FROM scans WHERE run=? ORDER BY rowid', (run,)).fetchall()

    def record(self, run, seq, tag):
        if self.journal_address is not None:
            reply = self.journal_request('/tag', {'run': run, 'seq': seq, 'tag': tag})
            if type(reply.get('seq')) is not int or reply['seq'] != seq or 'tag' not in reply or reply['tag'] != tag:
                raise JournalUnavailable('journal did not confirm the submitted tag')
            return
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('INSERT INTO scans(run,seq,tag) VALUES (?,?,?) '
                       'ON CONFLICT(run,seq) DO NOTHING', (run, seq, tag))
            stored, = db.execute('SELECT tag FROM scans WHERE run=? AND seq=?', (run, seq)).fetchone()
            if stored != tag:
                raise TagConflict('sequence already contains a different tag')

    def info(self):
        cpu_root = Path('/sys/fs/cgroup')
        return {'role': self.role, 'pod': socket.gethostname(),
                'affinity': sorted(os.sched_getaffinity(os.getpid())), 'nice': os.getpriority(os.PRIO_PROCESS, os.getpid()),
                'cgroup_path': Path('/proc/self/cgroup').read_text().strip(),
                'process_cpu_s': time.process_time(), 'cgroup_cpu': cgroup_cpu(),
                'cpu_config': {key: (cpu_root / key).read_text().strip()
                               for key in ('cpu.max','cpu.weight','cpuset.cpus.effective') if (cpu_root / key).is_file()}}

    def controls(self, path, data):
        with self.control_lock:
            if path == '/test/affinity':
                cpus = set(data['cpus'])
                if self.workers or not cpus or not cpus <= self.original_cpus:
                    raise ValueError('invalid CPU selection or active test workers')
                os.sched_setaffinity(os.getpid(), cpus)
                return self.info()
            if self.role != 'inventory':
                raise ValueError('load control belongs to inventory')
            if path == '/test/load/start':
                count, seconds, nice = data['workers'], data['seconds'], data['nice_increment']
                if self.workers or not 1 <= count <= 4 or not 1 <= seconds <= 60 or nice not in (0, 10):
                    raise ValueError('invalid load duration, count or active workers')
                for _ in range(count):
                    worker = subprocess.Popen([sys.executable, __file__, '--background', str(seconds), '--nice-increment', str(nice)],
                                              stdout=subprocess.PIPE, text=True)
                    self.workers.append(worker)
                    if worker.stdout.readline().strip() != 'ready':
                        raise RuntimeError('background worker failed at startup')
                return {'workers': len(self.workers), 'max_seconds': seconds}
            if path == '/test/load/stop':
                results = []
                for worker in self.workers:
                    running = worker.poll() is None
                    if running:
                        worker.terminate()
                    output, _ = worker.communicate(timeout=5)
                    results.append(dict(json.loads(output), active_at_stop=running, exit=worker.returncode))
                self.workers.clear()
                return {'workers': results}
            raise ValueError('invalid control path')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, body):
        blob = json.dumps(body, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self):
        state = self.server.runtime
        parts = urlsplit(self.path)
        if parts.path == '/healthz':
            return self.respond(200, state.info())
        if parts.path == '/journal' and state.role in ('inventory', 'journal'):
            runs = parse_qs(parts.query, keep_blank_values=True).get('run', [])
            if len(runs) != 1 or not runs[0]:
                return self.respond(400, {'error': 'expected one run ID'})
            try:
                rows = state.records(runs[0])
            except (JournalUnavailable, sqlite3.Error):
                return self.respond(503, {'error': 'journal unavailable'})
            return self.respond(200, {'records': rows, 'pod': socket.gethostname()})
        self.respond(404, {})

    def do_POST(self):
        state = self.server.runtime
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 1 <= size <= 16384:
                raise ValueError('invalid JSON length')
            data = json.loads(self.rfile.read(size))
            if self.path.startswith('/test/'):
                if state.role == 'journal':
                    return self.respond(404, {})
                return self.respond(200, state.controls(self.path, data))
            seq = data['seq']
            if type(seq) is not int or seq < 0 or seq > 2**63 - 1:
                raise ValueError('invalid sequence')
            if self.path == '/sample' and state.role == 'clearance':
                distance = data['distance_cm']
                if distance is not None and (not isinstance(distance, int) or distance < 0):
                    raise ValueError('invalid distance')
                advisory = 'HOLD_NO_READING' if distance is None else 'HOLD' if distance < 50 else 'CLEAR'
                cpu_demand(3 if advisory == 'CLEAR' else 6)
                return self.respond(200, {'seq': seq, 'advisory': advisory, 'pod':socket.gethostname()})
            if self.path == '/tag' and state.role in ('inventory', 'journal'):
                run, tag = data['run'], data['tag']
                if not isinstance(run, str) or not run:
                    raise ValueError('invalid run ID')
                if tag is not None and not isinstance(tag, str):
                    raise ValueError('invalid tag')
                if state.role == 'inventory':
                    cpu_demand(2)
                state.record(run, seq, tag)
                return self.respond(200, {'seq':seq, 'tag':tag, 'pod':socket.gethostname()})
            self.respond(404, {})
        except TagConflict as exc:
            self.respond(409, {'error': str(exc)})
        except (JournalUnavailable, sqlite3.Error):
            self.respond(503, {'error': 'journal unavailable'})
        except (ValueError, KeyError, TypeError) as exc:
            self.respond(400, {'error': str(exc)})
        except Exception as exc:
            self.respond(500, {'error': str(exc)})


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--role', choices=('clearance','inventory','journal'), default=os.getenv('PATROL_ROLE'))
    args.add_argument('--port', type=int, default=8080)
    args.add_argument('--db', default=os.getenv('PATROL_DB_PATH', '/tmp/patrol-inventory.sqlite'))
    args.add_argument('--background', type=int)
    args.add_argument('--nice-increment', type=int, default=0)
    options = args.parse_args()
    if options.background:
        scan_batch(options.background, options.nice_increment)
    else:
        if not options.role:
            args.error('set PATROL_ROLE to clearance, inventory or journal')
        server = ThreadingHTTPServer(('', options.port), Handler)
        server.runtime = Runtime(options.role, options.db, os.getenv('PATROL_JOURNAL_URL'))
        server.serve_forever()
