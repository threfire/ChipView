"""MDK-ARM / Keil µVision 5 command line build helpers."""

import locale
import os
from pathlib import Path
import shutil
import subprocess


def find_uv4():
    candidates = [os.environ.get('KEIL_UVISION5'), shutil.which('UV4.exe')]
    for root in (Path(os.environ.get('ProgramFiles', r'C:\Program Files')),
                 Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')),
                 Path('C:/Keil_v5'), Path('D:/Keil5')):
        candidates.extend((root / 'Keil_v5/UV4/UV4.exe', root / 'UV4/UV4.exe'))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    return ''


def build_command(uv4, project_file, target, log_file):
    return [str(uv4), '-b', str(project_file), '-t', str(target), '-o', str(log_file), '-j0']


def build_status(returncode):
    # µVision distinguishes a completed build with warnings from compile errors.
    return {0: 'success', 1: 'warning'}.get(returncode, 'error')


def _decode_build_output(data):
    if isinstance(data, str):
        return data
    if not data:
        return ''
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16', errors='replace')
    for encoding in ('utf-8-sig', locale.getpreferredencoding(False), 'gb18030'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


def run_build(command, cwd, log_file):
    log_file = Path(log_file)
    # 避免 Keil 启动失败时误显示上次的构建日志。
    log_file.unlink(missing_ok=True)
    result = subprocess.run(command, cwd=str(cwd), capture_output=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        log = _decode_build_output(log_file.read_bytes())
    except FileNotFoundError:
        log = ''
    except OSError as exc:
        log = f'无法读取 Keil 构建日志 {log_file}：{exc}'
    output = [_decode_build_output(data).replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')
              for data in (log, result.stdout, result.stderr) if data]
    return result.returncode, '\n'.join(output)
