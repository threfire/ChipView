import math
from pathlib import Path
import queue
import struct
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend import COMMON_TARGETS, DebugWorker, device_capacity, firmware_segments, validate_firmware, find_pack
from symbols import SymbolTable, Variable, TypeInfo, Member, manual_variable, plan_reads

ROOT = Path(__file__).resolve().parents[1]
from firmware_fixture import AXF


class SymbolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not AXF.is_file():
            raise unittest.SkipTest('当前工程AXF不可用')
        cls.table = SymbolTable(AXF)

    def test_real_structure_offsets_and_array_strides(self):
        table = self.table
        struct_node = table.resolve('g_xv7011')
        member = next(m for m in struct_node.type.members if m.name == 'gyro_dps')
        resolved = table.resolve('g_xv7011.gyro_dps')
        self.assertEqual(resolved.address, struct_node.address + member.offset)
        left = table.resolve('g_odom[0].state.distance_mm')
        right = table.resolve('g_odom[1].state.distance_mm')
        self.assertEqual(right.address - left.address, table.resolve('g_odom').type.element.size)
        self.assertEqual(resolved.type.kind, 'float')

    def test_scalar_decode_and_structure_expansion(self):
        root = self.table.resolve('g_xv7011')
        members = self.table.scalar_leaves(root)
        self.assertGreater(len(members), 10)
        self.assertTrue(all(node.scalar for node in members))
        node = self.table.resolve('g_xv7011.gyro_dps')
        self.assertAlmostEqual(node.decode(struct.pack('<f', -12.75)), -12.75)

    def test_bad_member_and_array_index(self):
        for expression in ('g_odom[2].state.distance_mm', 'g_xv7011.missing', '*g_xv7011', 'g_odom[-1]'):
            with self.assertRaises(ValueError):
                self.table.resolve(expression)

    def test_symbol_addresses_match_elf_symbol_table(self):
        symbols = {s.name: s['st_value'] for s in self.table.elf.get_section_by_name('.symtab').iter_symbols()}
        for name in ('g_xv7011', 'g_odom', 'g_odom_fusion', 'xv7011_gyro_deadband_dps'):
            self.assertEqual(self.table.resolve(name).address, symbols[name])

    def test_decode_signed_unsigned_pointer_bitfields(self):
        for name, value, fmt in [('int8', -3, '<b'), ('uint8', 255, '<B'), ('int16', -1234, '<h'),
                                 ('uint32', 0xFEDCBA98, '<I'), ('int64', -1234567890123, '<q'), ('double', 1.23456789, '<d')]:
            node = manual_variable(0x20000000, name)
            self.assertEqual(node.decode(struct.pack(fmt, value)), value)
        node = Variable('flags', 0, TypeInfo('signed', 4, 'int', True), 3, 4)
        self.assertEqual(node.decode(struct.pack('<I', 0x70)), -1)
        pointer = Variable('p', 0, TypeInfo('pointer', 4, 'pointer'))
        self.assertEqual(pointer.display(pointer.decode(struct.pack('<I', 0x20000000))), '0x20000000')

    def test_read_blocks_and_page_boundary(self):
        variables = [manual_variable(0x20000000, 'float'), manual_variable(0x20000008, 'uint32'),
                     manual_variable(0x20000FFC, 'uint32'), manual_variable(0x20001000, 'float')]
        self.assertEqual(plan_reads(variables), [(0x20000000, 12), (0x20000FFC, 4), (0x20001000, 4)])

    def test_ram_gap_merging_preserves_region_block_and_page_boundaries(self):
        variables = [manual_variable(0x20000000 + i * 32, 'float') for i in range(8)]
        self.assertEqual(len(plan_reads(variables)), 8)
        self.assertEqual(plan_reads(variables, ram_ranges=[(0x20000000, 0x20001000)]), [(0x20000000, 228)])
        self.assertEqual(len(plan_reads(variables, ram_ranges=[(0x20000000, 0x20000080),
                                                             (0x20000080, 0x20000100)])), 2)
        more = [manual_variable(0x20000F00 + i * 32, 'float') for i in range(16)]
        blocks = plan_reads(more, ram_ranges=[(0x20000000, 0x20002000)])
        self.assertEqual(len(blocks), 2)
        self.assertTrue(all(length <= 256 and addr // 4096 == (addr + length - 1) // 4096 for addr, length in blocks))
        peripheral = [manual_variable(0x40000000 + i * 32, 'uint32') for i in range(8)]
        self.assertEqual(len(plan_reads(peripheral, ram_ranges=[(0x20000000, 0x20001000)])), 8)


class FakeTarget:
    def __init__(self, capacity=128, family='g4'):
        self.flash = bytearray(b'\xCC' * (capacity * 1024))
        self.capacity = capacity
        profiles = {'g4': (0x469, 'Cortex-M4', 0x1FFF75E0, 0xE0042000),
                    'f103': (0x410 if capacity <= 128 else 0x414, 'Cortex-M3', 0x1FFFF7E0, 0xE0042000),
                    'f407': (0x413, 'Cortex-M4', 0x1FFF7A22, 0xE0042000),
                    'h723': (0x483, 'Cortex-M7', 0x1FF1E880, 0x5C001000)}
        self.pid, core_name, self.size_address, self.id_address = profiles[family]
        self.options = 0
        self.corrupt = False
        self.reset_count = 0
        self.prepare_reset_count = 0
        self.core_registers = {'primask': 0}
        self.resume_count = 0
        class Region:
            is_flash = True
            is_ram = False
            flash = SimpleNamespace(is_erase_all_supported=True)
            start = 0x08000000
        region = Region()
        region.length = capacity * 1024
        region.end = region.start + region.length - 1
        self.memory_map = [region, SimpleNamespace(is_flash=False, is_ram=True, start=0x20000000,
                                                   end=0x2001FFFF, length=0x20000)]
        if family == 'f407':
            self.memory_map.append(SimpleNamespace(is_flash=False, is_ram=True, start=0x10000000,
                                                    end=0x1000FFFF, length=0x10000))
        self.selected_core = SimpleNamespace(name=core_name)
        self.register_reads = []
        self.ram = {}

    def read16(self, address):
        self.register_reads.append(address)
        assert address == self.size_address
        return self.capacity

    def read32(self, address):
        self.register_reads.append(address)
        return {self.id_address: self.pid, 0x40022020: self.options}[address]

    def read_memory_block8(self, address, size):
        if address >= 0x20000000:
            return [self.ram.get(address + i, 0) for i in range(size)]
        offset = address - 0x08000000
        data = list(self.flash[offset:offset + size])
        if self.corrupt and data:
            data[0] ^= 1
        return data

    def set_vector_catch(self, _): pass
    def get_state(self): return 'State.RUNNING'
    def reset(self, _):
        self.reset_count += 1
        self.core_registers['primask'] = 0
    def reset_and_halt(self, _): self.prepare_reset_count += 1
    def write_core_register(self, name, value): self.core_registers[name] = value
    def resume(self): self.resume_count += 1


class FakeProgrammer:
    def __init__(self, session, **kwargs):
        self.target = session.target
        self.options = kwargs
        self.target.programmer_options = kwargs
        assert kwargs['chip_erase'] in ('sector', 'chip')
        assert not kwargs['trust_crc']
        self.segments = []

    def add_file(self, stream, file_format, base_address):
        assert file_format == 'bin'
        self.segments.append((base_address, stream.read()))

    def commit(self):
        assert self.target.prepare_reset_count == 1
        assert self.target.core_registers['primask'] == 1
        if self.options['chip_erase'] == 'chip':
            self.target.flash[:] = b'\xFF' * len(self.target.flash)
        for address, data in self.segments:
            offset = address - 0x08000000
            self.target.flash[offset:offset + len(data)] = data


class BackendTest(unittest.TestCase):
    def worker(self):
        worker = DebugWorker(queue.SimpleQueue())
        class Session:
            target = FakeTarget()
        worker.session = Session()
        worker.target_name = 'stm32g484cetx'
        return worker

    @patch('backend.FileProgrammer', FakeProgrammer)
    def test_f103_f407_h723_program_and_verify_both_erase_modes(self):
        cases = [('f103', 'stm32f103c8', 64, 0x20005000),
                 ('f407', 'stm32f407vg', 1024, 0x10010000),
                 ('h723', 'stm32h723xx', 1024, 0x24050000)]
        for family, name, capacity, stack in cases:
            for full in (False, True):
                with self.subTest(target=name, full_erase=full):
                    worker = self.worker()
                    target = worker.session.target = FakeTarget(capacity, family)
                    worker.target_name = name
                    data = struct.pack('<II', stack, 0x08000009) + b'\xAB' * 120
                    tail = b'last-flash-bytes!'
                    last_address = 0x08000000 + capacity * 1024 - len(tail)
                    with patch('backend.firmware_segments', return_value=[(0x08000000, data), (last_address, tail)]):
                        worker.flash('firmware.bin', 0x08000000, full_erase=full)
                    self.assertEqual(target.flash[:len(data)], data)
                    self.assertEqual(target.flash[-len(tail):], tail)
                    self.assertEqual(target.flash[4096:4104], (b'\xFF' if full else b'\xCC') * 8)
                    self.assertEqual(target.programmer_options['chip_erase'], 'chip' if full else 'sector')
                    self.assertEqual(target.programmer_options['keep_unwritten'], not full)
                    self.assertEqual(target.reset_count, 1)
                    self.assertEqual(target.resume_count, 1)

    @patch('backend.FileProgrammer')
    def test_new_families_reject_wrong_id_capacity_and_stack_before_erase(self, programmer):
        cases = [('f103', 'stm32f103c8', 256, 0x20001000, 0),
                 ('f103', 'stm32f103rc', 256, 0x20010000, 0),
                 ('f407', 'stm32f407vg', 512, 0x20001000, 512 * 1024),
                 ('h723', 'stm32h723xx', 1024, 0x30010000, 0)]
        for family, name, capacity, stack, extra_address in cases:
            with self.subTest(target=name, stack=hex(stack), extra=extra_address):
                worker = self.worker()
                worker.session.target = FakeTarget(capacity, family)
                worker.target_name = name
                segments = [(0x08000000, struct.pack('<II', stack, 0x08000009) + b'\xAB' * 120)]
                if extra_address:
                    segments.append((0x08000000 + extra_address, b'\x01'))
                with patch('backend.firmware_segments', return_value=segments):
                    with self.assertRaises(ValueError):
                        worker.flash('firmware.bin', 0x08000000)
                self.assertEqual(worker.session.target.reset_count, 0)
        programmer.assert_not_called()

    def test_bundled_targets_have_flash_algorithms_and_sector_geometry(self):
        from pyocd.core.session import Session
        from pyocd.target import TARGET
        from pyocd.target.pack.pack_target import PackTargets
        packs = {find_pack(name) for name in COMMON_TARGETS} - {''}
        PackTargets.populate_targets_from_pack(sorted(packs))
        for name in ('stm32f103c8', 'stm32f103re', 'stm32f407ve', 'stm32f407vg', 'stm32h723xx'):
            with self.subTest(target=name):
                target = TARGET[name](Session(Mock()))
                target.create_flash()
                region = next(r for r in target.memory_map if r.is_flash and r.start == 0x08000000)
                self.assertIsNotNone(region.flash)
                self.assertTrue(region.flash.is_erase_all_supported)
                if name.startswith('stm32f407'):
                    self.assertEqual([r.blocksize for r in region.submap.regions], [0x4000, 0x10000, 0x20000])
                else:
                    self.assertEqual(region.blocksize, 0x400 if name == 'stm32f103c8' else
                                     0x800 if name == 'stm32f103re' else 0x20000)

    @patch('backend.FileProgrammer')
    def test_full_erase_requires_algorithm_support(self, programmer):
        worker = self.worker()
        worker.session.target.memory_map[0].flash = SimpleNamespace(is_erase_all_supported=False)
        with self.assertRaisesRegex(ValueError, '整片擦除'):
            worker.flash(str(AXF), 0x08000000, full_erase=True)
        programmer.assert_not_called()

    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_h723_connect_uses_h7_registers(self, choose):
        session = Mock()
        session.target = FakeTarget(1024, 'h723')
        choose.return_value = session
        worker = DebugWorker(queue.SimpleQueue())
        worker.connect('daplink', 'stm32h723xx', 1000000, '')
        self.assertEqual(session.target.register_reads, [0x5C001000, 0x1FF1E880])
        self.assertEqual(worker.target_name, 'stm32h723xx')
        events = []
        while not worker.events.empty():
            events.append(worker.events.get())
        info = next(data for kind, data in events if kind == 'connected')
        self.assertEqual(info['capacity'], 1024)
        self.assertEqual(info['flash_label'], 'Flash 1024KB')
        self.assertEqual(choose.call_args.kwargs['connect_mode'], 'attach')
        self.assertFalse(choose.call_args.kwargs['blocking'])

    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_horco_uses_single_packet_before_probe_open(self, choose):
        session = Mock()
        session.target = FakeTarget(1024, 'h723')
        session.probe.description = 'Horco CMSIS-DAP'
        session.options = {}
        session.open.side_effect = lambda: self.assertTrue(session.options.get('cmsis_dap.limit_packets'))
        choose.return_value = session
        worker = DebugWorker(queue.SimpleQueue())
        worker.connect('horco', 'stm32h723xx', 1000000, '')
        session.open.assert_called_once()

    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_g4_selection_on_m7_reports_model_before_reading_capacity(self, choose):
        session = Mock()
        session.target = FakeTarget()
        session.target.selected_core.name = 'Cortex-M7'
        choose.return_value = session
        worker = DebugWorker(queue.SimpleQueue())
        with patch.object(session.target, 'read16') as read16:
            with self.assertRaisesRegex(ValueError, 'Cortex-M7'):
                worker.connect('daplink', 'stm32g484cetx', 1000000, '')
            read16.assert_not_called()
        session.close.assert_called_once()
        self.assertIsNone(worker.session)

    @patch('backend.ConnectHelper.session_with_chosen_probe')
    def test_g4_connect_still_reports_actual_flash_capacity(self, choose):
        session = Mock()
        session.target = FakeTarget(128)
        choose.return_value = session
        worker = DebugWorker(queue.SimpleQueue())
        worker.connect('stlink', 'stm32g484cetx', 1000000, '')
        events = []
        while not worker.events.empty():
            events.append(worker.events.get())
        info = next(data for kind, data in events if kind == 'connected')
        self.assertEqual(info['flash_label'], 'Flash 128KB')

    def test_firmware_hex_bin_axf_equal(self):
        for extension in ('hex', 'bin', 'axf'):
            segments = firmware_segments(AXF.with_suffix('.'+extension))
            validate_firmware(segments, 128)
            if extension == 'hex':
                expected = segments
            else:
                self.assertEqual(segments, expected)

    def test_capacity_and_vector_boundaries(self):
        with self.assertRaises(ValueError):
            validate_firmware([(0x1FFF7800, b'\xAA' * 8)], 128)
        with self.assertRaises(ValueError):
            validate_firmware([(0x08000000, b'\xFF' * 8)], 128)
        with self.assertRaises(ValueError):
            validate_firmware([(0x08000000, struct.pack('<II', 0x20001000, 0x08000009)),
                               (0x0801F000, b'a')], 128)

    def test_relocated_application_vector_and_invalid_entry(self):
        base = 0x08020000
        data = struct.pack('<II', 0x24050000, base + 9) + b'\xAB' * 24
        validate_firmware([(base, data)], 1024, False, [(0x24000000, 0x24050000)])
        for reset in (base + 8, 0x08000009):
            with self.assertRaises(ValueError):
                validate_firmware([(base, struct.pack('<II', 0x24050000, reset) + b'\xAB' * 24)],
                                  1024, False, [(0x24000000, 0x24050000)])

    def test_read_variables_combined_block(self):
        worker = self.worker()
        for i, value in enumerate(struct.pack('<fI', -1.5, 0xAABBCCDD)):
            worker.session.target.ram[0x20000000 + i] = value
        worker.set_watch([manual_variable(0x20000000, 'float'), manual_variable(0x20000004, 'uint32')])
        values, count = worker.read_variables()
        self.assertEqual(count, 8)
        self.assertEqual(values['0x20000000:float'], -1.5)
        self.assertEqual(values['0x20000004:uint32'], 0xAABBCCDD)

    def test_cached_ram_read_plan_decodes_scattered_values_and_updates(self):
        worker = self.worker()
        target = worker.session.target
        nodes = [manual_variable(0x20000000 + i * 32, 'float') for i in range(8)]
        for i, node in enumerate(nodes):
            for offset, value in enumerate(struct.pack('<f', i + 0.25)):
                target.ram[node.address + offset] = value
        worker.set_watch(nodes)
        with patch('backend.plan_reads', side_effect=AssertionError('重复规划')), \
             patch.object(target, 'read_memory_block8', wraps=target.read_memory_block8) as read:
            for _ in range(3):
                values, count = worker.read_variables()
                self.assertEqual(count, 228)
                self.assertEqual(values, {node.expression: i + 0.25 for i, node in enumerate(nodes)})
            self.assertEqual(read.call_count, 3)
        worker.set_watch(nodes[:1])
        self.assertEqual(worker.read_variables()[1], 4)
        worker.set_watch([])
        self.assertEqual(worker.read_variables(), ({}, 0))

    def test_h723_axi_ram_uses_bounded_combined_reads(self):
        worker = self.worker()
        worker.target_name = 'stm32h723xx'
        worker.set_watch([manual_variable(0x24000000 + i * 32, 'uint32') for i in range(8)])
        with patch.object(worker.session.target, 'read_memory_block8', wraps=worker.session.target.read_memory_block8) as read:
            values, count = worker.read_variables()
            self.assertEqual(len(values), 8)
            self.assertEqual(count, 228)
            read.assert_called_once_with(0x24000000, 228)

    @patch('backend.FileProgrammer', FakeProgrammer)
    def test_flash_preserves_parameters_and_verifies(self):
        worker = self.worker()
        worker.flash(str(AXF.with_suffix('.hex')), 0x08000000, True)
        self.assertEqual(worker.session.target.flash[-4096:], b'\xCC' * 4096)
        options = worker.session.target.programmer_options
        self.assertEqual(options['chip_erase'], 'sector')
        self.assertTrue(options['keep_unwritten'])
        self.assertEqual(worker.session.target.reset_count, 1)
        self.assertEqual(worker.session.target.prepare_reset_count, 1)
        self.assertEqual(worker.session.target.core_registers['primask'], 0)
        events = []
        while not worker.events.empty():
            events.append(worker.events.get()[0])
        self.assertIn('flash_done', events)

    @patch('backend.FileProgrammer')
    def test_preparation_failure_stops_before_erasing(self, programmer):
        worker = self.worker()
        with patch.object(worker.session.target, 'reset_and_halt', side_effect=RuntimeError('复位失败')):
            with self.assertLogs('backend', level='ERROR'):
                worker.flash(str(AXF), 0x08000000)
        programmer.assert_not_called()
        events = []
        while not worker.events.empty():
            events.append(worker.events.get())
        self.assertIn(('flash_error', '复位失败'), events)
        self.assertEqual(worker.session.target.reset_count, 0)

    @patch('backend.FileProgrammer', FakeProgrammer)
    def test_full_erase_clears_parameters_and_programs_firmware(self):
        worker = self.worker()
        filename = AXF.with_suffix('.hex')
        worker.flash(str(filename), 0x08000000, False, True)
        target = worker.session.target
        self.assertEqual(target.flash[-4096:], b'\xFF' * 4096)
        self.assertEqual(target.programmer_options['chip_erase'], 'chip')
        self.assertFalse(target.programmer_options['keep_unwritten'])
        self.assertFalse(target.programmer_options['smart_flash'])
        for address, data in firmware_segments(filename):
            offset = address - 0x08000000
            self.assertEqual(target.flash[offset:offset + len(data)], data)
        self.assertEqual(target.reset_count, 1)

    @patch('backend.FileProgrammer')
    def test_full_erase_with_parameter_protection_rejected(self, programmer):
        worker = self.worker()
        with self.assertRaises(ValueError):
            worker.flash(str(AXF), 0x08000000, True, True)
        programmer.assert_not_called()

    @patch('backend.FileProgrammer', FakeProgrammer)
    def test_verify_failure_does_not_restart(self):
        worker = self.worker()
        worker.session.target.corrupt = True
        with self.assertLogs('backend', level='ERROR'):
            worker.flash(str(AXF.with_suffix('.hex')), 0x08000000, True)
        self.assertEqual(worker.session.target.reset_count, 0)
        events = []
        while not worker.events.empty():
            events.append(worker.events.get()[0])
        self.assertIn('flash_error', events)

    def test_wrong_chip_and_swapped_bank_rejected(self):
        for pid, options in ((0x123, 0), (0x469, 1 << 20)):
            worker = self.worker()
            worker.session.target.pid = pid
            worker.session.target.options = options
            with self.assertRaises(ValueError):
                worker.flash(str(AXF.with_suffix('.hex')), 0x08000000, True)

    def test_pack_is_available(self):
        self.assertTrue(Path(find_pack()).exists())

    def test_symbol_firmware_identity_check(self):
        worker = self.worker()
        for address, data in firmware_segments(AXF):
            offset = address - 0x08000000
            worker.session.target.flash[offset:offset + len(data)] = data
        worker.check_symbols(AXF)
        self.assertEqual(worker.events.get(), ('symbols_match', True))
        worker.session.target.flash[100] ^= 1
        worker.check_symbols(AXF)
        self.assertEqual(worker.events.get(), ('symbols_match', False))

    def test_h7_symbol_check_covers_flash_above_512kb_and_bank_boundary(self):
        worker = self.worker()
        worker.session.target = FakeTarget(2048)
        worker.session.target.memory_map = [SimpleNamespace(is_flash=True, start=0x08000000, end=0x080FFFFF),
                                            SimpleNamespace(is_flash=True, start=0x08100000, end=0x081FFFFF)]
        data = b'\xAB' * 4096
        worker.session.target.flash[0xFF800:0x100800] = data
        with patch('backend.firmware_segments', return_value=[(0x080FF800, data)]):
            worker.check_symbols('h7.axf')
            self.assertEqual(worker.events.get(), ('symbols_match', True))
            worker.session.target.flash[0x100000] ^= 1
            worker.check_symbols('h7.axf')
            self.assertEqual(worker.events.get(), ('symbols_match', False))


class UiTest(unittest.TestCase):
    def test_repeated_drag_preserves_outer_and_client_sizes(self):
        from chip_view import ChipView
        import ctypes
        import sys
        from ctypes import wintypes
        app = ChipView(enable_agent=False)
        try:
            app.geometry('1100x720+200+100')
            app.update()
            if sys.platform != 'win32':
                self.skipTest('Windows外框重绘检查')
            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(app.winfo_id(), 2)
            user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            def dimensions():
                outer, client = wintypes.RECT(), wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(outer))
                user32.GetClientRect(hwnd, ctypes.byref(client))
                return outer.right - outer.left, outer.bottom - outer.top, client.right, client.bottom
            app._move_window(SimpleNamespace(x_root=600, y_root=120))
            expected = dimensions()
            for i in range(40):
                app._drag_window(SimpleNamespace(x_root=600 + i * 5, y_root=120 + i * 2))
                app.update()
                self.assertEqual(dimensions(), expected)
            app._end_window_drag()
            app.show_workspace('monitor')
            app.update()
            app.draw_wave()
            self.assertEqual(len(app.canvas.find_withtag('wave_layer')), 1)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_drag_moves_window_and_keeps_event_loop_responsive(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        try:
            app.geometry('1100x720+180+120')
            app.update()
            wx, wy = app.winfo_x(), app.winfo_y()
            px, py = wx + 400, wy + 20
            app.menu_strip.event_generate('<ButtonPress-1>', x=400, y=20, rootx=px, rooty=py)
            for dx, dy in ((20, 10), (70, 30), (100, 60)):
                app.menu_strip.event_generate('<B1-Motion>', x=400, y=20,
                                             rootx=px + dx, rooty=py + dy, state=256)
                app.update()
            self.assertAlmostEqual(app.winfo_x(), wx + 100, delta=2)
            self.assertAlmostEqual(app.winfo_y(), wy + 60, delta=2)
            app.menu_strip.event_generate('<ButtonRelease-1>', x=400, y=20,
                                         rootx=px + 100, rooty=py + 60)
            self.assertIsNone(app._drag_origin)
            called = []
            app.after_idle(lambda: called.append(True))
            app.update()
            self.assertEqual(called, [True])
            app.settings_button.invoke()
            self.assertEqual(app.active_panel, 'appearance')
            with patch.object(app, 'refresh_probes'):
                app.sidebar_buttons['连接设置'].invoke()
            self.assertEqual(app.active_panel, 'connection')
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_drag_avoids_synchronous_full_window_repaints(self):
        import sys
        from chip_view import ChipView

        if sys.platform != 'win32':
            self.skipTest('Windows 拖动重绘策略')
        with patch.object(ChipView, 'refresh_probes'):
            app = ChipView(enable_agent=False)
        try:
            app.show_config('explorer')
            app.toggle_right_sidebar()
            app.update()
            pane = app.content_split
            with patch.object(app, '_redraw_window') as redraw:
                point = SimpleNamespace(x_root=app.winfo_rootx() + 400, y_root=app.winfo_rooty() + 10)
                app._move_window(point)
                for dx in (*range(4, 80, 4), 1):
                    app._drag_window(SimpleNamespace(x_root=point.x_root + dx, y_root=point.y_root))
                redraw.assert_not_called()
                app._end_window_drag()
                redraw.assert_called_once_with(app._native_icon_window, immediate=False)
                for sash_index, delta in ((0, 60), (1, -65)):
                    redraw.reset_mock()
                    before = pane.sashpos(sash_index)
                    x = next(x for x in range(before - 4, before + 5) if pane.identify(x, 40) == sash_index)
                    pane.event_generate('<ButtonPress-1>', x=x, y=40)
                    for step in (delta // 2, delta):
                        pane.event_generate('<B1-Motion>', x=x + step, y=40, state=256)
                        app.update_idletasks()
                    self.assertEqual(pane.sashpos(sash_index), before + delta)
                    pane.event_generate('<ButtonRelease-1>', x=x + delta, y=40)
                    deadline = time.monotonic() + .1
                    while app._split_redraw_after is not None and time.monotonic() < deadline:
                        app.update()
                        time.sleep(.005)
                    redraw.assert_called_once_with(pane.winfo_id(), immediate=False)
                    for widget in (app.dock_shell, app.workspace_panel_shell, app.right_dock_shell):
                        self.assertEqual(app._panel_regions[widget][:2], (widget.winfo_width(), widget.winfo_height()))
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_drag_from_maximized_restores_and_release_stops_moving(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        try:
            app.update()
            app._toggle_maximize()
            app.update()
            point = SimpleNamespace(x_root=app.winfo_x() + 500, y_root=app.winfo_y() + 20)
            app._move_window(point)
            app._drag_window(SimpleNamespace(x_root=point.x_root + 100, y_root=point.y_root + 80))
            app.update()
            self.assertEqual(app.state(), 'normal')
            self.assertIsNotNone(app._drag_origin)
            app._end_window_drag()
            geometry = app.geometry()
            app._drag_window(SimpleNamespace(x_root=point.x_root + 300, y_root=point.y_root + 100))
            app.update()
            self.assertEqual(app.geometry(), geometry)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_top_menu_buttons_post_menus_and_commands_work(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        try:
            app.update()
            for label, button in app.menu_buttons.items():
                menu = app.menus[label]
                with patch.object(menu, 'tk_popup') as popup, patch.object(menu, 'grab_release') as release:
                    button.invoke()
                    popup.assert_called_once_with(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
                    release.assert_called_once()
            with patch.object(app, 'refresh_probes'):
                app.show_config('connection')
            self.assertEqual(app.active_panel, 'connection')
            app.menus['查看'].invoke('放大波形窗口')
            self.assertIsNotNone(app.wave_window)
            app.close_wave_window()
            with patch.object(app.worker, 'submit') as submit:
                app.menus['工具'].invoke('停止采样')
                submit.assert_called_with('stop_sampling')
                app.menus['工具'].invoke('暂停CPU')
                submit.assert_called_with('control', 'halt')
            self.assertEqual(app.connection_frame.winfo_manager(), 'canvas')
            self.assertEqual(app.settings_button.pack_info()['side'], 'bottom')
            self.assertIs(app.settings_button.master, app.sidebar)
            self.assertEqual(app.status_label.winfo_manager(), 'canvas')
            self.assertEqual(str(app.status_label.cget('anchor')), 'center')
            app.hide_config()
            for label, name in [('连接设置', 'connection'), ('观测变量', 'variables'), ('固件烧录', 'flash')]:
                with patch.object(app, 'refresh_probes'):
                    app.sidebar_buttons[label].invoke()
                self.assertEqual(app.active_panel, name)
                app.hide_config()
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_sidebar_panels_stay_inside_main_window_and_toggle(self):
        from chip_view import ChipView
        import tkinter as tk
        app = ChipView(enable_agent=False)
        try:
            app.update()
            app.show_workspace('monitor')
            app.update()
            initial_canvas_width = app.canvas.winfo_width()
            initial_toplevels = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)]
            actions = [(button, name) for name, button in zip(('explorer', 'connection', 'variables', 'flash'), app.sidebar_buttons.values())]
            actions.append((app.settings_button, 'appearance'))
            for button, name in actions:
                with patch.object(app, 'refresh_probes'):
                    button.invoke()
                app.update()
                panel = app.config_panels[name]
                self.assertIs(panel.winfo_toplevel(), app)
                self.assertTrue(panel.winfo_ismapped())
                self.assertEqual(app.active_panel, name)
                self.assertAlmostEqual(app.dock.winfo_rootx(), app.sidebar.winfo_rootx() + app.sidebar.winfo_width(), delta=5)
                self.assertGreater(app.canvas.winfo_width(), 250)
                self.assertLess(app.canvas.winfo_width(), initial_canvas_width)
                self.assertEqual([w for w in app.winfo_children() if isinstance(w, tk.Toplevel)], initial_toplevels)
                button.invoke()
                app.update()
                self.assertIsNone(app.active_panel)
                self.assertFalse(panel.winfo_ismapped())
                self.assertAlmostEqual(app.canvas.winfo_width(), initial_canvas_width, delta=2)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_single_titlebar_keeps_resize_and_maximize(self):
        from chip_view import ChipView
        import ctypes
        import sys
        app = ChipView(enable_agent=False)
        try:
            app.update()
            if sys.platform == 'win32':
                user32 = ctypes.windll.user32
                hwnd = user32.GetAncestor(app.winfo_id(), 2)
                style = user32.GetWindowLongW(hwnd, -16)
                self.assertEqual(style & 0x00C00000, 0)
                self.assertTrue(style & 0x00040000)
                from ctypes import wintypes
                class Info(ctypes.Structure):
                    _fields_ = [('size',wintypes.DWORD),('display',wintypes.RECT),
                                ('work',wintypes.RECT),('flags',wintypes.DWORD)]
                def bounds(rect):
                    return rect.left, rect.top, rect.right, rect.bottom
                def window_bounds():
                    rect = wintypes.RECT()
                    get_frame = ctypes.WinDLL('dwmapi').DwmGetWindowAttribute
                    self.assertEqual(get_frame(ctypes.c_void_p(hwnd), 9, ctypes.byref(rect),
                                               ctypes.sizeof(rect)), 0)
                    return bounds(rect)
                original = window_bounds()
                maximize = next(w for w in app.menu_strip.winfo_children()
                                if 'image' in w.keys() and str(w.cget('image')) == str(app._window_control_icons[1]))
                maximize.invoke()
                app.update()
                self.assertTrue(app._custom_maximized or app.state() == 'zoomed')
                info = Info()
                info.size = ctypes.sizeof(info)
                monitor = user32.MonitorFromWindow(hwnd,2)
                get_info = ctypes.WinDLL('user32').GetMonitorInfoW
                self.assertTrue(get_info(ctypes.c_void_p(monitor),ctypes.byref(info)))
                actual, expected = window_bounds(), bounds(info.work)
                # DWM's visible frame can be inset a few pixels by the resize border.
                self.assertTrue(all(abs(a-b) <= 8 for a,b in zip(actual,expected)),
                                f'最大化工作区不匹配：{actual} != {expected}')
                maximize.invoke()
                app.update()
                self.assertEqual(app.state(), 'normal')
                self.assertEqual(window_bounds(),original)
            self.assertLess(app.menu_strip.winfo_y(), 10)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_appearance_applies_and_persists_without_losing_data(self):
        from chip_view import ChipView, LIGHT_THEME, THEME
        with tempfile.TemporaryDirectory() as folder, patch('chip_view.APPEARANCE_PATH', Path(folder) / 'appearance.json'):
            app = ChipView(enable_agent=False)
            try:
                app._add_watch([manual_variable(0x20000000, 'float')])
                app.settings_button.invoke()
                app.theme_var.set('浅色')
                app.accent_var.set('紫色')
                app.change_appearance()
                self.assertEqual(app.canvas.cget('background'), LIGHT_THEME['editor'])
                self.assertEqual(len(app.watch_tree.get_children()), 1)
                from tkinter import ttk
                self.assertEqual(ttk.Style(app).lookup('Accent.TButton', 'background'), '#7b61a8')
                self.assertEqual(ttk.Style(app).lookup('Project.Treeview', 'background'), LIGHT_THEME['panel'])
                self.assertEqual(ttk.Style(app).lookup('Project.Treeview', 'fieldbackground'), LIGHT_THEME['panel'])
                app.hide_config()
                app.settings_button.invoke()
                self.assertEqual(app.active_panel, 'appearance')
            finally:
                app.worker.submit('close')
                app.worker.join(timeout=3)
                app.destroy()
            app = ChipView(enable_agent=False)
            try:
                self.assertEqual(app.theme_var.get(), '浅色')
                self.assertEqual(app.accent_var.get(), '紫色')
                self.assertEqual(app.canvas.cget('background'), LIGHT_THEME['editor'])
                app.theme_var.set('深色')
                app.change_appearance()
                self.assertEqual(app.canvas.cget('background'), THEME['editor'])
            finally:
                app.worker.submit('close')
                app.worker.join(timeout=3)
                app.destroy()

    def test_configuration_menu_reuses_dialogs_and_keeps_settings(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            self.assertEqual(set(app.config_panels), {'connection', 'variables', 'flash', 'explorer'})
            self.assertIsNone(app.active_panel)
            window = app.config_panels['connection']
            with patch.object(app, 'refresh_probes'):
                app.show_config('connection')
                self.assertEqual(app.active_panel, 'connection')
                app.target_var.set('stm32f407vg')
                app.hide_config()
                app.show_config('connection')
                self.assertIs(app.config_panels['connection'], window)
                self.assertEqual(app.target_var.get(), 'stm32f407vg')
            app.show_config('flash')
            self.assertEqual(app.active_panel, 'flash')
            app.firmware_var.set(str(AXF))
            app.hide_config()
            app.show_config('flash')
            self.assertEqual(app.firmware_var.get(), str(AXF))
            self.assertIs(app.watch_tree.winfo_toplevel(), app)
            self.assertIs(app.canvas.winfo_toplevel(), app)
            self.assertIs(app.probe_combo.winfo_toplevel(), app)
            self.assertIs(app.flash_button.winfo_toplevel(), app)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_file_menu_loads_symbols_and_variable_dialog_updates_main_table(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            with patch('chip_view.filedialog.askopenfilename', return_value=str(AXF)):
                app.menus['文件'].invoke('加载 AXF / ELF…')
            self.assertIsNotNone(app.symbols)
            self.assertEqual(app.elf_var.get(), str(AXF.resolve()))
            app.show_config('variables')
            self.assertEqual(app.active_panel, 'variables')
            item = next(i for i, node in app.nodes.items() if node.expression == 'g_xv7011')
            app.symbol_tree.selection_set(item)
            app.add_selected()
            self.assertGreater(len(app.watch_tree.get_children()), 0)
            app.hide_config()
            self.assertGreater(len(app.watch_tree.get_children()), 0)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_h7_target_selection_clears_default_g4_pack(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            self.assertIn('stm32h723xx', app.target_combo['values'])
            app.target_var.set('stm32h723xx')
            app._target_changed()
            self.assertEqual(app.pack_var.get(), '')
            app.target_var.set('stm32g484cetx')
            app._target_changed()
            self.assertEqual(app.pack_var.get(), find_pack())
            app.target_var.set('stm32h723xx')
            app.pack_var.set('custom.pack')
            app._target_changed()
            self.assertEqual(app.pack_var.get(), 'custom.pack')
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()
    def test_wave_window_keeps_sampling_data_and_returns_to_main(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            app._add_watch([manual_variable(0x20000000, 'float')])
            expression = app.watch[0].expression
            app._accept_samples([(1, {expression: 1.25}, 4, 0.001)])
            with patch.object(app.worker, 'submit') as submit:
                app.open_wave_window()
                window = app.wave_window
                app.update_idletasks()
                app.open_wave_window()
                self.assertIs(app.wave_window, window)
                app._accept_samples([(1.01, {expression: 1.5}, 4, 0.001)])
                app.draw_wave()
                self.assertGreater(len(app.wave_canvas.find_all()), 10)
                app.toggle_wave_fullscreen()
                self.assertTrue(window.attributes('-fullscreen'))
                app.toggle_wave_fullscreen()
                self.assertFalse(window.attributes('-fullscreen'))
                app.close_wave_window()
                self.assertIsNone(app.wave_window)
                self.assertIsNone(app.wave_canvas)
                self.assertEqual(len(app.samples), 2)
                self.assertEqual(app.last_values[expression], 1.5)
                submit.assert_not_called()
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_wave_time_zoom_and_invalid_input(self):
        from chip_view import ChipView
        from types import SimpleNamespace
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            app.seconds_var.set('10')
            app._zoom_wave(SimpleNamespace(delta=120))
            self.assertEqual(app._wave_seconds(), 8)
            app._zoom_wave(SimpleNamespace(delta=-120))
            self.assertEqual(app._wave_seconds(), 10)
            for value, expected in [('0', 0.2), ('999', 600), ('nan', 10), ('inf', 10), ('abc', 10)]:
                app.seconds_var.set(value)
                self.assertEqual(app._wave_seconds(), expected)
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_symbol_tree_and_watch_updates(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            self.assertFalse(app.full_erase_var.get())
            app._load_symbols_path(AXF)
            app._add_watch(app.symbols.scalar_leaves(app.symbols.resolve('g_xv7011'))[:4])
            app.update_idletasks()
            self.assertEqual(len(app.watch), 4)
            self.assertEqual(len(app.watch_tree.get_children()), 4)
            self.assertGreater(len(app.symbol_tree.get_children()), 100)
            expression = app.watch[0].expression
            app._accept_samples([(1, {expression: 1.25}, 16, 0.001), (1.01, {expression: 1.5}, 16, 0.001)])
            app._refresh_values()
            app.draw_wave()
            self.assertEqual(app.last_values[expression], 1.5)
            self.assertIn('100.0 Hz', app.rate_var.get())
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()

    def test_flash_choice_passed_to_worker(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            app.connected = True
            app.firmware_var.set(str(AXF))
            for full_erase in (False, True):
                app.flashing = False
                app.full_erase_var.set(full_erase)
                with patch('chip_view.messagebox.askyesno', return_value=True) as confirm, \
                     patch.object(app.worker, 'submit') as submit:
                    app.start_flash()
                    submit.assert_called_once_with('flash', str(AXF.resolve()), 0x08000000,
                                                   not full_erase, full_erase)
                    self.assertIn('清空片内Flash' if full_erase else '保留末尾4KB',
                                  confirm.call_args.args[1])
                    self.assertEqual(app.main_flash_progress.winfo_manager(), 'grid')
            for target in ('stm32f103c8', 'stm32f407vg', 'stm32h723xx'):
                app.connected_target = target
                app.flashing = False
                app.full_erase_var.set(False)
                with patch('chip_view.messagebox.askyesno', return_value=True) as confirm, \
                     patch.object(app.worker, 'submit') as submit:
                    app.start_flash()
                    submit.assert_called_once_with('flash', str(AXF.resolve()), 0x08000000, False, False)
                    self.assertIn('按扇区擦除', confirm.call_args.args[1])
            app._end_flash(True, '校验完成')
            self.assertFalse(app.flashing)
            self.assertEqual(app.main_flash_progress.winfo_manager(), '')
        finally:
            app.worker.submit('close')
            app.worker.join(timeout=3)
            app.destroy()


if __name__ == '__main__':
    unittest.main()
