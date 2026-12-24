"""探针掉电和重连回归，使用模拟会话。"""

import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pyocd.core import exceptions as pyocd_errors

from backend import DebugWorker


def probe_session():
    probe = SimpleNamespace(description='Mock SWD probe', is_open=True, close=Mock())
    target = SimpleNamespace(memory_map=[], read32=Mock(return_value=0x410FC271),
                             set_vector_catch=Mock(), get_state=Mock(return_value='RUNNING'))
    session = SimpleNamespace(probe=probe, target=target, open=Mock(), close=Mock())
    session.close.side_effect = lambda: setattr(probe, 'is_open', False)
    probe.close.side_effect = lambda: setattr(probe, 'is_open', False)
    return session


class ReconnectTest(unittest.TestCase):
    def setUp(self):
        self.worker = DebugWorker(queue.SimpleQueue())
        self.args = ('fixture-probe', 'cortex_m', 1_000_000, '')

    def events(self):
        return [self.worker.events.get() for _ in range(self.worker.events.qsize())]

    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_old_session_cleanup_failure_does_not_abort_connection(self, choose_probe):
        stale, fresh = probe_session(), probe_session()
        stale.close.side_effect = OSError('Target lost during cleanup')
        self.worker.session = stale
        self.worker.symbols_verified = True

        def open_new_probe(**options):
            self.assertTrue(stale.probe.close.called)
            self.assertFalse(stale.probe.is_open)
            self.assertEqual(options['connect_mode'], 'attach')
            self.assertFalse(options['auto_unlock'])
            self.assertFalse(options['resume_on_disconnect'])
            return fresh

        choose_probe.side_effect = open_new_probe
        with self.assertLogs('backend', level='ERROR'):
            self.worker.request_connect(*self.args)
        self.assertIs(self.worker.session, fresh)
        self.assertIsNone(self.worker.symbols_verified)
        self.assertEqual([kind for kind, _ in self.events()], ['connected'])

    @patch('backend.time.sleep')
    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_first_open_failure_retries_with_fresh_session(self, choose_probe, sleep):
        failed, fresh = probe_session(), probe_session()
        # pyOCD may wrap a transfer failure during debug-port initialization.
        failure = pyocd_errors.Error('Target not detected')
        failure.__cause__ = pyocd_errors.TransferTimeoutError('SWD timeout')
        failed.open.side_effect = failure
        choose_probe.side_effect = [failed, fresh]

        self.worker.request_connect(*self.args)

        failed.close.assert_called_once()
        fresh.open.assert_called_once()
        self.assertEqual(choose_probe.call_count, 2)
        sleep.assert_called_once()
        self.assertIs(self.worker.session, fresh)
        self.assertEqual([kind for kind, _ in self.events()], ['connected'])

    @patch('backend.time.sleep')
    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_only_final_connection_failure_reaches_ui(self, choose_probe, sleep):
        choose_probe.side_effect = [None, None]
        with self.assertLogs('backend', level='WARNING'):
            self.worker.request_connect(*self.args)
        self.assertEqual(choose_probe.call_count, 2)
        sleep.assert_called_once()
        self.assertIsNone(self.worker.session)
        self.assertEqual(self.events(), [('disconnected', None), ('connect_failed', '找不到所选探针')])

    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_power_loss_releases_probe_without_touching_offline_target(self, choose_probe):
        stale, fresh = probe_session(), probe_session()
        stale.target.read32.side_effect = pyocd_errors.TransferFaultError('Board powered off')
        self.worker.session = stale
        choose_probe.return_value = fresh

        self.assertFalse(self.worker.check_connection())
        self.assertIsNone(self.worker.session)
        stale.close.assert_not_called()
        stale.probe.close.assert_called_once()
        self.assertEqual([kind for kind, _ in self.events()], ['disconnected', 'sampling', 'error'])
        self.worker.request_connect(*self.args)
        self.assertIs(self.worker.session, fresh)
        self.assertTrue(self.worker.check_connection())
        self.assertEqual([kind for kind, _ in self.events()], ['connected'])


if __name__ == '__main__':
    unittest.main()
