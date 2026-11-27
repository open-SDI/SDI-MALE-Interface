"""Synthetic warehouse patrol endpoints. All test controls are bounded."""
import argparse
import hashlib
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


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


class Runtime:
    def __init__(self, role, db_path):
        self.role = role
        self.db_path = db_path
        self.original_cpus = os.sched_getaffinity(os.getpid())
        self.control_lock = threading.Lock()
        self.workers = []
        if role == 'inventory':
            with sqlite3.connect(db_path) as db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE IF NOT EXISTS scans (run TEXT, seq INTEGER, tag TEXT, PRIMARY KEY(run,seq))')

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
        if parts.path == '/journal' and state.role == 'inventory':
            run = parse_qs(parts.query).get('run', [''])[0]
            with sqlite3.connect(state.db_path) as db:
                rows = db.execute('SELECT seq,tag FROM scans WHERE run=? ORDER BY rowid', (run,)).fetchall()
            return self.respond(200, {'records':rows, 'pod':socket.gethostname()})
        self.respond(404, {})

    def do_POST(self):
        state = self.server.runtime
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 1 <= size <= 16384:
                raise ValueError('invalid JSON length')
            data = json.loads(self.rfile.read(size))
            if self.path.startswith('/test/'):
                return self.respond(200, state.controls(self.path, data))
            seq = data['seq']
            if not isinstance(seq, int) or seq < 0:
                raise ValueError('invalid sequence')
            if self.path == '/sample' and state.role == 'clearance':
                distance = data['distance_cm']
                if distance is not None and (not isinstance(distance, int) or distance < 0):
                    raise ValueError('invalid distance')
                advisory = 'HOLD_NO_READING' if distance is None else 'HOLD' if distance < 50 else 'CLEAR'
                cpu_demand(3 if advisory == 'CLEAR' else 6)
                return self.respond(200, {'seq': seq, 'advisory': advisory, 'pod':socket.gethostname()})
            if self.path == '/tag' and state.role == 'inventory':
                tag = data['tag']
                if tag is not None and not isinstance(tag, str):
                    raise ValueError('invalid tag')
                cpu_demand(2)
                with sqlite3.connect(state.db_path) as db:
                    db.execute('INSERT INTO scans VALUES (?,?,?)', (data['run'], seq, tag))
                return self.respond(200, {'seq':seq, 'tag':tag, 'pod':socket.gethostname()})
            self.respond(404, {})
        except (ValueError, KeyError, TypeError, sqlite3.IntegrityError) as exc:
            self.respond(400, {'error': str(exc)})
        except Exception as exc:
            self.respond(500, {'error': str(exc)})


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--role', choices=('clearance','inventory'), default=os.getenv('PATROL_ROLE'))
    args.add_argument('--port', type=int, default=8080)
    args.add_argument('--db', default='/tmp/patrol-inventory.sqlite')
    args.add_argument('--background', type=int)
    args.add_argument('--nice-increment', type=int, default=0)
    options = args.parse_args()
    if options.background:
        scan_batch(options.background, options.nice_increment)
    else:
        if not options.role:
            args.error('set PATROL_ROLE to clearance or inventory')
        server = ThreadingHTTPServer(('', options.port), Handler)
        server.runtime = Runtime(options.role, options.db)
        server.serve_forever()
