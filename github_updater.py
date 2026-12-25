"""GitHub Releases updater for the packaged Windows application."""
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_REPOSITORY = 'threfire/ChipView'
API_ROOT = 'https://api.github.com/repos/'
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024


class GitHubUpdateError(RuntimeError):
    pass


class DownloadInterrupted(GitHubUpdateError):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    sha256: str
    notes: str = ''
    size: int = 0


@dataclass(frozen=True)
class DownloadProgress:
    received: int
    total: int
    speed: float
    verifying: bool = False


def _size(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _version_tuple(value):
    value = str(value).strip().lstrip('vV')
    match = re.match(r'^(\d+(?:\.\d+){1,3})(?:[-+].*)?$', value)
    if not match:
        raise GitHubUpdateError(f'无效的版本号：{value}')
    return tuple(int(part) for part in match.group(1).split('.'))


def _request(url, *, accept='application/vnd.github+json', timeout=12, offset=0):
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
    if offset:
        request.add_header('Range', f'bytes={offset}-')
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
        if offset and exc.code == 416:
            exc.close()
            return _request(url, accept=accept, timeout=timeout)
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
    return Release(tag, download_url, digest, str(release.get('body') or ''), _size(asset.get('size')))


def is_newer(candidate, current):
    return _version_tuple(candidate) > _version_tuple(current)


def download_release(release, destination, *, progress=None, cancel=None):
    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise GitHubUpdateError('已取消下载')

    check_cancel()
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    resumable = 0 < release.size <= MAX_DOWNLOAD_BYTES and re.fullmatch('[0-9a-fA-F]{64}', release.sha256)
    suffix = f'.{release.sha256}.part' if resumable else '.part'
    temporary = destination.with_name(destination.name + suffix)
    digest = hashlib.sha256()
    received = temporary.stat().st_size if resumable and temporary.is_file() else 0
    if received >= release.size:
        received = 0
    def interrupted():
        return DownloadInterrupted(f'网络中断，已保留 {received / 1048576:.2f} MiB。重试时将尝试续传。')

    try:
        try:
            stream = _request(release.url, accept='application/octet-stream', timeout=30, offset=received)
        except (GitHubUpdateError, HTTPException, OSError) as exc:
            check_cancel()
            if received:
                raise interrupted() from exc
            raise
        with stream as response:
            headers = getattr(response, 'headers', {})
            if getattr(response, 'status', 200) == 206:
                expected = f'bytes {received}-{release.size - 1}/{release.size}'
                if not received or headers.get('Content-Range') != expected:
                    raise GitHubUpdateError('服务器返回的续传范围不符，请重新下载')
            else:
                received = 0
            total = release.size or _size(headers.get('Content-Length'))
            if total > MAX_DOWNLOAD_BYTES:
                raise GitHubUpdateError('更新文件超过 512 MB，已中止下载')
            if progress:
                progress(DownloadProgress(received, total, 0))
            read = getattr(response, 'read1', response.read)
            last, previous, speed = time.monotonic(), received, 0
            with temporary.open('ab' if received else 'wb') as output:
                while True:
                    check_cancel()
                    try:
                        block = read(128 * 1024)
                    except (OSError, HTTPException) as exc:
                        check_cancel()
                        if resumable and 0 < received < total:
                            raise interrupted() from exc
                        raise
                    check_cancel()
                    if not block:
                        break
                    received += len(block)
                    if received > MAX_DOWNLOAD_BYTES:
                        raise GitHubUpdateError('更新文件超过 512 MB，已中止下载')
                    output.write(block)
                    now = time.monotonic()
                    if progress and now - last >= 0.2:
                        rate = (received - previous) / (now - last)
                        speed = rate if not speed else 0.65 * speed + 0.35 * rate
                        progress(DownloadProgress(received, total, speed))
                        last, previous = now, received
        if received == 0:
            raise GitHubUpdateError('下载的更新文件为空')
        if total and total != received:
            if resumable and received < total:
                raise interrupted()
            raise GitHubUpdateError('下载大小与预期不符，请重新下载')
        if progress:
            progress(DownloadProgress(received, received, speed, verifying=True))
        with temporary.open('rb') as downloaded:
            while block := downloaded.read(1024 * 1024):
                check_cancel()
                digest.update(block)
        check_cancel()
        if digest.hexdigest().lower() != release.sha256.lower():
            raise GitHubUpdateError('下载文件 SHA-256 校验失败，已拒绝安装')
        os.replace(temporary, destination)
        return destination
    except DownloadInterrupted:
        raise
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
$env:PYINSTALLER_RESET_ENVIRONMENT = '1'
# 进度窗仅用于反馈，显示异常不能打断替换或回滚。
try {{
    Add-Type -AssemblyName System.Windows.Forms
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'ChipView 更新'
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.ControlBox = $false
    $form.ClientSize = '420,100'
    $label = New-Object System.Windows.Forms.Label
    $label.Bounds = '20,18,380,36'
    $bar = New-Object System.Windows.Forms.ProgressBar
    $bar.Bounds = '20,60,380,12'
    $bar.Style = 'Marquee'
    $form.Controls.AddRange(@($label, $bar))
    $form.Show()
}} catch {{ $form = $null }}
function Show-Stage($message) {{
    if ($form) {{
        try {{
            $label.Text = $message
            [System.Windows.Forms.Application]::DoEvents()
        }} catch {{ }}
    }}
}}
try {{
    $deadline = (Get-Date).AddSeconds(120)
    while (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) {{
        Show-Stage '1 / 3    正在等待 ChipView 退出…'
        Wait-Process -Id $WaitPid -Timeout 1 -ErrorAction SilentlyContinue
        if ((Get-Date) -gt $deadline) {{ throw '等待 ChipView 退出超时' }}
    }}
    Show-Stage '2 / 3    正在备份并替换程序…'
    if (-not (Test-Path -LiteralPath $NewExe -PathType Leaf)) {{ throw '更新文件不存在' }}
    Copy-Item -LiteralPath $NewExe -Destination $StagedExe -Force
    if (Test-Path -LiteralPath $BackupExe) {{
        $BackupExe = $CurrentExe + '.previous.' + (Get-Date -Format 'yyyyMMddHHmmss')
    }}
    Move-Item -LiteralPath $CurrentExe -Destination $BackupExe
    try {{
        Move-Item -LiteralPath $StagedExe -Destination $CurrentExe
        Show-Stage '3 / 3    正在启动新版本…'
        $started = Start-Process -FilePath $CurrentExe -PassThru
        $deadline = (Get-Date).AddSeconds(60)
        $ready = $false
        do {{
            Show-Stage '3 / 3    正在等待新版主窗口就绪…'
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
        Show-Stage '启动失败，正在恢复旧版本…'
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
    $failure = $_.ToString()
    Add-Content -LiteralPath (Join-Path (Split-Path -Parent $CurrentExe) 'update-error.log') -Value $failure -ErrorAction SilentlyContinue
    if ($form) {{ [void][System.Windows.Forms.MessageBox]::Show($form, $failure, 'ChipView 更新失败') }}
}} finally {{
    if ($form) {{ $form.Dispose() }}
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
