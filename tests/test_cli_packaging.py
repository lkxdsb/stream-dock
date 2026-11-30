from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_wheel_runs_formats_and_conversion_outside_checkout(tmp_path):
    wheels = tmp_path / 'wheels'
    build = subprocess.run(
        [sys.executable, '-m', 'pip', '--disable-pip-version-check', '--no-cache-dir', 'wheel',
         '--no-deps', '--no-build-isolation', '--wheel-dir', str(wheels), str(ROOT)],
        capture_output=True, text=True, timeout=60,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    wheel = next(wheels.glob('streamdock-*.whl'))
    site = tmp_path / 'installed'
    install = subprocess.run(
        [sys.executable, '-m', 'pip', '--disable-pip-version-check', '--no-cache-dir', 'install',
         '--no-deps', '--target', str(site), str(wheel)], capture_output=True, text=True, timeout=30,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    env = {**os.environ, 'PYTHONPATH': str(site),
           'STREAMDOCK_TASK_STORAGE_PATH': str(tmp_path / 'unwanted-tasks.sqlite3')}
    for command in ('sd', 'streamdock'):
        command_path = site / ('Scripts' if os.name == 'nt' else 'bin') / command
        if os.name == 'nt':
            command_path = command_path.with_suffix('.exe')
        assert command_path.is_file()
    formats = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'formats', '--from', 'png', '--json'],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15,
    )
    assert formats.returncode == 0, formats.stderr
    assert any(item['target'] == 'webp' for item in json.loads(formats.stdout)['results'])
    source = tmp_path / '中文 数据.csv'
    source.write_text('name,value\nStreamDock,42\n', encoding='utf-8')
    converted = subprocess.run(
        [sys.executable, '-m', 'streamdock', str(source), '--to', 'json', '--output',
         str(tmp_path / 'out'), '--json'], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert converted.returncode == 0, converted.stdout + converted.stderr
    result = json.loads(converted.stdout)
    output = Path(result['results'][0]['outputs'][0]['path'])
    rows = json.loads(output.read_text(encoding='utf-8'))
    assert rows == [{'name': 'StreamDock', 'value': '42'}]
    assert not (tmp_path / 'unwanted-tasks.sqlite3').exists()
