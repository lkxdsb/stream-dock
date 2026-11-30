"""Publish validated CLI products without replacing competing output files."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import shutil
import signal


@contextmanager
def defer_sigint():
    """Let a short publication commit record cancellation without losing metadata."""
    state = {'interrupted': False}
    def record_interrupt(signum, frame):
        state['interrupted'] = True
    previous = None
    installed = False
    try:
        previous = signal.signal(signal.SIGINT, record_interrupt)
        installed = True
    except ValueError:
        pass
    try:
        yield state
    finally:
        if installed:
            signal.signal(signal.SIGINT, previous)


def _remove_owned_empty_directory(path, identity):
    try:
        current = path.stat()
        if (current.st_dev, current.st_ino) == identity:
            path.rmdir()
    except OSError:
        pass


def _copy_exclusively(source, destination):
    identity = None
    try:
        with destination.open('xb') as output:
            state = os.fstat(output.fileno())
            identity = state.st_dev, state.st_ino
            with source.open('rb') as input_file:
                shutil.copyfileobj(input_file, output)
        shutil.copystat(source, destination)
    except BaseException:
        if identity is not None:
            try:
                current = destination.stat()
                if (current.st_dev, current.st_ino) == identity:
                    destination.unlink()
            except OSError:
                pass
        raise


def publish_no_replace(source: Path, destination: Path) -> None:
    """Move a complete same-filesystem product, raising if its name is taken."""
    source, destination = Path(source), Path(destination)
    if source.is_symlink():
        raise ValueError('不能发布符号链接产物')
    if source.is_dir():
        if os.name == 'nt':
            # Windows rename refuses to replace any existing destination.
            source.rename(destination)
        else:
            # Reserving an empty directory atomically excludes competing names.
            # POSIX rename can replace that empty reservation in one operation.
            destination.mkdir()
            state = destination.stat()
            try:
                source.replace(destination)
            except BaseException:
                _remove_owned_empty_directory(destination, (state.st_dev, state.st_ino))
                raise
        return
    try:
        os.link(source, destination)
    except OSError as error:
        if error.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS}:
            raise
        _copy_exclusively(source, destination)
    source.unlink()
