"""GitHub Releases updater for the packaged Windows application."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_REPOSITORY = 'threfire/ChipView'
API_ROOT = 'https://api.github.com/repos/'
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024


class GitHubUpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    sha256: str
    notes: str = ''


def _version_tuple(value):
    value = str(value).strip().lstrip('vV')
    match = re.match(r'^(\d+(?:\.\d+){1,3})(?:[-+].*)?$', value)
    if not match:
        raise GitHubUpdateError(f'无效的版本号：{value}')
    return tuple(int(part) for part in match.group(1).split('.'))


def _request(url, *, accept='application/vnd.github+json', timeout=12):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname or not (
            parsed.hostname == 'github.com' or parsed.hostname.endswith('.github.com') or
            parsed.hostname.endswith('.githubusercontent.com')):
        raise GitHubUpdateError('更新地址不是受信任的 HTTPS GitHub 地址')
    request = urllib.request.Request(url, headers={
        'Accept': accept,
        'User-Agent': 'ChipView-Updater',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
        final = urllib.parse.urlparse(response.geturl())
        if final.scheme != 'https' or not final.hostname or not (
                final.hostname == 'github.com' or final.hostname.endswith('.github.com') or
                final.hostname.endswith('.githubusercontent.com')):
            response.close()
            raise GitHubUpdateError('GitHub 将请求重定向到未受信任的地址')
        return response
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise GitHubUpdateError('GitHub 仓库当前没有公开的 latest Release，需先发布带 ChipView.exe 的版本') from exc
        raise GitHubUpdateError(f'GitHub 返回 HTTP {exc.code}') from exc
    except GitHubUpdateError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubUpdateError(f'连接 GitHub 失败：{exc}') from exc


def check_latest_release(repository=DEFAULT_REPOSITORY):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise GitHubUpdateError('GitHub 仓库名称无效')
    url = API_ROOT + repository + '/releases/latest'
    try:
        with _request(url) as response:
            release = json.loads(response.read(2 * 1024 * 1024).decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GitHubUpdateError(f'GitHub Release 信息无法解析：{exc}') from exc
    tag = release.get('tag_name', '')
    _version_tuple(tag)
    assets = release.get('assets', [])
    asset = next((item for item in assets if item.get('name', '').casefold() == 'chipview.exe'), None)
    if not asset:
        raise GitHubUpdateError(f"Release {tag or '未知版本'} 中没有 ChipView.exe")
    digest = str(asset.get('digest') or '').lower()
    match = re.fullmatch(r'(?:sha256:)?([0-9a-f]{64})', digest)
    if match:
        digest = match.group(1)
    else:
        sidecar = next((item for item in assets if item.get('name', '').casefold() in
                        ('chipview.exe.sha256', 'sha256sums.txt')), None)
        if not sidecar:
            raise GitHubUpdateError('Release 缺少可信的 SHA-256 摘要，已拒绝安装')
        with _request(sidecar.get('browser_download_url', ''), accept='application/octet-stream') as response:
            data = response.read(64 * 1024).decode('ascii', errors='replace')
        hash_match = re.search(r'(?i)\b([0-9a-f]{64})\b(?:\s+\*?ChipView\.exe)?', data)
        if not hash_match:
            raise GitHubUpdateError('Release 的 SHA-256 摘要文件格式无效')
        digest = hash_match.group(1).lower()
    download_url = asset.get('browser_download_url', '')
    parsed = urllib.parse.urlparse(download_url)
    if parsed.scheme != 'https' or not parsed.hostname or not (
            parsed.hostname == 'github.com' or parsed.hostname.endswith('.github.com') or
            parsed.hostname.endswith('.githubusercontent.com')):
        raise GitHubUpdateError('Release EXE 下载地址无效')
    return Release(tag, download_url, digest, str(release.get('body') or ''))


def is_newer(candidate, current):
    return _version_tuple(candidate) > _version_tuple(current)


def download_release(release, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.part')
    digest = hashlib.sha256()
    received = 0
    try:
        with _request(release.url, accept='application/octet-stream', timeout=30) as response, temporary.open('wb') as output:
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                received += len(block)
                if received > MAX_DOWNLOAD_BYTES:
                    raise GitHubUpdateError('更新文件超过 512 MB，已中止下载')
                digest.update(block)
                output.write(block)
        if received == 0:
            raise GitHubUpdateError('下载的更新文件为空')
        if digest.hexdigest().lower() != release.sha256.lower():
            raise GitHubUpdateError('下载文件 SHA-256 校验失败，已拒绝安装')
        os.replace(temporary, destination)
        return destination
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def launch_update_helper(downloaded_exe, current_exe=None, parent_pid=None, update_directory=None):
    if sys.platform != 'win32':
        raise GitHubUpdateError('在线替换目前仅支持 Windows 发布版')
    current_exe = Path(current_exe or sys.executable).resolve()
    downloaded_exe = Path(downloaded_exe).resolve()
    if not current_exe.is_file() or not downloaded_exe.is_file():
        raise GitHubUpdateError('找不到当前程序或已验证的更新文件')
    if not getattr(sys, 'frozen', False):
        raise GitHubUpdateError('源码运行模式不支持自动替换，请从 GitHub Releases 下载 EXE')
    update_directory = Path(update_directory or downloaded_exe.parent)
    update_directory.mkdir(parents=True, exist_ok=True)
    helper = update_directory / 'apply_update.ps1'

    def quote(value):
        return "'" + str(value).replace("'", "''") + "'"

    wait_pid = int(parent_pid or os.getpid())
    script = f'''$ErrorActionPreference = 'Stop'
$WaitPid = {wait_pid}
$CurrentExe = {quote(current_exe)}
$NewExe = {quote(downloaded_exe)}
$StagedExe = $CurrentExe + '.new'
$BackupExe = $CurrentExe + '.previous'
try {{
    try {{ Wait-Process -Id $WaitPid -Timeout 120 -ErrorAction Stop }} catch {{
        if (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) {{ throw '等待 ChipView 退出超时' }}
    }}
    if (-not (Test-Path -LiteralPath $NewExe -PathType Leaf)) {{ throw '更新文件不存在' }}
    Copy-Item -LiteralPath $NewExe -Destination $StagedExe -Force
    if (Test-Path -LiteralPath $BackupExe) {{
        $BackupExe = $CurrentExe + '.previous.' + (Get-Date -Format 'yyyyMMddHHmmss')
    }}
    Move-Item -LiteralPath $CurrentExe -Destination $BackupExe
    try {{
        Move-Item -LiteralPath $StagedExe -Destination $CurrentExe
        $started = Start-Process -FilePath $CurrentExe -PassThru
        $deadline = (Get-Date).AddSeconds(60)
        $ready = $false
        do {{
            Start-Sleep -Milliseconds 400
            $started.Refresh()
            if ($started.HasExited) {{ throw '新版本启动失败' }}
            # PyInstaller 单文件版由子进程创建 Tk 主窗口。
            $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($started.Id)" |
                Where-Object {{ $_.ExecutablePath -eq $CurrentExe }} | Select-Object -ExpandProperty ProcessId)
            foreach ($processId in (@($started.Id) + $children)) {{
                $gui = Get-Process -Id $processId -ErrorAction SilentlyContinue
                if ($gui -and $gui.MainWindowHandle -ne 0 -and $gui.MainWindowTitle -like 'ChipView*' -and $gui.Responding) {{
                    $ready = $true
                }}
            }}
        }} until ($ready -or (Get-Date) -gt $deadline)
        if (!$ready) {{ throw '新版本主窗口未就绪' }}
        Remove-Item -LiteralPath $BackupExe -Force -ErrorAction SilentlyContinue
    }} catch {{
        if ($started -and !$started.HasExited) {{
            foreach ($childId in $children) {{
                $child = Get-Process -Id $childId -ErrorAction SilentlyContinue
                if ($child -and $child.Path -eq $CurrentExe) {{ Stop-Process -InputObject $child -Force }}
            }}
            if (!$started.WaitForExit(5000)) {{ $started.Kill(); $started.WaitForExit() }}
        }}
        if (Test-Path -LiteralPath $CurrentExe) {{ Remove-Item -LiteralPath $CurrentExe -Force }}
        if (Test-Path -LiteralPath $BackupExe) {{ Move-Item -LiteralPath $BackupExe -Destination $CurrentExe }}
        if (Test-Path -LiteralPath $StagedExe) {{ Remove-Item -LiteralPath $StagedExe -Force }}
        Start-Process -FilePath $CurrentExe
        throw
    }}
}} catch {{
    Add-Content -LiteralPath (Join-Path (Split-Path -Parent $CurrentExe) 'update-error.log') -Value $_.ToString()
}}
'''
    helper.write_text(script, encoding='utf-8-sig')
    flags = getattr(subprocess, 'DETACHED_PROCESS', 0x00000008) | getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
    try:
        subprocess.Popen(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
                          '-File', str(helper)], cwd=str(current_exe.parent), creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
    except OSError as exc:
        raise GitHubUpdateError(f'无法启动更新辅助程序：{exc}') from exc
