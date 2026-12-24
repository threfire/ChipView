"""CMake preset build helpers."""

import locale
from pathlib import Path
import shutil
import subprocess


def find_cmake(build_directory=None):
    if build_directory:
        cache_file = Path(build_directory) / 'CMakeCache.txt'
        try:
            for line in cache_file.read_text(encoding='utf-8', errors='replace').splitlines():
                if line.startswith('CMAKE_COMMAND:') and '=' in line:
                    cached_command = Path(line.split('=', 1)[1].strip())
                    if (cached_command.is_absolute() and cached_command.name.lower() in ('cmake.exe', 'cmake')
                            and cached_command.is_file()):
                        return str(cached_command.resolve())
                    break
        except OSError:
            pass
    return shutil.which('cmake') or ''


def build_command(cmake, preset):
    return [str(cmake), '--build', '--preset', str(preset), '--parallel']


def configure_command(cmake, preset):
    return [str(cmake), '--preset', str(preset)]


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


def run_build(command, cwd):
    result = subprocess.run(command, cwd=str(cwd), capture_output=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    output = [_decode_build_output(data).replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')
              for data in (result.stdout, result.stderr) if data]
    return result.returncode, '\n'.join(output)
