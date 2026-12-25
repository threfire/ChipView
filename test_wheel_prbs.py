import queue
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import DebugWorker
from symbols import TypeInfo, Variable
from wheel_prbs_window import FIELDS, PARAMS, PrbsStream, WheelPrbsWindow


class PrbsTest(unittest.TestCase):
    def setUp(self):
        self.mem = bytearray(48)
        self.mem[0] = 1
        self.writes = []
        self.values = dict(zip(PARAMS, (0, 150, 200, 20, 500, 30000)))
        offsets = (0, 1, 2, 3, 4, 6, 8, 10, 12, 16, 20, 24, 28, 30, 32, 34, 36, 38, 40, 44)
        sizes = (1,)*5 + (2,)*4 + (4,)*3 + (2,)*6 + (4,)*2
        nodes = [Variable('wheel_prbs_id.'+key, off, TypeInfo('value', size, 'int'))
                 for key, off, size in zip(FIELDS, offsets, sizes)]
        self.table = SimpleNamespace(variables={'wheel_prbs_id': Variable('wheel_prbs_id', 0, TypeInfo('state', 48))},
                                     scalar_leaves=lambda root, limit: nodes)
        self.worker = DebugWorker(queue.Queue())
        self.worker.set_symbols(self.table)
        self.worker.symbols_verified = True
        self.target = SimpleNamespace(memory_map=[SimpleNamespace(is_ram=True, start=0, end=47)],
                                      read_memory_block8=lambda addr, size: self.mem[addr:addr+size],
                                      write_memory_block8=self.write)
        self.worker.session = SimpleNamespace(target=self.target)
        self.stream = PrbsStream(self.table)
        self.worker.prbs_command(self.stream, 'attach')

    def write(self, address, data):
        self.writes.append(address)
        if address in (1, 2):
            self.mem[4] = 1 if address == 1 else 3
        else:
            self.mem[address:address+len(data)] = data

    def test_failure_prevents_request(self):
        self.target.write_memory_block8 = lambda addr, data: self.writes.append(addr)
        with self.assertRaisesRegex(ValueError, 'amplitude_current'):
            self.stream.command(self.worker, 'start', self.values)
        self.assertNotIn(1, self.writes)

    def test_invalid_or_stale_state_blocks_writes(self):
        for offset in (0, 1, 2, 4):
            self.mem[offset] ^= 1
            with self.assertRaises(ValueError):
                self.stream.command(self.worker, 'start', self.values)
            self.mem[offset] ^= 1
        self.worker.session = SimpleNamespace(target=self.target)
        with self.assertRaises(ValueError):
            self.stream.command(self.worker, 'start', self.values)
        self.assertFalse(self.writes)

    def test_gui_uses_firmware_status_and_preserves_edits(self):
        root = tk.Tk()
        root.withdraw()
        app = SimpleNamespace(worker=self.worker, symbols=self.table, active_workspace='wheel_prbs',
                              connected=True, flashing=False, replay_reader=None, symbols_match=True)
        page = WheelPrbsWindow(root, app)
        self.addCleanup(root.destroy)
        self.addCleanup(lambda: [page.after_cancel(i) for i in root.tk.call('after', 'info')])

        def dispatch():
            while not self.worker.commands.empty():
                name, args = self.worker.commands.get_nowait()
                getattr(self.worker, name)(*args)
            page.stream.poll(self.worker)
            kind, payload = self.worker.events.get_nowait()
            self.assertEqual(kind, 'prbs')
            page.receive(*payload)

        self.assertNotIn('未编译', page.notice['text'])
        self.mem[0] = 0
        dispatch()
        self.assertIn('未编译', page.notice['text'])
        self.mem[0] = 1
        for key, value in self.values.items():
            page.vars[key].set(str(value))
        dispatch()
        self.assertNotIn('未编译', page.notice['text'])
        with patch('wheel_prbs_window.messagebox.askyesno', return_value=True):
            page.start()
        dispatch()
        self.assertEqual(self.writes[-1], 1)
        self.assertEqual(page.vars['status'].get(), '运行中')
        page.stop()
        dispatch()
        self.assertEqual(self.writes[-1], 2)
        self.assertEqual(page.vars['status'].get(), '手动停止')
        self.assertTrue(page.ready)
        self.assertIn('compiled_enabled=1', page.notice['text'])
        self.assertFalse(self.worker.variables)
        self.mem[4] = 4
        dispatch()
        self.assertIn('反馈故障', page.notice['text'])
        page.reset()
        self.assertFalse(page.ready)
