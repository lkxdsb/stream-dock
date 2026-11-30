"""Isolated CLI work with a parent-owned process tree and progress channel."""

from __future__ import annotations

from contextlib import contextmanager
import multiprocessing as mp
import os
import pickle
import signal
import sys
import time
from typing import Any, Callable

import psutil


def _configure_worker() -> None:
    """Keep engine logs and orphaned descendants inside the worker boundary."""
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(os, 'setsid'):
        try:
            os.setsid()
        except OSError:
            pass
    if sys.platform.startswith('linux'):
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl.argtypes = [ctypes.c_int, *([ctypes.c_ulong] * 4)]
        libc.prctl.restype = ctypes.c_int
        # PR_SET_CHILD_SUBREAPER: an exited launcher's orphaned descendants
        # become our children, including those that started a new session.
        if libc.prctl(36, 1, 0, 0, 0) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))


@contextmanager
def _cleanup_signals():
    """A second Ctrl+C must not interrupt disposal of an owned process tree."""
    previous = None
    try:
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # signal handlers can only be changed in the main thread.
        pass
    try:
        yield
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)


class _ProcessTree:
    """Retain psutil identities before processes can exit or be reparented."""

    def __init__(self, pid: int):
        self.pid = pid
        self.processes: dict[int, psutil.Process] = {}
        try:
            root = psutil.Process(pid)
            self.processes[pid] = root
        except psutil.NoSuchProcess:
            pass

    def capture(self) -> None:
        for process in list(self.processes.values()):
            try:
                # children() and signalling both check PID reuse against the
                # creation identity retained by the original Process object.
                for child in process.children(recursive=True):
                    self.processes.setdefault(child.pid, child)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    def _signal_group(self, action: str) -> None:
        if not hasattr(os, 'killpg'):
            return
        root = self.processes.get(self.pid)
        try:
            # Never signal the parent's group or a reused root PID. Only the
            # worker's own session/group can contain unobserved engine children.
            if (root is not None and root.is_running()
                    and os.getpgid(self.pid) == self.pid and os.getsid(self.pid) == self.pid):
                # Retain group members as well so a child ignoring SIGTERM is
                # still awaited and killed after its ownership root exits.
                for process in psutil.process_iter():
                    try:
                        if os.getpgid(process.pid) == self.pid:
                            self.processes.setdefault(process.pid, process)
                    except (OSError, psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                os.killpg(self.pid, signal.SIGTERM if action == 'terminate' else signal.SIGKILL)
        except (OSError, psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    def stop(self, grace_seconds: float = 1) -> None:
        self.capture()
        for action in ('terminate', 'kill'):
            self.capture()
            self._signal_group(action)
            for process in list(self.processes.values()):
                try:
                    getattr(process, action)()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            deadline = time.monotonic() + grace_seconds
            while True:
                alive = []
                for process in self.processes.values():
                    try:
                        if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                            alive.append(process)
                    except psutil.NoSuchProcess:
                        pass
                if not alive:
                    return
                if time.monotonic() >= deadline:
                    break
                time.sleep(.02)
        raise RuntimeError('Unable to stop worker processes: ' + ', '.join(str(item.pid) for item in alive))


def _restore_exception(exception_type, args, attributes):
    # RuntimeError subclasses often require more constructor arguments than
    # BaseException.args records. Their saved state still round-trips intact.
    exception = BaseException.__new__(exception_type)
    BaseException.__init__(exception, *args)
    exception.__dict__.update(attributes)
    return exception


class _ExceptionState:
    def __init__(self, exception):
        self.exception = exception

    def __reduce__(self):
        exception = self.exception
        return _restore_exception, (type(exception), exception.args, exception.__dict__)


def _worker_main(connection, function: Callable[..., Any], args: tuple) -> None:
    try:
        # Redirect the descriptor as well as Python's stream so native engines
        # and subprocesses cannot write into the parent's JSON stdout.
        _configure_worker()

        def progress(data):
            connection.send(('progress', data))

        try:
            result = function(*args, progress=progress)
            connection.send(('result', result))
        except BaseException as exc:
            try:
                encoded = pickle.dumps(exc)
                pickle.loads(encoded)  # Some exception constructors cannot round-trip.
            except BaseException:
                try:
                    encoded = pickle.dumps(_ExceptionState(exc))
                    pickle.loads(encoded)
                except BaseException:
                    encoded = pickle.dumps(RuntimeError(f'{type(exc).__name__}: {exc}'))
            connection.send(('exception', encoded))

        # Keep the ownership root alive after a result, including exceptions.
        # The parent can then capture detached descendants before stopping it.
        try:
            connection.recv()
        except EOFError:
            pass
    finally:
        connection.close()


def run_worker(
    function: Callable[..., Any],
    args: tuple = (),
    *,
    timeout_seconds: float,
    on_progress: Callable[[Any], None] | None = None,
) -> Any:
    """Call ``function(*args, progress=callback)`` in a non-daemon spawn worker.

    Progress callbacks execute in the parent. Results and pickleable exceptions
    retain their types; timeouts and cancellation raise after tree cleanup.
    """
    context = mp.get_context('spawn')
    parent, child = context.Pipe(duplex=True)
    process = context.Process(target=_worker_main, args=(child, function, args), daemon=False)
    tree = None
    started = False
    deadline = time.monotonic() + max(0, timeout_seconds)
    try:
        process.start()
        started = True
        tree = _ProcessTree(process.pid)
        child.close()
        while True:
            tree.capture()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f'Worker timed out after {timeout_seconds} seconds')
            if parent.poll(min(.05, remaining)):
                try:
                    kind, data = parent.recv()
                except EOFError:
                    process.join(.1)
                    raise RuntimeError(f'Worker exited without a result (exit code {process.exitcode})') from None
                if kind == 'progress':
                    if on_progress is not None:
                        on_progress(data)
                elif kind == 'result':
                    return data
                elif kind == 'exception':
                    raise pickle.loads(data)
                else:
                    raise RuntimeError(f'Unknown worker message: {kind}')
            elif not process.is_alive():
                process.join()
                raise RuntimeError(f'Worker exited without a result (exit code {process.exitcode})')
    finally:
        with _cleanup_signals():
            try:
                if started:
                    if tree is None:
                        tree = _ProcessTree(process.pid)
                    tree.stop()
            finally:
                parent.close()
                child.close()
                if started:
                    process.join(1)
                process.close()
