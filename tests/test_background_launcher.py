from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request


ROOT = Path(__file__).resolve().parents[1]


class BackgroundLauncherTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='streamdock-launcher-')
        self.addCleanup(self.directory.cleanup)
        self.runtime = Path(self.directory.name)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            self.port = listener.getsockname()[1]
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('STREAMDOCK_')}
        self.env.update(
            STREAMDOCK_PORT=str(self.port),
            STREAMDOCK_RUNTIME_DIR=str(self.runtime),
            STREAMDOCK_TASK_STORAGE_PATH=str(self.runtime / 'tasks.sqlite3'),
            STREAMDOCK_ARTIFACT_ROOT=str(self.runtime / 'artifacts'),
            CRAWL4_AI_BASE_DIRECTORY=str(self.runtime),
        )
        self.addCleanup(self.stop_managed_service)

    def stop_managed_service(self):
        if (self.runtime / 'state.json').exists():
            self.command('stop')

    def launch(self, *arguments):
        return subprocess.Popen(
            [sys.executable, str(ROOT / 'app.py'), *arguments],
            cwd=self.runtime, env=self.env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )

    def collect(self, process):
        try:
            stdout, stderr = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            if os.name == 'posix':
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            process.communicate(timeout=5)
            self.fail('The launcher must return after starting the background service')
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)

    def command(self, *arguments):
        return self.collect(self.launch(*arguments))

    def health(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{self.port}/api/health', timeout=2) as response:
            return json.load(response)

    def test_default_start_survives_launcher_exit_and_supports_stop(self):
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.health()['service'], 'streamdock')
        state = json.loads((self.runtime / 'state.json').read_text())
        if os.name == 'posix':
            self.assertEqual(os.getsid(state['pid']), state['pid'])
        self.assertEqual(self.command('status').returncode, 0)
        self.assertEqual(self.command().returncode, 0)
        self.assertEqual(json.loads((self.runtime / 'state.json').read_text())['pid'], state['pid'])
        self.assertTrue((self.runtime / 'server.log').stat().st_size)
        self.assertEqual(self.command('stop').returncode, 0)
        self.assertFalse((self.runtime / 'state.json').exists())
        self.assertNotEqual(self.command('status').returncode, 0)
        self.assertEqual(self.command('stop').returncode, 0)
        with self.assertRaises(OSError):
            self.health()

    def test_concurrent_starts_reuse_one_server(self):
        first = self.launch()
        second = self.launch()
        for process in (first, second):
            result = self.collect(process)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.health()['service'], 'streamdock')
        result = self.command('stop')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with self.assertRaises(OSError):
            self.health()

    def test_stop_works_from_a_different_terminal_width_and_timezone(self):
        self.env['COLUMNS'] = '500'
        self.env['TZ'] = 'UTC'
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state_path = self.runtime / 'state.json'
        original_state = state_path.read_text()
        try:
            self.env['COLUMNS'] = '80'
            self.env['TZ'] = 'Asia/Shanghai'
            result = self.command('stop')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with self.assertRaises(OSError):
                self.health()
        finally:
            # Restore ownership information if the regression removed it.
            self.env['COLUMNS'] = '500'
            self.env['TZ'] = 'UTC'
            state_path.write_text(original_state)

    def test_port_conflict_does_not_accept_unrelated_health_response(self):
        class OtherApplication(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"service":"another-app"}')

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(('127.0.0.1', self.port), OtherApplication) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertNotEqual(self.command().returncode, 0)
                self.assertFalse((self.runtime / 'state.json').exists())
                self.assertEqual(self.health()['service'], 'another-app')
            finally:
                server.shutdown()
                thread.join()

    def test_invalid_server_configuration_reports_failure_and_keeps_logs(self):
        self.env['STREAMDOCK_MODE'] = 'server'
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.runtime / 'state.json').exists())
        self.assertIn('STREAMDOCK_API_TOKEN', (self.runtime / 'server.log').read_text())

    def test_stale_pid_cannot_stop_an_unrelated_process(self):
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads((self.runtime / 'state.json').read_text())
        stopped = self.command('stop')
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        try:
            state['pid'] = unrelated.pid
            (self.runtime / 'state.json').write_text(json.dumps(state))
            self.command('stop')
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)

    def test_invalid_port_is_reported(self):
        self.env['STREAMDOCK_PORT'] = 'invalid'
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.runtime / 'state.json').exists())

    def test_status_does_not_initialize_the_application(self):
        self.assertNotEqual(self.command('status').returncode, 0)
        self.assertFalse((self.runtime / 'tasks.sqlite3').exists())
        self.assertFalse((self.runtime / '.crawl4ai').exists())

    def test_repeated_start_and_status_preserve_running_tasks(self):
        from tasks.models import TaskKind, TaskStatus
        from tasks.sqlite_store import SQLiteTaskStore

        result = self.command()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        store = SQLiteTaskStore(self.runtime / 'tasks.sqlite3', recover_interrupted=False)
        task = store.create(TaskKind.MEDIA, 'Active task', {})
        store.update(task.id, status=TaskStatus.RUNNING)
        for arguments in (('status',), ()):
            result = self.command(*arguments)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(store.get(task.id).status, TaskStatus.RUNNING)

    def test_foreground_mode_keeps_server_attached(self):
        process = self.launch('--foreground')
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                self.assertIsNone(process.poll())
                try:
                    if self.health()['service'] == 'streamdock':
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                self.fail('Foreground server did not become healthy')
            self.assertIsNone(process.poll())
            self.assertFalse((self.runtime / 'state.json').exists())
        finally:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=10)

    def test_importing_app_does_not_start_a_server(self):
        result = subprocess.run(
            [sys.executable, '-c', 'import app; assert app.app.title'],
            cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.runtime / 'state.json').exists())
        with self.assertRaises(OSError):
            self.health()
