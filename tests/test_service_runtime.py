from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

import service_runtime


FIXTURE_APP = '''\
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

root = Path(__file__).resolve().parent
detach = {'start_new_session': True}
if os.name == 'nt':
    detach = {'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}

def spawn(role):
    return subprocess.Popen([sys.executable, str(__file__), role], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detach)

if '--child' in sys.argv or '--grandchild' in sys.argv:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    role = 'child' if '--child' in sys.argv else 'grandchild'
    if role == 'child':
        spawn('--grandchild')
    (root / (role + '.pid')).write_text(str(os.getpid()))
    time.sleep(120)
else:
    spawn('--child')
    deadline = time.monotonic() + 5
    while not (root / 'grandchild.pid').exists():
        if time.monotonic() > deadline:
            raise RuntimeError('fixture child did not start')
        time.sleep(0.02)

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"service":"streamdock"}')

        def log_message(self, *args):
            pass

    HTTPServer(('127.0.0.1', int(os.environ['STREAMDOCK_PORT'])), Health).serve_forever()
'''


def alive(process):
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


class ServiceRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='streamdock-process-tree-')
        self.addCleanup(self.directory.cleanup)
        self.project = Path(self.directory.name)
        (self.project / 'app.py').write_text(FIXTURE_APP, encoding='utf-8')
        self.addCleanup(patch.stopall)
        patch.object(service_runtime, 'PROJECT_DIR', self.project).start()
        patch.dict(os.environ, {'STREAMDOCK_RUNTIME_DIR': str(self.project / 'runtime'),
                                'STREAMDOCK_HOST': '127.0.0.1'}).start()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        self.service = service_runtime.BackgroundService(port)
        self.processes = []
        self.addCleanup(self.cleanup_processes)

    def record_processes(self):
        state = json.loads(self.service.state_file.read_text())
        processes = [psutil.Process(state['pid'])]
        for role in ('child', 'grandchild'):
            processes.append(psutil.Process(int((self.project / f'{role}.pid').read_text())))
        self.processes.extend(processes)
        return processes

    def cleanup_processes(self):
        # Keep the failure case from leaking the real test descendants.
        if self.service.state_file.exists():
            state = json.loads(self.service.state_file.read_text())
            try:
                self.processes.append(psutil.Process(state['pid']))
            except psutil.NoSuchProcess:
                pass
        for role in ('child', 'grandchild'):
            path = self.project / f'{role}.pid'
            if path.exists():
                try:
                    self.processes.append(psutil.Process(int(path.read_text())))
                except psutil.NoSuchProcess:
                    pass
        for process in self.processes:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(self.processes, timeout=2)

    def test_process_identity_survives_wall_clock_changes(self):
        with patch.object(psutil.Process, 'create_time', side_effect=[1_000, 1_001]):
            first = service_runtime.process_identity(psutil.Process(os.getpid()))
            second = service_runtime.process_identity(psutil.Process(os.getpid()))
        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    def test_stop_terminates_detached_children_and_grandchildren(self):
        self.assertEqual(self.service.start(), 0)
        processes = self.record_processes()
        self.assertTrue(all(alive(process) for process in processes))

        self.assertEqual(self.service.stop(), 0)

        self.assertFalse(any(alive(process) for process in processes),
                         'stop must also terminate detached task descendants')
        self.assertFalse(self.service.state_file.exists())

    def test_startup_failure_terminates_detached_descendants(self):
        original_healthy = self.service.healthy

        def failing_health_probe():
            if original_healthy():
                self.record_processes()
                raise RuntimeError('fixture startup probe failed')
            return False

        with patch.object(self.service, 'healthy', side_effect=failing_health_probe):
            with self.assertRaisesRegex(RuntimeError, 'fixture startup probe failed'):
                self.service.start()

        self.assertEqual(len(self.processes), 3)
        self.assertFalse(any(alive(process) for process in self.processes),
                         'failed startup must clean up descendants before losing ownership')
        self.assertFalse(self.service.state_file.exists())

    def test_failed_cleanup_retains_ownership_for_a_later_stop(self):
        self.assertEqual(self.service.start(), 0)
        processes = self.record_processes()
        blocked_pid = processes[1].pid
        original_terminate = psutil.Process.terminate
        original_kill = psutil.Process.kill

        def deny_terminate(process):
            if process.pid == blocked_pid:
                raise psutil.AccessDenied(process.pid)
            return original_terminate(process)

        def deny_kill(process):
            if process.pid == blocked_pid:
                raise psutil.AccessDenied(process.pid)
            return original_kill(process)

        with patch.object(psutil.Process, 'terminate', deny_terminate), \
                patch.object(psutil.Process, 'kill', deny_kill):
            with self.assertRaisesRegex(RuntimeError, str(blocked_pid)):
                self.service.stop()

        self.assertFalse(alive(processes[0]))
        self.assertTrue(alive(processes[1]))
        self.assertIsNotNone(self.service.read_state())
        self.assertTrue(self.service.state_file.exists())

        self.assertEqual(self.service.stop(), 0)
        self.assertFalse(any(alive(process) for process in processes))
        self.assertFalse(self.service.state_file.exists())
