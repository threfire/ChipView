import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
import gc
import json
import os
from pathlib import Path
import queue
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from agent_api import AgentAPI, TOOL_NAMES
from agent_transport import AgentBroker, rpc, export_configs
from backend import DebugWorker
from symbols import SymbolTable, manual_variable

from firmware_fixture import AXF


class MemoryTarget:
    def __init__(self):
        self.memory = {}
        self.state = 'RUNNING'
        self.calls = []
        self.breakpoints = set()
        self.reset_count = 0
        self.step_count = 0
        self.memory_map = [SimpleNamespace(is_ram=True, start=0x20000000, end=0x2001FFFF)]

    def get_state(self):
        return SimpleNamespace(name=self.state)

    def read_memory_block8(self, address, size):
        self.calls.append(threading.get_ident())
        return [self.memory.get(address + i, 0) for i in range(size)]

    def read32(self, address):
        self.calls.append(threading.get_ident())
        assert address == 0xE000ED00
        return 0x410FC241

    def write_memory_block8(self, address, data):
        self.calls.append(threading.get_ident())
        self.memory.update({address + i: byte for i, byte in enumerate(data)})

    def read_core_registers_raw(self, names):
        return [0x1234 + i for i in range(len(names))]

    def set_breakpoint(self, address, kind):
        self.breakpoints.add(address)
        return True

    def remove_breakpoint(self, address):
        self.breakpoints.discard(address)

    def halt(self):
        self.state = 'HALTED'

    def resume(self):
        self.state = 'RUNNING'

    def set_vector_catch(self, value):
        self.vector_catch = value

    def reset(self, kind):
        self.reset_count += 1

    def step(self):
        self.step_count += 1


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.worker = DebugWorker(queue.SimpleQueue())
        self.target = MemoryTarget()
        self.worker.session = SimpleNamespace(target=self.target, probe=SimpleNamespace(unique_id='test'), close=lambda: None)
        self.worker.target_name = 'stm32g484cetx'
        self.api = AgentAPI(self.worker)

    def symbols(self):
        if not AXF.exists():
            self.skipTest('AXF不可用')
        self.worker.set_symbols(SymbolTable(AXF))
        self.worker.symbols_verified = True

    def test_read_variables_preserves_gui_watch_and_running_state(self):
        self.symbols()
        old = manual_variable(0x20000000, 'uint32')
        self.worker.set_watch([old])
        node = self.worker.symbol_table.resolve('g_xv7011.gyro_dps')
        self.target.write_memory_block8(node.address, struct.pack('<f', 1.25))
        result = self.api.read_variables(['g_xv7011.gyro_dps'])
        self.assertEqual(result['values']['g_xv7011.gyro_dps'], 1.25)
        self.assertEqual(self.worker.variables, [old])
        self.assertEqual(self.target.state, 'RUNNING')

    def test_mismatched_symbols_refused(self):
        self.symbols()
        self.worker.symbols_verified = False
        with self.assertRaisesRegex(ValueError, '不匹配'):
            self.api.read_variables(['g_xv7011.gyro_dps'])

    def test_symbol_event_precedes_verification_result(self):
        self.symbols()
        def verify(path):
            self.worker.symbols_verified = True
            self.worker.emit('symbols_match', True)
        self.worker.check_symbols = verify
        self.assertTrue(self.api.load_symbols(str(AXF))['verified'])
        self.assertEqual(self.worker.events.get()[0], 'agent_symbols')
        self.assertEqual(self.worker.events.get(), ('symbols_match', True))

    def test_structure_and_pagination(self):
        self.symbols()
        result = self.api.describe_variable('g_xv7011')
        self.assertTrue(result['children'])
        self.assertFalse(result['scalar'])
        page = self.api.list_variables('g_', 0, 2)
        self.assertEqual(len(page['variables']), 2)
        self.assertGreater(page['total'], 2)

    def test_read_memory_bounds_and_chunking(self):
        self.target.write_memory_block8(0x20000000, b'hello')
        result = self.api.read_memory('0x20000000', 2050)
        self.assertTrue(result['hex'].startswith('68 65 6c 6c 6f'))
        self.assertEqual(len(bytes.fromhex(result['hex'])), 2050)
        for address, length in [('0xffffffff', 2), ('-1', 1), ('0', 0), ('0', 65537)]:
            with self.assertRaises(ValueError):
                self.api.read_memory(address, length)

    def test_ram_write_requires_halt_range_and_readback(self):
        with self.assertRaisesRegex(ValueError, '暂停'):
            self.api.write_memory('0x20000000', '01 02')
        self.target.state = 'HALTED'
        self.assertTrue(self.api.write_memory('0x20000000', '01 02')['verified'])
        self.assertEqual(self.target.read_memory_block8(0x20000000, 2), [1, 2])
        for address in ('0x08000000', '0x40000000', '0x2001ffff'):
            with self.assertRaises(ValueError):
                self.api.write_memory(address, '01 02')

    def test_register_and_breakpoint_halt_requirements(self):
        for method, arguments in [(self.api.read_registers, ()), (self.api.set_breakpoint, ('0x08000000',)),
                                  (self.api.remove_breakpoint, ('0x08000000',))]:
            with self.assertRaises(ValueError):
                method(*arguments)
        self.target.state = 'HALTED'
        self.assertEqual(self.api.read_registers(['pc'])['pc'], '0x00001234')
        self.api.set_breakpoint('0x08000000')
        self.assertIn(0x08000000, self.target.breakpoints)
        self.api.remove_breakpoint('0x08000000')
        self.assertFalse(self.target.breakpoints)

    def test_control_halt_step_reset_and_resume(self):
        with self.assertRaises(ValueError):
            self.api.control('step')
        self.api.control('halt')
        self.assertEqual(self.target.state, 'HALTED')
        self.api.control('step')
        self.assertEqual(self.target.step_count, 1)
        self.api.control('reset')
        self.assertEqual(self.target.reset_count, 1)
        self.assertEqual(self.target.state, 'RUNNING')
        self.api.control('halt')
        self.api.control('resume')
        self.assertEqual(self.target.state, 'RUNNING')
        self.assertFalse(self.worker.sampling)

    def test_connection_loss_clears_session_even_when_probe_close_fails(self):
        self.worker.check_connection()
        self.assertIsNotNone(self.worker.session)
        self.worker.session.close = Mock(side_effect=OSError('USB removed'))
        self.target.read32 = Mock(side_effect=OSError('SWD disconnected'))
        self.worker.symbols_verified = True
        with self.assertLogs('backend', level='ERROR'):
            self.worker.check_connection()
        self.assertIsNone(self.worker.session)
        self.assertEqual(self.worker.target_name, '')
        self.assertFalse(self.worker.sampling)
        self.assertIsNone(self.worker.symbols_verified)
        messages = []
        while not self.worker.events.empty():
            messages.append(self.worker.events.get())
        self.assertIn(('disconnected', None), messages)
        self.assertIn(('sampling', False), messages)

    def test_invalid_cpu_id_disconnects_target(self):
        self.target.read32 = Mock(return_value=0)
        self.worker.check_connection()
        self.assertIsNone(self.worker.session)

    def test_capture_restores_watch_and_exports_all_rows(self):
        self.symbols()
        old = manual_variable(0x20000000, 'uint32')
        self.worker.set_watch([old])
        with tempfile.TemporaryDirectory() as folder:
            csv_path = Path(folder) / 'samples.csv'
            result = self.api.capture(['g_xv7011.gyro_dps'], .06, 100, 2, str(csv_path))
            self.assertGreaterEqual(result['frames'], 3)
            self.assertLessEqual(len(result['samples']), 2)
            self.assertEqual(len(csv_path.read_text(encoding='utf-8-sig').splitlines()), result['frames'] + 1)
        self.assertFalse(self.worker.sampling)
        self.assertEqual(self.worker.variables, [old])

    def test_capture_failure_restores_watch(self):
        self.symbols()
        self.worker.read_variables = Mock(side_effect=OSError('USB'))
        with self.assertRaises(OSError):
            self.api.capture(['g_xv7011.gyro_dps'], .05)
        self.assertFalse(self.worker.sampling)
        self.assertEqual(self.worker.variables, [])

    def test_existing_session_reuse_and_explicit_disconnect(self):
        self.assertTrue(self.api.connect('test', 'STM32G484CETX')['reused_session'])
        with self.assertRaisesRegex(ValueError, '断开'):
            self.api.connect('another', 'stm32h723xx')

    def test_flash_reuses_backend_and_reports_validation_errors(self):
        self.worker.flash = Mock(return_value=True)
        self.api.flash_firmware('firmware.bin')
        self.worker.flash.assert_called_once_with('firmware.bin', 0x08000000, full_erase=False)
        self.worker.flash = Mock(side_effect=ValueError('range'))
        with self.assertRaisesRegex(ValueError, 'range'):
            self.api.flash_firmware('firmware.bin')
        messages = []
        while not self.worker.events.empty():
            messages.append(self.worker.events.get())
        self.assertIn(('flash_error', 'range'), messages)

    def test_worker_calls_serialize_hardware_and_propagate_errors(self):
        self.worker.start()
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: self.worker.call(self.api.read_memory, '0x20000000', 8), range(8)))
            self.assertEqual(len(results), 8)
            self.assertEqual(set(self.target.calls), {self.worker.ident})
            with self.assertRaisesRegex(ValueError, '未知'):
                self.worker.call(self.api.execute, 'invalid', {})
            self.assertTrue(self.worker.call(self.api.status)['connected'])
        finally:
            self.worker.submit('close')
            self.worker.join(3)

    def test_expired_queued_call_does_not_execute(self):
        self.worker.start()
        release = threading.Event()
        entered = threading.Event()
        def busy():
            entered.set()
            release.wait(3)
        self.worker.submit('_call', Future(), busy, (), {})
        entered.wait(1)
        mutation = Mock()
        try:
            with self.assertRaises(TimeoutError):
                self.worker.call(mutation, timeout=.01)
            release.set()
            self.worker.call(lambda: None)
            mutation.assert_not_called()
        finally:
            release.set()
            self.worker.submit('close')
            self.worker.join(3)


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.worker = DebugWorker(queue.SimpleQueue())
        self.worker.start()
        self.endpoint_path = Path(self.folder.name) / 'endpoint.json'
        self.broker = AgentBroker(AgentAPI(self.worker), self.endpoint_path)

    def tearDown(self):
        self.broker.close()
        self.worker.submit('close')
        self.worker.join(3)
        self.folder.cleanup()

    def test_authenticated_rpc_and_tool_validation(self):
        self.assertFalse(rpc(self.broker.endpoint, 'status')['connected'])
        with self.assertRaises(HTTPError):
            rpc({**self.broker.endpoint, 'token': 'bad'}, 'status')
        with self.assertRaisesRegex(RuntimeError, '无效'):
            rpc(self.broker.endpoint, '__dict__')

    def test_exported_configs_and_skill(self):
        export_configs(self.folder.name)
        config = json.loads((Path(self.folder.name) / 'mcp.json').read_text(encoding='utf-8'))
        self.assertEqual(config['mcpServers']['chipview']['args'][-1], '--mcp')
        self.assertTrue((Path(self.folder.name) / 'chipview-debug/SKILL.md').exists())
        import tomllib
        parsed = tomllib.loads((Path(self.folder.name) / 'codex-mcp.toml').read_text(encoding='utf-8'))
        self.assertEqual(parsed['mcp_servers']['chipview']['args'][-1], '--mcp')

    def test_standard_mcp_stdio_round_trip(self):
        asyncio.run(self.stdio_round_trip())

    async def stdio_round_trip(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        command = os.environ.get('CHIPVIEW_TEST_EXE', sys.executable)
        args = ['--mcp'] if os.environ.get('CHIPVIEW_TEST_EXE') else [str(Path(__file__).with_name('chip_view.py')), '--mcp']
        parameters = StdioServerParameters(command=command, args=args,
                                          env={**os.environ, 'CHIPVIEW_AGENT_ENDPOINT': str(self.endpoint_path)})
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=40)) as session:
                await session.initialize()
                tools = await session.list_tools()
                self.assertEqual({tool.name for tool in tools.tools}, set(TOOL_NAMES))
                result = await session.call_tool('status', {})
                self.assertFalse(result.isError)
                payload = result.structuredContent or json.loads(result.content[0].text)
                self.assertFalse(payload['connected'])
                error = await session.call_tool('read_memory', {'address': '0x20000000'})
                self.assertTrue(error.isError)
                for name in ('snapshot', 'call_stack', 'threads'):
                    error = await session.call_tool(name, {})
                    self.assertTrue(error.isError)
                    self.assertIn('请先连接探针', str(error.content))


class AgentGUITest(unittest.TestCase):
    def test_agent_face_follows_activity(self):
        from chip_view import ChipView
        from PIL import ImageTk
        import time

        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            app.agent_broker = SimpleNamespace(last_client_activity=0, endpoint={'port': 1234})
            app._update_agent_indicator()
            idle = ImageTk.getimage(app._agent_activity_icon)
            app.agent_broker.last_client_activity = time.monotonic()
            app._update_agent_indicator()
            active = app._agent_activity_icon
            self.assertEqual(app.info_row.itemcget(app._bottom_items['agent'], 'image'), str(active))
            face = ImageTk.getimage(active)
            for x in (7, 10, 14):
                red, green, blue, _ = face.getpixel((x, 9))
                self.assertGreater(green, max(red, blue) + 60)
            for y in (2, 17, 20):
                self.assertEqual(face.crop((0, y, 22, y+1)).tobytes(), idle.crop((0, y, 22, y+1)).tobytes())
            app._update_agent_indicator()
            self.assertIs(active, app._agent_activity_icon)
            app.agent_broker.last_client_activity -= 31
            app._update_agent_indicator()
            self.assertEqual(ImageTk.getimage(app._agent_activity_icon).tobytes(), idle.tobytes())
        finally:
            app.agent_broker = None
            app.worker.submit('close')
            app.worker.join(3)
            app.destroy()

    def test_sidebar_width_and_connection_light(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            app.show_config('variables')
            app.update_idletasks()
            self.assertEqual(int(app.dock.cget('width')), 200)
            app.events.put(('connected', {'target': 'stm32h723xx', 'frequency': 1000000,
                                         'flash_label': 'Flash 1024KB', 'state': 'State.RUNNING'}))
            app._poll()
            self.assertTrue(app.connected)
            self.assertEqual(str(app.connection_dot.cget('style')), 'ConnectionDot.TLabel')
            self.assertIn('stm32h723xx', app.connection_var.get())
            app.events.put(('disconnected', None))
            app._poll()
            self.assertFalse(app.connected)
            self.assertEqual(app.status_var.get(), '已断开连接')
            self.assertEqual(app.connection_var.get(), '未连接')
            self.assertEqual(str(app.connection_dot.cget('style')), 'Muted.TLabel')
            app.show_config('connection')
            self.assertEqual(app.active_panel, 'connection')
        finally:
            app.worker.submit('close')
            app.worker.join(3)
            app.destroy()
            del app
            gc.collect()

    def test_project_and_symbol_events_preserve_worker_state(self):
        from chip_view import ChipView
        if not AXF.exists():
            self.skipTest('需要 ARM GCC 生成测试工程')
        root = AXF.parent.resolve()
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            api = AgentAPI(app.worker)
            app.worker.call(api.open_project, str(root))
            table = app.worker.symbol_table
            app._poll()
            app.worker.call(lambda: None)
            self.assertIs(app.worker.symbol_table, table)
            self.assertEqual(app.project_root, root)
            self.assertEqual(app.elf_var.get(), table.path)
            app.worker.call(api.load_symbols, table.path, False)
            latest = app.worker.symbol_table
            app._poll()
            app.worker.call(lambda: None)
            self.assertIs(app.worker.symbol_table, latest)
            app.show_agent()
            self.assertEqual(app.active_panel, 'agent')
            app.copy_agent_config()
            self.assertIn('mcpServers', app.clipboard_get())
        finally:
            app.worker.submit('close')
            app.worker.join(3)
            app.destroy()
            del app
            gc.collect()


if __name__ == '__main__':
    unittest.main()
