"""GCC DWARF 导入回归，使用可移植的 ELF/DIE 样例。"""

from itertools import count
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from elftools.dwarf.structs import DWARFStructs
from elftools.elf.constants import SH_FLAGS

from symbols import SymbolTable


class FixtureDIE:
    offsets = count(16)

    def __init__(self, tag, *, children=(), **attrs):
        self.tag = f'DW_TAG_{tag}'
        self.offset = next(self.offsets)
        self.attributes = {f'DW_AT_{key}': SimpleNamespace(value=value, form=self._form(key, value))
                           for key, value in attrs.items()}
        self.children = list(children)
        self.cu = None

    @staticmethod
    def _form(key, value):
        if isinstance(value, FixtureDIE):
            return 'DW_FORM_ref4'
        if isinstance(value, bytes):
            return 'DW_FORM_exprloc' if key in ('location', 'data_member_location') else 'DW_FORM_string'
        if isinstance(value, bool):
            return 'DW_FORM_flag_present'
        return 'DW_FORM_data4'

    def get_DIE_from_attribute(self, name):
        return self.attributes[name].value

    def iter_children(self):
        return iter(self.children)


def address_expr(address):
    return b'\x03' + address.to_bytes(4, 'little')


class FixtureELF:
    """A Cortex-M test image with one allocated, writable region."""

    elfclass = 32
    little_endian = True

    def __init__(self, dies, start, addr_table):
        structs = DWARFStructs(little_endian=True, dwarf_format=32, address_size=4, dwarf_version=5)
        top = FixtureDIE('compile_unit', name=b'example.c')
        self.cu = SimpleNamespace(get_top_DIE=lambda: top, iter_DIEs=lambda: iter(dies), structs=structs,
                                  header={'version': 5}, cu_offset=0)
        self.dwarf = SimpleNamespace(structs=structs, iter_CUs=lambda: iter((self.cu,)),
                                     get_addr=lambda cu, slot: addr_table[slot])
        self.section = dict(sh_addr=start, sh_size=0x1000, sh_flags=SH_FLAGS.SHF_ALLOC | SH_FLAGS.SHF_WRITE,
                            sh_type='SHT_NOBITS')

        def attach(die):
            if die.cu is self.cu:
                return
            die.cu = self.cu
            for attr in die.attributes.values():
                if isinstance(attr.value, FixtureDIE):
                    attach(attr.value)
            for child in die.children:
                attach(child)

        for die in [top, *dies]:
            attach(die)

    def __getitem__(self, key):
        return {'e_machine': 'EM_ARM', 'e_type': 'ET_EXEC'}[key]

    def has_dwarf_info(self, strict=False):
        return True

    def get_dwarf_info(self):
        return self.dwarf

    def iter_sections(self):
        return iter((self.section,))

class GCCSymbolsTest(unittest.TestCase):
    def setUp(self):
        self.word = FixtureDIE('base_type', name=b'unsigned int', byte_size=4, encoding=7)
        self.base = 0x20000000

    def parse(self, *dies, start=None, addr_table=None):
        elf = FixtureELF(dies, self.base if start is None else start, addr_table or {})
        with patch('symbols.ELFFile', return_value=elf):
            return SymbolTable('gcc_fixture.elf', image=b'synthetic image')

    def test_definition_gets_structure_name_and_type_from_specification(self):
        struct_type = FixtureDIE('structure_type', name=b'Buffer', byte_size=8, children=(
            FixtureDIE('member', name=b'used', type=self.word, data_member_location=4),
        ))
        declaration = FixtureDIE('variable', name=b'buffer', type=struct_type, declaration=True, external=True)
        concrete = FixtureDIE('variable', specification=declaration, location=address_expr(self.base + 0x20))
        unresolved = FixtureDIE('variable', name=b'extern_only', type=struct_type, declaration=True)

        table = self.parse(declaration, concrete, unresolved)

        self.assertEqual(set(table.variables), {'buffer'})
        self.assertEqual(table.resolve('buffer').type.kind, 'struct')
        self.assertEqual(table.resolve('buffer.used').address, self.base + 0x24)

    def test_flexible_array_does_not_hide_fixed_fields(self):
        flexible = FixtureDIE('array_type', type=self.word, children=(FixtureDIE('subrange_type', type=self.word),))
        struct_type = FixtureDIE('structure_type', name=b'Packet', byte_size=4, children=(
            FixtureDIE('member', name=b'count', type=self.word, data_member_location=0),
            FixtureDIE('member', name=b'payload', type=flexible, data_member_location=4),
        ))
        table = self.parse(FixtureDIE('variable', name=b'packet', type=struct_type, location=address_expr(self.base)))
        self.assertEqual(table.resolve('packet.count').address, self.base)
        self.assertEqual([leaf.expression for leaf in table.scalar_leaves(table.resolve('packet'))], ['packet.count'])

    def test_indexed_address_with_abstract_origin_and_specification(self):
        declaration = FixtureDIE('variable', name=b'level', type=self.word, declaration=True)
        origin = FixtureDIE('variable', specification=declaration)
        concrete = FixtureDIE('variable', abstract_origin=origin, location=b'\xa1\x02')

        table = self.parse(declaration, origin, concrete, addr_table={2: self.base + 0x30})

        self.assertEqual(table.resolve('level').address, self.base + 0x30)

    def test_abstract_origin_does_not_supply_missing_concrete_address(self):
        origin = FixtureDIE('variable', name=b'origin_only', type=self.word, location=address_expr(self.base + 0x20),
                            declaration=True)
        concrete = FixtureDIE('variable', abstract_origin=origin, name=b'missing_address')
        live = FixtureDIE('variable', name=b'live', type=self.word, location=address_expr(self.base))

        self.assertEqual(set(self.parse(origin, concrete, live).variables), {'live'})

    def test_one_unsupported_member_does_not_drop_struct_variables(self):
        struct_type = FixtureDIE('structure_type', name=b'Device', byte_size=12, children=(
            FixtureDIE('member', name=b'first', type=self.word, data_member_location=0),
            FixtureDIE('member', name=b'dynamic', type=self.word, data_member_location=b'\x91\x00'),
            FixtureDIE('member', name=b'last', type=self.word, data_member_location=8),
        ))
        first = FixtureDIE('variable', name=b'left', type=struct_type, location=address_expr(self.base))
        second = FixtureDIE('variable', name=b'right', type=struct_type, location=address_expr(self.base + 0x20))

        table = self.parse(first, second)

        self.assertEqual(table.resolve('left.last').address, self.base + 8)
        self.assertEqual(table.resolve('right.last').address, self.base + 0x28)
        for name in ('left', 'right'):
            self.assertEqual([leaf.expression for leaf in table.scalar_leaves(table.resolve(name))],
                             [f'{name}.first', f'{name}.last'])

    def test_dropped_and_dynamic_locations_are_not_imported(self):
        dropped = FixtureDIE('variable', name=b'discarded', type=self.word, location=address_expr(0))
        local = FixtureDIE('variable', name=b'local', type=self.word, location=b'\x91\x0c')
        indirect = FixtureDIE('variable', name=b'indirect', type=self.word, location=address_expr(self.base) + b'\x06')
        live = FixtureDIE('variable', name=b'live', type=self.word, location=address_expr(self.base + 4))

        self.assertEqual(set(self.parse(dropped, local, indirect, live).variables), {'live'})

    def test_zero_is_valid_when_allocated_by_the_linker(self):
        value = FixtureDIE('variable', name=b'value', type=self.word, location=address_expr(0))

        table = self.parse(value, start=0)

        self.assertEqual(table.resolve('value').address, 0)


if __name__ == '__main__':
    unittest.main()
