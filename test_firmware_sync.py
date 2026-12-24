"""固件、符号和芯片 Flash 核对的无硬件回归用例。"""

import io
from pathlib import Path
import queue
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from elftools.elf.elffile import ELFFile
from intelhex import IntelHex

from backend import DebugWorker, FLASH_BASE
from symbols import TypeInfo, Variable, manual_variable
from test_debug import FakeProgrammer, FakeTarget


VECTOR = struct.pack('<II', 0x24050000, FLASH_BASE + 13)
CODE = b'\x00\xbf\x00\xbf'
INITIALIZED_DATA = b'\x12\x34\x56\x78'


def gcc_elf(code=CODE):
    """构造带四字节对齐间隙、Flash 中的 RAM 初值和 BSS 的 ARM ELF。"""
    names = b'\0.isr_vector\0.text\0.data\0.bss\0.shstrtab\0'
    text = VECTOR + bytes(4) + code
    image = bytearray(0x200)
    image[:16] = b'\x7fELF\x01\x01\x01' + bytes(9)
    struct.pack_into('<HHIIIIIHHHHHH', image, 16, 2, 40, 1, FLASH_BASE + 13,
                     52, 0x100, 0, 52, 32, 2, 40, 6, 5)
    struct.pack_into('<IIIIIIII', image, 52, 1, 0x80, FLASH_BASE, FLASH_BASE,
                     len(text), len(text), 5, 4)
    struct.pack_into('<IIIIIIII', image, 84, 1, 0xA0, 0x24000000, FLASH_BASE + 16, 4, 16, 6, 4)
    image[0x80:0x80 + len(text)] = text
    image[0xA0:0xA4] = INITIALIZED_DATA
    image[0xB0:0xB0 + len(names)] = names

    sections = [
        (b'.isr_vector', 1, 2, FLASH_BASE, 0x80, 8),
        (b'.text', 1, 6, FLASH_BASE + 12, 0x8C, 4),
        (b'.data', 1, 3, 0x24000000, 0xA0, 4),
        (b'.bss', 8, 3, 0x24000004, 0xA4, 12),
        (b'.shstrtab', 3, 0, 0, 0xB0, len(names)),
    ]
    for index, (name, kind, flags, address, offset, size) in enumerate(sections, 1):
        struct.pack_into('<IIIIIIIIII', image, 0x100 + index * 40,
                         names.index(name), kind, flags, address, offset, size, 0, 0, 4, 0)
    return bytes(image)


class FixtureSymbols:
    # 固件解析使用真实 ELF，替代件只省去测试所不需要的 DWARF 符号。
    def __init__(self, path, *, image):
        self.path = str(Path(path).resolve())
        self.image = image
        self.elf = ELFFile(io.BytesIO(image))

    def matches_image(self, path, image):
        return Path(path) == Path(self.path) and image == self.image


class FirmwareSyncTest(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary).resolve()
        self.target = FakeTarget(1024, 'h723')
        self.worker = DebugWorker(queue.SimpleQueue())
        self.worker.session = SimpleNamespace(target=self.target)
        self.worker.target_name = 'stm32h723xx'
        self.old_symbols = FixtureSymbols(self.root / 'MDK-ARM' / 'Board.axf', image=gcc_elf(b'old!'))
        self.worker.set_symbols(self.old_symbols)
        self.elf = self.root / 'Board.elf'
        self.elf.write_bytes(gcc_elf())
        self.enterContext(patch('backend.SymbolTable', FixtureSymbols))

    def drain_events(self):
        drained = []
        while not self.worker.events.empty():
            drained.append(self.worker.events.get_nowait())
        return drained

    def test_elf_flash_loads_exact_image_even_if_file_is_replaced_while_programming(self):
        elf_path = self.elf

        class UpdatingProgrammer(FakeProgrammer):
            def commit(self):
                super().commit()
                elf_path.write_bytes(gcc_elf(b'new!'))

        with patch('backend.FileProgrammer', UpdatingProgrammer):
            self.assertTrue(self.worker.flash(elf_path, FLASH_BASE))

        table = self.worker.symbol_table
        self.assertIsNot(table, self.old_symbols)
        self.assertEqual(table.path, str(elf_path))
        self.assertEqual(table.image, gcc_elf())
        self.assertNotEqual(table.image, elf_path.read_bytes())
        self.assertIn(('flash_symbols', (elf_path, table, '', True)), self.drain_events())
        self.assertTrue(self.worker.check_symbols(elf_path))
        self.assertTrue(self.worker.symbols_verified)

    def test_hex_detects_matching_elf_without_padding_and_checks_flash_data(self):
        hex_path = self.elf.with_suffix('.hex')
        hex_image = IntelHex()
        for address, data in ((FLASH_BASE, VECTOR), (FLASH_BASE + 12, CODE),
                              (FLASH_BASE + 16, INITIALIZED_DATA)):
            hex_image.puts(address, data)
        hex_image.write_hex_file(str(hex_path))

        with patch('backend.FileProgrammer', FakeProgrammer):
            self.assertTrue(self.worker.flash(hex_path, FLASH_BASE))

        table = self.worker.symbol_table
        self.assertEqual(table.path, str(self.elf))
        self.assertIn(('flash_symbols', (hex_path, table, '', False)), self.drain_events())
        self.assertEqual(bytes(self.target.flash[8:12]), b'\xCC' * 4)
        self.assertTrue(self.worker.check_symbols(self.elf))
        self.target.flash[17] ^= 1
        self.assertFalse(self.worker.check_symbols(self.elf, report_details=True))
        self.assertFalse(self.worker.symbols_verified)
        self.assertIn(('firmware_check_result', (table, self.elf, False, '首个不一致地址 0x08000011')),
                      self.drain_events())

    def test_failed_flash_keeps_previous_symbols_unverified(self):
        self.worker.symbols_verified = True
        self.target.corrupt = True
        with patch('backend.FileProgrammer', FakeProgrammer), self.assertLogs('backend', level='ERROR'):
            self.assertFalse(self.worker.flash(self.elf, FLASH_BASE))
        self.assertIs(self.worker.symbol_table, self.old_symbols)
        self.assertIsNone(self.worker.symbols_verified)
        events = [name for name, _ in self.drain_events()]
        self.assertNotIn('flash_symbols', events)
        self.assertIn('flash_error', events)

    def test_stale_symbols_block_reads_then_matching_elf_reads_nonzero_axi_values(self):
        address = 0x24000000
        word = Variable('sample.count', address, TypeInfo('uint32', 4, 'int'))
        floating = Variable('sample.value', address + 4, TypeInfo('float', 4, 'float'))
        self.worker.set_watch([word, floating])
        for offset, data in ((0, VECTOR), (12, CODE), (16, INITIALIZED_DATA)):
            self.target.flash[offset:offset + len(data)] = data
        self.target.ram.update({address + offset: byte for offset, byte in enumerate(struct.pack('<If', 42, -3.25))})
        with self.assertRaisesRegex(ValueError, 'Board.axf.*不一致'):
            self.worker.read_once()
        self.assertFalse(self.worker.symbols_verified)
        self.assertNotIn('samples', [kind for kind, _ in self.drain_events()])
        with self.assertRaisesRegex(ValueError, 'Board.axf.*不一致'):
            self.worker.start_sampling(100)
        self.assertFalse(self.worker.sampling)

        self.worker.set_symbols(FixtureSymbols(self.elf, image=gcc_elf()))
        self.target.read_memory_block32 = lambda addr, count: struct.unpack(
            f'<{count}I', bytes(self.target.read_memory_block8(addr, 4 * count)))
        self.worker.start_sampling(100)
        try:
            self.assertTrue(self.worker.sampling)
            self.assertTrue(self.worker.symbols_verified)
            self.assertEqual(self.worker.read_once(), {'sample.count': 42, 'sample.value': -3.25})
        finally:
            self.worker.stop_sampling()

    def test_actual_zero_is_preserved_and_single_read_warns_if_dcache_is_on(self):
        node = manual_variable(0x24000000, 'uint32')
        self.worker.set_watch([node])
        self.target.get_state = lambda: SimpleNamespace(name='RUNNING')
        with patch.object(self.target, 'read32', return_value=1 << 16) as read_ccr:
            self.assertEqual(self.worker.read_once(diagnose_zero=True), {node.expression: 0})
            read_ccr.assert_called_once_with(0xE000ED14)
        events = self.drain_events()
        self.assertEqual(events[0][1][0][1], {node.expression: 0})
        self.assertIn('D-Cache 已启用', events[1][1])
        self.assertFalse(self.worker.symbols_verified is True)
        self.assertEqual(self.target.prepare_reset_count, 0)
