from __future__ import annotations

from math import ceil
import multiprocessing as mp
import os
import tempfile
import time
from pathlib import Path
from queue import Empty

from streamdock.processes import _cleanup_signals, _configure_worker, _ProcessTree

from .engine_limits import conversion_engine_slot
from .models import ConversionResult
from .pipeline import convert_file


def _apply_resource_limits(timeout_seconds: float) -> None:
    """Apply hard Unix child-process limits before invoking conversion engines."""
    try:
        import resource
    except ImportError:  # pragma: no cover - Windows fallback
        return
    limits = (
        (getattr(resource, 'RLIMIT_CPU', None), max(5, ceil(float(os.getenv('STREAMDOCK_CONVERT_CPU_LIMIT_SECONDS', str(timeout_seconds)))))),
        (getattr(resource, 'RLIMIT_AS', None), max(256, int(os.getenv('STREAMDOCK_CONVERT_MEMORY_LIMIT_MB', '4096'))) * 1024 * 1024),
        (getattr(resource, 'RLIMIT_FSIZE', None), max(16, int(os.getenv('STREAMDOCK_CONVERT_OUTPUT_LIMIT_MB', '2048'))) * 1024 * 1024),
    )
    for resource_key, value in limits:
        if resource_key is None:
            continue
        try:
            current_soft, current_hard = resource.getrlimit(resource_key)
            hard = value if current_hard < 0 else min(value, current_hard)
            resource.setrlimit(resource_key, (min(value, hard), hard))
        except (OSError, ValueError):
            continue


def _convert_worker(queue, args: tuple[str, str, str, str, str, str, int | None, dict | None, dict | None, float]) -> None:
    input_path, input_name, source, target, output_dir, naming_strategy, image_quality, media_options, archive_options, timeout_seconds = args
    try:
        _apply_resource_limits(timeout_seconds)
        result = convert_file(
            Path(input_path),
            input_name,
            source,
            target,
            Path(output_dir),
            naming_strategy=naming_strategy,
            image_quality=image_quality,
            media_options=media_options,
            archive_options=archive_options,
        )
        queue.put(result.to_dict())
    except BaseException as exc:  # pragma: no cover - process boundary guard
        queue.put({'success': False, 'outputPath': None, 'logs': [], 'error': str(exc), 'vendorRecommendations': []})


def _conversion_worker_entry(worker, queue, args, connection) -> None:
    try:
        _configure_worker()
        # The CLI parent owns this output workspace and removes it even when
        # the worker is killed before an engine's temporary context can exit.
        temporary_root = Path(args[4]).resolve()
        temporary_root.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(temporary_root)
        os.environ.update({name: str(temporary_root) for name in ('TMPDIR', 'TEMP', 'TMP')})
        worker(queue, args)
    finally:
        # A live ownership root lets the parent find descendants even after
        # the conversion result has crossed the queue's feeder thread.
        try:
            connection.recv()
        except EOFError:
            pass
        finally:
            connection.close()


def _terminate_process_tree(process: mp.Process, grace_seconds: float = 1, *, tree=None) -> None:
    if tree is not None:
        tree.stop(grace_seconds)
    elif process.is_alive():
        _ProcessTree(process.pid).stop(grace_seconds)
    process.join(grace_seconds)


def convert_file_with_timeout(
    input_path: Path,
    input_name: str,
    source: str,
    target: str,
    output_dir: Path,
    *,
    timeout_seconds: float,
    naming_strategy: str = 'append',
    image_quality: int | None = None,
    media_options: dict | None = None,
    archive_options: dict | None = None,
) -> ConversionResult:
    context = mp.get_context('spawn')
    queue = context.Queue(maxsize=1)
    parent, child = context.Pipe()
    process = None
    tree = None
    started = False
    try:
        with conversion_engine_slot(source, target) as (engine, limit):
            process = context.Process(
                target=_conversion_worker_entry,
                args=(_convert_worker, queue, (str(input_path), input_name, source, target, str(output_dir), naming_strategy, image_quality, media_options, archive_options, timeout_seconds), child),
                daemon=False,
            )
            process.start()
            started = True
            tree = _ProcessTree(process.pid)
            child.close()
            try:
                # Drain the IPC payload before join. Joining first can deadlock
                # when multiprocessing's feeder thread is flushing a large result.
                deadline = time.monotonic() + max(0, timeout_seconds)
                data = None
                while time.monotonic() < deadline:
                    tree.capture()
                    try:
                        data = queue.get(timeout=min(.2, max(.001, deadline - time.monotonic())))
                        break
                    except Empty:
                        if not process.is_alive():
                            break
            except Empty:
                data = None
            if data is None and process.is_alive():
                return ConversionResult(False, error=f'转换超时（{timeout_seconds} 秒），已终止任务')
            if data is None:
                if process.exitcode and process.exitcode < 0:
                    return ConversionResult(False, error=f'{engine} 转换子进程异常退出（信号 {-process.exitcode}）；请检查原生引擎日志及资源限制')
                return ConversionResult(False, error='转换子进程未返回结果')
            data.setdefault('logs', [])
            data['logs'] = [f'引擎并发槽：{engine} {limit}', *list(data['logs'])]
    except RuntimeError as exc:
        return ConversionResult(False, error=str(exc))
    finally:
        with _cleanup_signals():
            try:
                if started:
                    _terminate_process_tree(process, tree=tree)
            finally:
                parent.close()
                child.close()
                queue.close()
                queue.join_thread()
                if process is not None:
                    process.close()
    return ConversionResult(
        bool(data.get('success')),
        output_path=Path(data['outputPath']) if data.get('outputPath') else None,
        logs=list(data.get('logs') or []),
        error=data.get('error'),
        vendor_recommendations=list(data.get('vendorRecommendations') or []),
        validation=dict(data.get('validation') or {}) or None,
    )
