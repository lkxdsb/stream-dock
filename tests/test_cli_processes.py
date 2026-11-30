from __future__ import annotations

import json
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import psutil
import pytest


TREE_SCRIPT = '''\
from pathlib import Path
import os
import subprocess
import sys
import time

root = Path(sys.argv[1])
role = sys.argv[2]
if role == 'child':
    options = {'start_new_session': True} if os.name != 'nt' else {}
    subprocess.Popen([sys.executable, __file__, str(root), 'grandchild'], **options)
(root / (role + '.pid')).write_text(str(os.getpid()))
time.sleep(60)
'''


ORPHAN_SCRIPT = '''\
from pathlib import Path
import os
import sys
import time

root = Path(sys.argv[1])
(root / 'child.pid').write_text(str(os.getpid()))
if os.fork():
    os._exit(0)
os.setsid()
(root / 'grandchild.pid').write_text(str(os.getpid()))
time.sleep(60)
'''


def value_worker(value, *, progress):
    progress({'step': 1})
    return {'value': value, 'method': mp.get_start_method(), 'daemon': mp.current_process().daemon}


def log_worker(*, progress):
    print('python-worker-log', flush=True)
    os.write(1, b'native-worker-log\n')
    subprocess.run([sys.executable, '-c', "print('engine-worker-log')"], check=True)
    return 'done'


def failing_worker(kind, *, progress):
    if kind == 'probe':
        from fetchers.errors import MediaProbeError
        raise MediaProbeError('media_unavailable', 'probe', 'sample is unavailable', retryable=True,
                              platform='bilibili', causes=['upstream offline'])
    if kind == 'unpickleable':
        error = ValueError('unpickleable worker error')
        error.detail = lambda: None
        raise error
    if kind == 'exit':
        os._exit(23)
    raise ValueError('worker rejected input')


def large_worker(*, progress):
    return 'x' * 1_000_000


def tree_worker(directory, finish, *, progress):
    root = Path(directory)
    (root / 'worker.pid').write_text(str(os.getpid()))
    options = {'start_new_session': True} if os.name != 'nt' else {}
    subprocess.Popen([sys.executable, str(root / 'tree.py'), directory, 'child'], **options)
    deadline = time.monotonic() + 10
    while not (root / 'grandchild.pid').exists():
        if time.monotonic() >= deadline:
            raise RuntimeError('test descendant failed to start')
        time.sleep(.01)
    pids = [int((root / f'{role}.pid').read_text()) for role in ('worker', 'child', 'grandchild')]
    progress({'pids': pids})
    if finish == 'success':
        return pids
    if finish == 'error':
        raise LookupError('failed with live descendants')
    time.sleep(60)


def conversion_tree_worker(queue, args):
    # Exercise the existing execution boundary with a real process tree.
    tree_worker(args[4], 'wait', progress=lambda data: None)


def conversion_success_tree_worker(queue, args):
    tree_worker(args[4], 'success', progress=lambda data: None)
    queue.put({'success': True, 'outputPath': None, 'logs': []})
    time.sleep(60)


def conversion_log_worker(queue, args):
    log_worker(progress=lambda data: None)
    queue.put({'success': True, 'outputPath': None, 'logs': []})


def resource_limit_worker(timeout_seconds, *, progress):
    import resource
    from converters.executor import _apply_resource_limits

    _apply_resource_limits(timeout_seconds)
    return resource.getrlimit(resource.RLIMIT_CPU)[0]


def conversion_scratch_worker(queue, args):
    with tempfile.TemporaryDirectory(prefix='streamdock-worker-scratch-') as directory:
        with tempfile.TemporaryDirectory(prefix='nested-', dir=directory) as nested:
            Path(nested, 'scratch.bin').write_bytes(b'partial engine data')
            inherited = subprocess.run([sys.executable, '-c',
                                        'import tempfile; print(tempfile.gettempdir())'],
                                       capture_output=True, text=True, check=True)
            Path(args[0]).write_text(json.dumps({
                'scratch': directory, 'nested': nested,
                'inherited': inherited.stdout.strip(),
                'environment': {name: os.environ.get(name) for name in ('TMPDIR', 'TEMP', 'TMP')},
            }), encoding='utf-8')
            time.sleep(60)


def group_worker(directory, *, progress):
    root = Path(directory)
    ready = root / 'group-ready'
    child = subprocess.Popen([sys.executable, '-c',
                              'from pathlib import Path; import signal, sys, time; '
                              'signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                              'Path(sys.argv[1]).touch(); time.sleep(60)', str(ready)])
    (root / 'worker.pid').write_text(str(os.getpid()))
    (root / 'child.pid').write_text(str(child.pid))
    deadline = time.monotonic() + 10
    while not ready.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError('test process-group child failed to start')
        time.sleep(.01)
    return child.pid


def orphan_worker(directory, finish, *, progress):
    root = Path(directory)
    (root / 'worker.pid').write_text(str(os.getpid()))
    progress({'starting': True})
    subprocess.run([sys.executable, str(root / 'orphan.py'), directory], check=True)
    deadline = time.monotonic() + 10
    while not (root / 'grandchild.pid').exists():
        if time.monotonic() >= deadline:
            raise RuntimeError('test orphan failed to start')
        time.sleep(.01)
    (root / 'launcher-exited').touch()
    if finish == 'success':
        return 'done'
    time.sleep(60)


def conversion_orphan_worker(queue, args):
    finish = 'success' if args[1] == 'success.csv' else 'wait'
    orphan_worker(args[4], finish, progress=lambda data: None)
    queue.put({'success': True, 'outputPath': None, 'logs': []})


def is_alive(process):
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.fixture
def tree(tmp_path):
    (tmp_path / 'tree.py').write_text(TREE_SCRIPT, encoding='utf-8')
    (tmp_path / 'orphan.py').write_text(ORPHAN_SCRIPT, encoding='utf-8')
    captured = []
    yield tmp_path, captured
    # Never leak a test process if the production cleanup is broken.
    for path in tmp_path.glob('*.pid'):
        try:
            process = psutil.Process(int(path.read_text()))
            if process not in captured:
                captured.append(process)
        except psutil.NoSuchProcess:
            pass
    for process in captured:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(captured, timeout=2)


def capture_tree(data, captured):
    captured.extend(psutil.Process(pid) for pid in data['pids'])


def assert_tree_stopped(root):
    paths = list(root.glob('*.pid'))
    assert len(paths) == 3, 'fixture must start a worker, child and grandchild'
    live = []
    for path in paths:
        try:
            process = psutil.Process(int(path.read_text()))
            if is_alive(process):
                live.append(process.pid)
        except psutil.NoSuchProcess:
            pass
    assert live == [], f'worker descendants remain alive: {live}'


def test_worker_uses_spawn_and_forwards_progress_and_result():
    from streamdock.processes import run_worker

    updates = []
    result = run_worker(value_worker, (42,), timeout_seconds=10, on_progress=updates.append)
    assert result == {'value': 42, 'method': 'spawn', 'daemon': False}
    assert updates == [{'step': 1}]


def test_worker_redirects_python_native_and_engine_stdout(capfd):
    from streamdock.processes import run_worker

    assert run_worker(log_worker, timeout_seconds=10) == 'done'
    captured = capfd.readouterr()
    assert captured.out == ''
    assert all(log in captured.err for log in ('python-worker-log', 'native-worker-log', 'engine-worker-log'))


def test_conversion_redirects_python_native_and_engine_stdout(capfd, tmp_path):
    from converters import executor

    with patch.object(executor, '_convert_worker', conversion_log_worker):
        result = executor.convert_file_with_timeout(tmp_path / 'sample.csv', 'sample.csv', 'csv', 'json',
                                                   tmp_path, timeout_seconds=10)
    assert result.success, result.error
    captured = capfd.readouterr()
    assert captured.out == ''
    assert all(log in captured.err for log in ('python-worker-log', 'native-worker-log', 'engine-worker-log'))


def test_cli_conversion_accepts_explicit_integer_timeout(tmp_path):
    source = tmp_path / 'report.csv'
    source.write_text('name,score\nAda,42\n', encoding='utf-8')
    output = tmp_path / 'out'

    completed = subprocess.run([sys.executable, '-m', 'streamdock', 'convert', str(source),
                                '--to', 'json', '--output', str(output), '--timeout', '10', '--json'],
                               capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    payload = json.loads(completed.stdout)
    produced = Path(payload['results'][0]['outputs'][0]['path'])
    assert json.loads(produced.read_text(encoding='utf-8')) == [{'name': 'Ada', 'score': '42'}]


@pytest.mark.skipif(os.name == 'nt', reason='Unix CPU resource limits')
@pytest.mark.parametrize(('budget', 'expected_cpu_limit'), [(10.0, 10), (10.25, 11), (.25, 5)])
def test_conversion_cpu_limit_accepts_fractional_budget(monkeypatch, budget, expected_cpu_limit):
    from streamdock.processes import run_worker

    monkeypatch.delenv('STREAMDOCK_CONVERT_CPU_LIMIT_SECONDS', raising=False)
    assert run_worker(resource_limit_worker, (budget,), timeout_seconds=10) == expected_cpu_limit


@pytest.mark.parametrize('finish', ['timeout', 'sigint'])
def test_conversion_engine_scratch_stays_in_parent_owned_workspace(tmp_path, finish):
    from converters import executor

    report = tmp_path / 'scratch-report.json'
    parent_temp_root = tempfile.tempdir
    parent_environment = {name: os.environ.get(name) for name in ('TMPDIR', 'TEMP', 'TMP')}
    interrupted = threading.Event()

    def interrupt_after_scratch_created():
        deadline = time.monotonic() + 10
        while not report.exists() and not interrupted.wait(.01):
            if time.monotonic() >= deadline:
                return
        if not interrupted.is_set():
            signal.raise_signal(signal.SIGINT)

    interrupt_thread = None
    try:
        with tempfile.TemporaryDirectory(prefix='owned-conversion-', dir=tmp_path) as workspace:
            # Also cover legacy callers that pass an output directory which the
            # conversion pipeline has not created yet.
            output = Path(workspace) / 'output'
            with patch.object(executor, '_convert_worker', conversion_scratch_worker):
                if finish == 'sigint':
                    interrupt_thread = threading.Thread(target=interrupt_after_scratch_created)
                    interrupt_thread.start()
                    with pytest.raises(KeyboardInterrupt):
                        executor.convert_file_with_timeout(report, 'sample.csv', 'csv', 'json', output,
                                                           timeout_seconds=10)
                else:
                    result = executor.convert_file_with_timeout(report, 'sample.csv', 'csv', 'json', output,
                                                               timeout_seconds=2)
                    assert not result.success and '超时' in result.error
            data = json.loads(report.read_text(encoding='utf-8'))
        scratch = Path(data['scratch'])
        assert scratch.is_relative_to(output)
        assert Path(data['nested']).is_relative_to(scratch)
        assert data['inherited'] == str(output)
        assert all(value == str(output) for value in data['environment'].values())
        assert not scratch.exists(), 'parent cleanup must remove hard-killed engine scratch'
        assert tempfile.tempdir == parent_temp_root
        assert {name: os.environ.get(name) for name in parent_environment} == parent_environment
    finally:
        interrupted.set()
        if interrupt_thread is not None:
            interrupt_thread.join(1)
        if report.exists():
            # The RED run must not leave the system-temp leak it reproduces.
            shutil.rmtree(json.loads(report.read_text(encoding='utf-8'))['scratch'], ignore_errors=True)


@pytest.mark.skipif(not hasattr(os, 'killpg'), reason='POSIX process-group cleanup')
def test_worker_stops_owned_group_when_tree_discovery_misses_child(tree):
    from streamdock import processes

    root, captured = tree
    # A real process group provides a fallback when ancestry inspection misses
    # a child between snapshots; the parent must still stop that process.
    with patch.object(processes._ProcessTree, 'capture', return_value=None):
        pid = processes.run_worker(group_worker, (str(root),), timeout_seconds=10)
    try:
        assert not is_alive(psutil.Process(pid)), 'worker process-group child remains alive'
    except psutil.NoSuchProcess:
        pass


def test_worker_reraises_original_exception():
    from streamdock.processes import run_worker

    with pytest.raises(ValueError, match='worker rejected input'):
        run_worker(failing_worker, ('value',), timeout_seconds=10)


def test_worker_wraps_unpickleable_exception():
    from streamdock.processes import run_worker

    with pytest.raises(RuntimeError, match='unpickleable worker error'):
        run_worker(failing_worker, ('unpickleable',), timeout_seconds=10)


def test_worker_preserves_typed_media_error_fields():
    from fetchers.errors import MediaProbeError
    from streamdock.processes import run_worker

    with pytest.raises(MediaProbeError, match='sample is unavailable') as raised:
        run_worker(failing_worker, ('probe',), timeout_seconds=10)
    assert raised.value.code == 'media_unavailable'
    assert raised.value.stage == 'probe'
    assert raised.value.retryable is True
    assert raised.value.platform == 'bilibili'
    assert raised.value.causes == ['upstream offline']


def test_worker_reports_abrupt_exit():
    from streamdock.processes import run_worker

    with pytest.raises(RuntimeError, match='23'):
        run_worker(failing_worker, ('exit',), timeout_seconds=10)


def test_worker_drains_large_result_before_join():
    from streamdock.processes import run_worker

    result = run_worker(large_worker, timeout_seconds=10)
    assert len(result) == 1_000_000


@pytest.mark.parametrize('finish', ['success', 'error'])
def test_worker_cleans_descendants_after_result_or_exception(tree, finish):
    from streamdock.processes import run_worker

    root, captured = tree
    if finish == 'error':
        with pytest.raises(LookupError, match='live descendants'):
            run_worker(tree_worker, (str(root), finish), timeout_seconds=10,
                       on_progress=lambda data: capture_tree(data, captured))
    else:
        assert len(run_worker(tree_worker, (str(root), finish), timeout_seconds=10,
                              on_progress=lambda data: capture_tree(data, captured))) == 3
    assert_tree_stopped(root)


def test_worker_timeout_cleans_detached_children_and_grandchildren(tree):
    from streamdock.processes import run_worker

    root, captured = tree
    with pytest.raises(TimeoutError):
        run_worker(tree_worker, (str(root), 'wait'), timeout_seconds=2,
                   on_progress=lambda data: capture_tree(data, captured))
    assert_tree_stopped(root)


def test_worker_sigint_cleans_detached_children_and_grandchildren(tree):
    from streamdock.processes import run_worker

    root, captured = tree

    def interrupt(data):
        capture_tree(data, captured)
        signal.raise_signal(signal.SIGINT)

    with pytest.raises(KeyboardInterrupt):
        run_worker(tree_worker, (str(root), 'wait'), timeout_seconds=10, on_progress=interrupt)
    assert_tree_stopped(root)


def test_conversion_sigint_cleans_worker_and_detached_descendants(tree):
    from converters import executor

    root, captured = tree
    context = mp.get_context('spawn')
    real_queue = context.Queue

    # Queue.get is the exact parent blocking boundary that Ctrl+C interrupts.
    class InterruptingQueue:
        def __init__(self):
            self.queue = real_queue(maxsize=1)

        def __getattr__(self, name):
            return getattr(self.queue, name)

        def get(self, *args, **kwargs):
            deadline = time.monotonic() + 10
            while not (root / 'grandchild.pid').exists():
                if time.monotonic() >= deadline:
                    raise AssertionError('fixture did not start')
                time.sleep(.01)
            signal.raise_signal(signal.SIGINT)

    queue = InterruptingQueue()
    # Pass the real Queue to the child; only the parent's get is interrupted.
    real_process = context.Process

    def process_factory(*args, **kwargs):
        worker_args = list(kwargs['args'])
        worker_args[worker_args.index(queue)] = queue.queue
        kwargs['args'] = tuple(worker_args)
        return real_process(*args, **kwargs)

    with patch.object(executor.mp, 'get_context', return_value=context), \
         patch.object(context, 'Queue', return_value=queue), \
         patch.object(context, 'Process', side_effect=process_factory), \
         patch.object(executor, '_convert_worker', conversion_tree_worker):
        with pytest.raises(KeyboardInterrupt):
            executor.convert_file_with_timeout(root / 'sample.csv', 'sample.csv', 'csv', 'json', root,
                                               timeout_seconds=10)
    assert_tree_stopped(root)


def test_conversion_timeout_cleans_detached_descendants(tree):
    from converters import executor

    root, captured = tree
    with patch.object(executor, '_convert_worker', conversion_tree_worker):
        result = executor.convert_file_with_timeout(root / 'sample.csv', 'sample.csv', 'csv', 'json', root,
                                                   timeout_seconds=2)
    assert not result.success
    assert '超时' in result.error
    assert_tree_stopped(root)


def test_conversion_success_cleans_detached_descendants(tree):
    from converters import executor

    root, captured = tree
    with patch.object(executor, '_convert_worker', conversion_success_tree_worker):
        result = executor.convert_file_with_timeout(root / 'sample.csv', 'sample.csv', 'csv', 'json', root,
                                                   timeout_seconds=10)
    assert result.success, result.error
    assert_tree_stopped(root)


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux orphan adoption regression')
@pytest.mark.parametrize('finish', ['success', 'timeout'])
def test_worker_cleans_orphan_from_exited_launcher(tree, finish):
    from streamdock.processes import run_worker

    root, captured = tree

    def await_launcher_exit(data):
        # A progress consumer can occupy the parent while an engine's launcher
        # exits. Cleanup must still discover the reparented, detached process.
        deadline = time.monotonic() + 10
        while not (root / 'launcher-exited').exists():
            if time.monotonic() >= deadline:
                raise AssertionError('fixture launcher did not exit')
            time.sleep(.01)

    if finish == 'success':
        assert run_worker(orphan_worker, (str(root), finish), timeout_seconds=10,
                          on_progress=await_launcher_exit) == 'done'
    else:
        with pytest.raises(TimeoutError):
            run_worker(orphan_worker, (str(root), finish), timeout_seconds=2,
                       on_progress=await_launcher_exit)
    assert_tree_stopped(root)


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux orphan adoption regression')
@pytest.mark.parametrize('finish', ['success', 'timeout'])
def test_conversion_cleans_orphan_from_exited_launcher(tree, finish):
    from converters import executor

    root, captured = tree
    with patch.object(executor, '_convert_worker', conversion_orphan_worker):
        result = executor.convert_file_with_timeout(root / 'sample.csv', f'{finish}.csv', 'csv', 'json', root,
                                                   timeout_seconds=10 if finish == 'success' else 2)
    assert result.success is (finish == 'success'), result.error
    if finish == 'timeout':
        assert '超时' in result.error
    assert_tree_stopped(root)
