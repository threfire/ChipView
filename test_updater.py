import hashlib
import json
import io
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import Mock, patch

from github_updater import (GitHubUpdateError, Release, _version_tuple, check_latest_release,
                            download_release, is_newer, launch_update_helper)


class Response(io.BytesIO):
    def __init__(self, data, url='https://api.github.com/repos/threfire/ChipView/releases/latest'):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url


class UpdaterTest(unittest.TestCase):
    def test_semantic_version_order(self):
        self.assertTrue(is_newer('v2.2.40', '2.2.39'))
        self.assertFalse(is_newer('2.2.39', '2.2.39'))
        self.assertEqual(_version_tuple('v2.2.40'), (2, 2, 40))
        with self.assertRaises(GitHubUpdateError):
            _version_tuple('nightly')

    def test_latest_release_requires_expected_asset_and_digest(self):
        checksum = 'a' * 64
        payload = {
            'tag_name': 'v2.2.40', 'body': 'Release notes',
            'assets': [{'name': 'ChipView.exe', 'digest': f'sha256:{checksum}', 'size': 123,
                        'browser_download_url': 'https://github.com/threfire/ChipView/releases/download/v2.2.40/ChipView.exe'}],
        }
        response = Response(json.dumps(payload).encode(), 'https://api.github.com/releases/latest')
        with patch('github_updater.urllib.request.urlopen', return_value=response):
            release = check_latest_release()
        self.assertEqual(release, Release(
            'v2.2.40', payload['assets'][0]['browser_download_url'], checksum, 'Release notes', 123))

    def test_progress_with_release_header_or_unknown_size(self):
        data = b'a' * (256 * 1024)
        for size, header in [(len(data), None), (0, str(len(data))), (0, None)]:
            response = Response(data)
            response.headers = {'Content-Length': header}
            release = Release('v3.0', response.url, hashlib.sha256(data).hexdigest(), size=size)
            events = []
            with self.subTest(size=size, header=header), tempfile.TemporaryDirectory() as folder, \
                    patch('github_updater._request', return_value=response), \
                    patch('github_updater.time.monotonic', side_effect=[0, 0.5, 1]):
                download_release(release, Path(folder) / 'update', progress=events.append)
                self.assertEqual([p.received for p in events], [0, len(data)//2, len(data), len(data)])
                self.assertEqual(events[1].total, len(data) if size or header else 0)
                self.assertEqual(events[1].speed, len(data))
                self.assertTrue(events[-1].verifying)

    def test_cancel_during_verification_preserves_previous_file(self):
        cancel = threading.Event()
        with tempfile.TemporaryDirectory() as folder, patch('github_updater._request', return_value=Response(b'new')):
            path = Path(folder) / 'update'
            path.write_bytes(b'old')
            with self.assertRaisesRegex(GitHubUpdateError, '取消'):
                download_release(Release('v3.0', '', ''), path, cancel=cancel,
                                 progress=lambda p: cancel.set() if p.verifying else None)
            self.assertEqual(path.read_bytes(), b'old')
            self.assertFalse(path.with_suffix('.part').exists())

    def test_incomplete_download_never_reaches_verification(self):
        with tempfile.TemporaryDirectory() as folder, patch('github_updater._request', return_value=Response(b'new')):
            path = Path(folder) / 'update'
            with self.assertRaisesRegex(GitHubUpdateError, '大小'):
                download_release(Release('v3.0', '', '', size=4), path)
            self.assertEqual(list(path.parent.iterdir()), [])

    def test_resume_or_restart_and_verify_complete_file(self):
        data = b'abcdef'
        url = 'https://github.com/assets/ChipView.exe'
        release = Release('v3.0', url, hashlib.sha256(data).hexdigest(), size=len(data))
        for status in (200, 206):
            first = Response(data[:3], url)
            second = Response(data[3:] if status == 206 else data, url)
            second.status = status
            second.headers = {'Content-Range': 'bytes 3-5/6'}
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder, \
                    patch('github_updater.urllib.request.urlopen', side_effect=[first, second]) as fetch:
                path = Path(folder) / 'update'
                with self.assertRaisesRegex(GitHubUpdateError, '续传'):
                    download_release(release, path)
                self.assertFalse(path.exists())
                events = []
                download_release(release, path, progress=events.append)
                self.assertEqual(fetch.call_args.args[0].get_header('Range'), 'bytes=3-')
                self.assertEqual(events[0].received, 3 if status == 206 else 0)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_bad_range_discards_partial_file(self):
        release = Release('v3.0', '', 'a' * 64, size=6)
        second = Response(b'bcdef')
        second.status = 206
        second.headers = {'Content-Range': 'bytes 1-5/6'}
        with tempfile.TemporaryDirectory() as folder, patch(
                'github_updater._request', side_effect=[Response(b'abc'), second]):
            path = Path(folder) / 'update'
            with self.assertRaisesRegex(GitHubUpdateError, '续传'):
                download_release(release, path)
            with self.assertRaisesRegex(GitHubUpdateError, '范围'):
                download_release(release, path)
            self.assertEqual(list(path.parent.iterdir()), [])

    def test_release_without_sha256_is_rejected(self):
        payload = {'tag_name': 'v2.2.40', 'assets': [{'name': 'ChipView.exe',
                   'browser_download_url': 'https://github.com/ChipView.exe'}]}
        response = Response(json.dumps(payload).encode(), 'https://api.github.com/releases/latest')
        with patch('github_updater.urllib.request.urlopen', return_value=response):
            with self.assertRaisesRegex(GitHubUpdateError, 'SHA-256'):
                check_latest_release()

    def test_download_is_verified_before_atomic_publish(self):
        data = b'new ChipView release binary'
        release = Release('v2.2.40', 'https://github.com/assets/ChipView.exe', hashlib.sha256(data).hexdigest())
        response = Response(data, release.url)
        with tempfile.TemporaryDirectory() as folder, patch('github_updater.urllib.request.urlopen', return_value=response):
            destination = Path(folder) / 'ChipView.exe.new'
            self.assertEqual(download_release(release, destination), destination)
            self.assertEqual(destination.read_bytes(), data)
            self.assertFalse(destination.with_name(destination.name + '.part').exists())

    def test_bad_download_hash_leaves_no_install_file(self):
        release = Release('v2.2.40', 'https://github.com/assets/ChipView.exe', '0' * 64)
        with tempfile.TemporaryDirectory() as folder, patch(
                'github_updater.urllib.request.urlopen', return_value=Response(b'corrupt', release.url)):
            destination = Path(folder) / 'ChipView.exe.new'
            with self.assertRaisesRegex(GitHubUpdateError, '校验失败'):
                download_release(release, destination)
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name(destination.name + '.part').exists())

    def test_non_github_url_is_rejected_before_request(self):
        with patch('github_updater.urllib.request.urlopen') as open_url:
            with self.assertRaisesRegex(GitHubUpdateError, '受信任'):
                from github_updater import _request
                _request('https://example.com/ChipView.exe')
        open_url.assert_not_called()

    def test_missing_public_release_has_actionable_message(self):
        error = urllib.error.HTTPError('https://api.github.com/releases/latest', 404, 'Not Found', {}, None)
        with patch('github_updater.urllib.request.urlopen', side_effect=error):
            with self.assertRaisesRegex(GitHubUpdateError, '没有公开的 latest Release'):
                check_latest_release()

    def test_update_helper_waits_for_exit_and_has_rollback(self):
        import github_updater
        with tempfile.TemporaryDirectory() as folder:
            current = Path(folder) / 'ChipView.exe'
            downloaded = Path(folder) / 'ChipView.exe.new'
            current.write_bytes(b'old')
            downloaded.write_bytes(b'new')
            with patch.object(github_updater.sys, 'platform', 'win32'), \
                 patch.object(github_updater.sys, 'frozen', True, create=True), \
                 patch('github_updater.subprocess.Popen') as spawn:
                launch_update_helper(downloaded, current, parent_pid=123, update_directory=folder)
            script = (Path(folder) / 'apply_update.ps1').read_text(encoding='utf-8-sig')
            self.assertIn('Wait-Process -Id $WaitPid', script)
            self.assertIn('Move-Item -LiteralPath $BackupExe -Destination $CurrentExe', script)
            self.assertIn('Start-Process -FilePath $CurrentExe', script)
            self.assertTrue(spawn.called)


class UpdateDialogTest(unittest.TestCase):
    def test_progress_retry_install_and_cancel(self):
        import queue
        import tkinter as tk
        from github_updater import DownloadProgress
        from update_dialog import UpdateDialog

        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.events = queue.Queue()
        root.status_var = tk.StringVar(root)
        root.close = Mock()
        root._closing = False
        root.update()
        with patch('update_dialog.download_release', side_effect=[OSError('网络中断'), None, None]) as fetch:
            dialog = UpdateDialog(root, '2.3.0', Release('v3.0', '', ''), Path('unused'))
            root.update()
            self.assertTrue(dialog.winfo_ismapped())
            dialog.progress(DownloadProgress(512, 0, 256))
            self.assertEqual(str(dialog.bar['mode']), 'indeterminate')
            dialog.progress(DownloadProgress(512, 1024, 256))
            self.assertEqual(dialog.percent['text'], '50%')
            self.assertEqual(dialog.rate['text'], '256 B/s')
            self.assertEqual(dialog.detail['text'], '预计剩余 2 秒')
            dialog.finish(root.events.get(timeout=2)[1])
            self.assertEqual(dialog.detail['text'], '网络中断')
            dialog.primary.invoke()
            dialog.finish(root.events.get(timeout=2)[1])
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(dialog.primary['text'], '安装并重启')
            root.close.assert_not_called()
            dialog.primary.invoke()
            root.close.assert_called_once_with(update_path=Path('unused'))
            dialog.dismiss()
            self.assertFalse(dialog.winfo_exists())
            dialog = UpdateDialog(root, '2.3.0', Release('v3.0', '', ''), Path('unused'))
            dialog.secondary.invoke()
            dialog.finish(root.events.get(timeout=2)[1])
            self.assertFalse(dialog.winfo_exists())
            self.assertEqual(root.status_var.get(), '已取消下载')
            self.assertEqual(root.close.call_count, 1)

    def test_blocked_exit_does_not_launch_installer(self):
        from chip_view import ChipView
        app = Mock(demo=True, _build_running=False, _editor_documents={}, flashing=True, _closing=False)
        with patch('chip_view.launch_update_helper') as launch:
            ChipView.close(app, update_path='unused')
            app.flashing = False
            app._editor_documents = {'main': Mock()}
            with patch('chip_view.messagebox.askyesnocancel', return_value=None):
                ChipView.close(app, update_path='unused')
            launch.assert_not_called()
            app.worker.submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
