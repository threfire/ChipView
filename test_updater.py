import hashlib
import json
import io
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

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
            'assets': [{'name': 'ChipView.exe', 'digest': f'sha256:{checksum}',
                        'browser_download_url': 'https://github.com/threfire/ChipView/releases/download/v2.2.40/ChipView.exe'}],
        }
        response = Response(json.dumps(payload).encode(), 'https://api.github.com/releases/latest')
        with patch('github_updater.urllib.request.urlopen', return_value=response):
            release = check_latest_release()
        self.assertEqual(release, Release(
            'v2.2.40', payload['assets'][0]['browser_download_url'], checksum, 'Release notes'))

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


if __name__ == '__main__':
    unittest.main()
