"""Background process management used by the app.py command-line entry point."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from filelock import FileLock
import psutil


PROJECT_DIR = Path(__file__).resolve().parent


def process_identity(process: psutil.Process) -> dict | None:
    """Use psutil's PID/creation identity, which survives wall-clock changes."""
    try:
        if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
            return None
        return {'process_hash': hash(process), 'command': process.cmdline()}
    except psutil.NoSuchProcess:
        return None


def terminate_processes(processes: list[psutil.Process]) -> None:
    """Stop captured processes, including detached children, with bounded waits."""
    if not processes:
        return
    for action, timeout in (('terminate', 5), ('kill', 2)):
        for process in processes:
            try:
                # psutil checks creation time before signalling a captured Process.
                getattr(process, action)()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        deadline = time.monotonic() + timeout
        while processes:
            remaining = []
            for process in processes:
                try:
                    try:
                        process.wait(timeout=0)
                    except psutil.TimeoutExpired:
                        # Orphaned zombies may await reaping by PID 1 in containers.
                        if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                            remaining.append(process)
                except psutil.NoSuchProcess:
                    pass
                except psutil.AccessDenied:
                    remaining.append(process)
            processes = remaining
            if not processes:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
    raise RuntimeError('进程权限不足，无法停止服务进程 ' + ', '.join(str(process.pid) for process in processes))


class BackgroundService:
    def __init__(self, port: int):
        self.port = port
        self.host = os.environ.get('STREAMDOCK_HOST', '127.0.0.1')
        self.host = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(self.host, self.host)
        url_host = f'[{self.host}]' if ':' in self.host else self.host
        self.url = f'http://{url_host}:{port}'
        checkout = hashlib.sha256(str(PROJECT_DIR).encode()).hexdigest()[:12]
        default_runtime = Path.home() / '.streamdock' / 'run' / f'{checkout}-{port}'
        self.runtime = Path(os.environ.get('STREAMDOCK_RUNTIME_DIR') or default_runtime).expanduser().resolve()
        self.runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_file = self.runtime / 'state.json'
        self.log_file = self.runtime / 'server.log'
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read_state(self) -> dict | None:
        if not self.state_file.exists():
            return None
        state = json.loads(self.state_file.read_text(encoding='utf-8'))
        if not isinstance(state, dict) or not isinstance(state.get('pid'), int) or state['pid'] <= 0:
            raise RuntimeError(f'服务状态文件无效，请检查 {self.state_file}')
        if state.get('project') != str(PROJECT_DIR) or state.get('port') != self.port:
            raise RuntimeError('该运行目录属于其他项目或端口，请检查 STREAMDOCK_RUNTIME_DIR。')
        if not self.owned_processes(state):
            self.state_file.unlink(missing_ok=True)
            return None
        return state

    def owned_processes(self, state: dict) -> list[psutil.Process]:
        processes = []
        for owned in [state, *state.get('children', [])]:
            try:
                process = psutil.Process(owned['pid'])
                identity = process_identity(process)
                if identity is not None and identity == owned.get('identity'):
                    processes.append(process)
            except psutil.NoSuchProcess:
                pass
        return processes

    def healthy(self) -> bool:
        try:
            with self.opener.open(f'{self.url}/api/health', timeout=1) as response:
                payload = json.loads(response.read(65536))
            return isinstance(payload, dict) and payload.get('service') == 'streamdock'
        except (OSError, ValueError):
            return False

    def save_state(self, process: subprocess.Popen) -> dict:
        identity = process_identity(psutil.Process(process.pid))
        if identity is None:
            raise RuntimeError('服务进程在启动期间退出。')
        state = {'pid': process.pid, 'identity': identity, 'project': str(PROJECT_DIR), 'port': self.port}
        self.write_state(state)
        return state

    def write_state(self, state: dict) -> None:
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', dir=self.runtime, encoding='utf-8', delete=False) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(state, temporary)
            temporary_path.replace(self.state_file)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def stop_process_tree(self, state: dict) -> None:
        processes = {process.pid: process for process in self.owned_processes(state)}
        for process in list(processes.values()):
            try:
                processes.update((child.pid, child) for child in process.children(recursive=True))
            except psutil.NoSuchProcess:
                pass
        # Persist descendants before their parent exits so a failed cleanup is retryable.
        state['children'] = []
        for process in processes.values():
            if process.pid != state['pid']:
                identity = process_identity(process)
                if identity is not None:
                    state['children'].append({'pid': process.pid, 'identity': identity})
        self.write_state(state)
        terminate_processes(list(processes.values()))
        self.state_file.unlink(missing_ok=True)

    def start(self) -> int:
        state = self.read_state()
        if self.healthy():
            print(f'StreamDock 已在运行 {self.url}')
            return 0
        if state:
            raise RuntimeError(f'StreamDock 进程仍在运行，但健康检查失败。日志 {self.log_file}')
        try:
            with socket.create_connection((self.host, self.port), timeout=1):
                raise RuntimeError(f'端口 {self.port} 已被其他服务占用，请设置 STREAMDOCK_PORT。')
        except OSError:
            pass

        detach_options = {'start_new_session': True}
        if os.name == 'nt':
            detach_options = {
                'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            }
        log_fd = os.open(self.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(log_fd, 'ab') as log:
            process = subprocess.Popen(
                [sys.executable, '-u', str(PROJECT_DIR / 'app.py'), '--foreground'],
                cwd=PROJECT_DIR, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, **detach_options,
                env={**os.environ, 'STREAMDOCK_PORT': str(self.port)},
            )
        state = None
        try:
            state = self.save_state(process)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f'服务启动失败，退出码 {process.returncode}。')
                if self.healthy():
                    print(f'StreamDock 已在后台启动 {self.url}')
                    print(f'日志 {self.log_file}')
                    return 0
                time.sleep(0.2)
            raise RuntimeError('服务启动超时。')
        except BaseException:
            try:
                if state is not None:
                    self.stop_process_tree(state)
                elif process.poll() is None:
                    parent = psutil.Process(process.pid)
                    terminate_processes([parent, *parent.children(recursive=True)])
            finally:
                process.poll()
                print(f'启动日志 {self.log_file}', file=sys.stderr)
            raise

    def status(self) -> int:
        state = self.read_state()
        if self.healthy():
            print(f'StreamDock 已在运行 {self.url}')
            print(f'日志 {self.log_file}' if state else '此服务由其他启动方式运行。')
            return 0
        if state:
            print(f'StreamDock 进程存在，但健康检查失败。日志 {self.log_file}')
        else:
            print('StreamDock 未运行。')
        return 1

    def stop(self) -> int:
        state = self.read_state()
        if state is None:
            if self.healthy():
                raise RuntimeError('此服务由其他启动方式运行，请通过原启动方式停止。')
            print('StreamDock 未运行。')
            return 0
        self.stop_process_tree(state)
        print('StreamDock 已停止。')
        return 0


def run_cli() -> int | None:
    """Return None only when app.py should continue into the foreground server."""
    parser = argparse.ArgumentParser(description='启动、查看或停止 StreamDock 后台服务')
    parser.add_argument('action', nargs='?', default='start', choices=('start', 'status', 'stop'))
    parser.add_argument('--foreground', action='store_true', help='在当前终端运行服务并显示日志')
    args = parser.parse_args()
    if args.foreground:
        if args.action != 'start':
            parser.error('--foreground 仅用于启动服务。')
        return None
    try:
        port = int(os.environ.get('STREAMDOCK_PORT', '8002'))
        if not 1 <= port <= 65535:
            raise ValueError('STREAMDOCK_PORT 必须在 1 到 65535 之间。')
        service = BackgroundService(port)
        with FileLock(service.runtime / 'service.lock'):
            return getattr(service, args.action)()
    except (OSError, ValueError, RuntimeError, psutil.Error) as error:
        print(f'StreamDock 启动器错误 {error}', file=sys.stderr)
        return 1
