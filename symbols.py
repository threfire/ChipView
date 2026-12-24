"""读取ELF/DWARF调试信息，解析全局变量、结构体、数组及位域。"""

from dataclasses import dataclass, field, replace
from pathlib import Path
import io
import re
import struct

from elftools.common.exceptions import DWARFError
from elftools.elf.constants import SH_FLAGS
from elftools.elf.elffile import ELFFile
from elftools.dwarf.dwarf_expr import DWARFExprParser


SCALAR_FORMATS = {
    "float": (4, "<f"), "double": (8, "<d"),
    "int8": (1, "<b"), "uint8": (1, "<B"),
    "int16": (2, "<h"), "uint16": (2, "<H"),
    "int32": (4, "<i"), "uint32": (4, "<I"),
    "int64": (8, "<q"), "uint64": (8, "<Q"),
}


@dataclass
class TypeInfo:
    name: str
    size: int
    kind: str = "unsupported"
    signed: bool = False
    members: list = field(default_factory=list)
    element: "TypeInfo | None" = None
    count: int = 0
    enums: dict = field(default_factory=dict)
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Member:
    name: str
    offset: int
    type: TypeInfo
    bit_size: int = 0
    bit_shift: int = 0


@dataclass(frozen=True)
class Variable:
    expression: str
    address: int
    type: TypeInfo
    bit_size: int = 0
    bit_shift: int = 0

    @property
    def scalar(self):
        return self.type.kind in ("float", "int", "pointer", "bool", "enum") and 0 < self.type.size <= 8

    def decode(self, data):
        if not self.scalar or len(data) != self.type.size:
            raise ValueError(f"{self.expression}的类型或读取长度无效")
        if self.type.kind == "float":
            return struct.unpack("<f" if self.type.size == 4 else "<d", data)[0]
        value = int.from_bytes(data, "little", signed=self.type.signed and not self.bit_size)
        if self.bit_size:
            value = (value >> self.bit_shift) & ((1 << self.bit_size) - 1)
            if self.type.signed and value & (1 << (self.bit_size - 1)):
                value -= 1 << self.bit_size
        return value

    def display(self, value, mode="decimal"):
        if self.type.kind == "pointer":
            return f"0x{int(value):08X}"
        if self.type.kind == "float":
            return f"{value:.8g}"
        label = self.type.enums.get(value)
        if mode == "enum" and label:
            return str(label)
        if mode == "hex":
            digits = max(1, self.type.size * 2)
            return f"0x{int(value) % (1 << (self.type.size * 8)):0{digits}X}"
        return f"{value} ({label})" if label else str(value)


def manual_variable(address, typename):
    size, fmt = SCALAR_FORMATS[typename]
    value = int(address, 0) if isinstance(address, str) else address
    if value < 0 or value + size > 0x100000000:
        raise ValueError("地址超出32位地址空间")
    kind = "float" if typename in ("float", "double") else "int"
    return Variable(f"0x{value:08X}:{typename}", value,
                    TypeInfo(typename, size, kind, fmt[-1].islower() and kind == "int"))


class SymbolTable:
    def __init__(self, path, *, image=None):
        self.path = str(Path(path).resolve())
        # 持有独立字节流，ELF读取不阻塞Keil重新写入原AXF文件。
        self._stream = io.BytesIO(Path(self.path).read_bytes() if image is None else image)
        self.elf = ELFFile(self._stream)
        if self.elf.elfclass != 32 or not self.elf.little_endian or self.elf['e_machine'] != 'EM_ARM':
            raise ValueError("请选择32位小端ARM的AXF/ELF文件")
        if not self.elf.has_dwarf_info(strict=True):
            raise ValueError("文件缺少DWARF调试信息，请在Keil启用调试信息或使用GCC的调试构建")
        self.dwarf = self.elf.get_dwarf_info()
        self.expr = DWARFExprParser(self.dwarf.structs)
        self.types = {}
        self.variables = {}
        zero_address_allocated = any(section['sh_flags'] & SH_FLAGS.SHF_ALLOC
                                     and section['sh_addr'] == 0 and section['sh_size'] > 0
                                     for section in self.elf.iter_sections())
        candidates = []
        for cu in self.dwarf.iter_CUs():
            expr = DWARFExprParser(getattr(cu, 'structs', self.dwarf.structs))
            top = cu.get_top_DIE()
            filename = self._text(top, 'DW_AT_name').replace('\\', '/').split('/')[-1]
            for die in cu.iter_DIEs():
                if die.tag != 'DW_TAG_variable' or self._int(die, 'DW_AT_declaration'):
                    continue
                location = die.attributes.get('DW_AT_location')
                if location is None or not isinstance(location.value, (list, bytes)):
                    continue
                try:
                    ops = expr.parse_expr(location.value)
                    if len(ops) != 1:
                        continue
                    operation = ops[0]
                    if operation.op_name == 'DW_OP_addr':
                        address = operation.args[0]
                    elif operation.op_name == 'DW_OP_addrx':
                        address = self.dwarf.get_addr(cu, operation.args[0])
                    else:
                        continue  # 函数栈内局部变量需要调用栈上下文。
                    # GCC 链接器可能保留已裁剪变量的调试记录，并将地址清零。
                    if address == 0 and not zero_address_allocated:
                        continue
                    name_die = self._attribute_owner(die, 'DW_AT_name')
                    type_die = self._attribute_owner(die, 'DW_AT_type')
                    if name_die is None or type_die is None:
                        continue
                    name = self._text(name_die, 'DW_AT_name')
                    typeinfo = self._type(type_die.get_DIE_from_attribute('DW_AT_type'))
                    if name and typeinfo.size > 0 and 0 <= address <= 0x100000000 - typeinfo.size:
                        candidates.append((name, filename, address, typeinfo))
                except (DWARFError, KeyError, ValueError, NotImplementedError):
                    continue
        groups = {}
        for name, filename, address, info in candidates:
            groups.setdefault(name, {})[address] = (filename, info)
        for name, definitions in groups.items():
            for address, (filename, info) in definitions.items():
                key = name if len(definitions) == 1 else f"{filename}::{name}"
                if key in self.variables:
                    key = f"{key}@{address:08X}"
                self.variables[key] = Variable(key, address, info)
        if not self.variables:
            raise ValueError("文件中没有可直接读取的静态存储变量")

    def matches_image(self, path, image):
        return Path(path) == Path(self.path) and self._stream.getvalue() == image

    @staticmethod
    def _attribute_owner(die, attribute):
        """GCC 定义可以从声明或抽象记录继承名称和类型。地址始终取自定义。"""
        pending = [die]
        seen = set()
        while pending:
            entry = pending.pop()
            if entry is None or entry.offset in seen:
                continue
            seen.add(entry.offset)
            if attribute in entry.attributes:
                return entry
            for ref in ('DW_AT_abstract_origin', 'DW_AT_specification'):
                if ref in entry.attributes:
                    try:
                        pending.append(entry.get_DIE_from_attribute(ref))
                    except (DWARFError, KeyError, ValueError, NotImplementedError):
                        continue
        return None

    @staticmethod
    def _text(die, name):
        attr = die.attributes.get(name)
        return attr.value.decode('utf-8', errors='replace') if attr else ''

    @staticmethod
    def _int(die, name, default=0):
        attr = die.attributes.get(name)
        return attr.value if attr and isinstance(attr.value, int) else default

    def _offset(self, attr, die):
        if attr is None:
            return 0
        if isinstance(attr.value, int):
            return attr.value
        structs = getattr(getattr(die, 'cu', None), 'structs', None)
        ops = (DWARFExprParser(structs) if structs is not None else self.expr).parse_expr(attr.value)
        if len(ops) == 1 and ops[0].op_name in ('DW_OP_plus_uconst', 'DW_OP_constu'):
            return ops[0].args[0]
        raise ValueError("暂不支持该成员偏移表达式")

    def _type(self, die):
        if die is None:
            raise ValueError('缺少变量类型')
        if die.offset in self.types:
            return self.types[die.offset]
        if die.tag in ('DW_TAG_typedef', 'DW_TAG_const_type', 'DW_TAG_volatile_type', 'DW_TAG_restrict_type'):
            info = self._type(die.get_DIE_from_attribute('DW_AT_type'))
            alias = self._text(die, 'DW_AT_name')
            if die.tag == 'DW_TAG_typedef' and alias and alias not in (info.name, *info.aliases):
                info = replace(info, aliases=(*info.aliases, alias))
            self.types[die.offset] = info
            return info
        info = TypeInfo(self._text(die, 'DW_AT_name') or die.tag.removeprefix('DW_TAG_'), self._int(die, 'DW_AT_byte_size'))
        self.types[die.offset] = info
        if die.tag == 'DW_TAG_base_type':
            encoding = self._int(die, 'DW_AT_encoding')
            info.kind = {2: 'bool', 4: 'float', 5: 'int', 6: 'int', 7: 'int', 8: 'int'}.get(encoding, 'unsupported')
            info.signed = encoding in (5, 6)
        elif die.tag == 'DW_TAG_pointer_type':
            info.kind = 'pointer'
            info.size = info.size or 4
            info.name = 'pointer'
        elif die.tag in ('DW_TAG_structure_type', 'DW_TAG_union_type'):
            info.kind = 'struct' if die.tag == 'DW_TAG_structure_type' else 'union'
            for member in die.iter_children():
                if member.tag != 'DW_TAG_member' or self._int(member, 'DW_AT_declaration'):
                    continue
                try:
                    child = self._type(member.get_DIE_from_attribute('DW_AT_type'))
                    offset = self._offset(member.attributes.get('DW_AT_data_member_location'), member)
                except (DWARFError, KeyError, ValueError, NotImplementedError):
                    continue  # 单个成员无法定位时，仍保留结构体及其可定位成员。
                bits = self._int(member, 'DW_AT_bit_size')
                shift = 0
                if bits:
                    if 'DW_AT_data_bit_offset' in member.attributes:
                        absolute = self._int(member, 'DW_AT_data_bit_offset')
                        offset = absolute // 8
                        shift = absolute % 8
                    else:
                        shift = child.size * 8 - self._int(member, 'DW_AT_bit_offset') - bits
                    if shift < 0 or shift + bits > child.size * 8:
                        continue
                info.members.append(Member(self._text(member, 'DW_AT_name') or f"anonymous_{offset}", offset, child, bits, shift))
        elif die.tag == 'DW_TAG_array_type':
            element = self._type(die.get_DIE_from_attribute('DW_AT_type'))
            dimensions = []
            for dim in die.iter_children():
                if dim.tag == 'DW_TAG_subrange_type':
                    lower = self._int(dim, 'DW_AT_lower_bound')
                    count = self._int(dim, 'DW_AT_count', -1)
                    if count < 0:
                        count = self._int(dim, 'DW_AT_upper_bound', lower - 1) - lower + 1
                    dimensions.append(max(0, count))
            for count in reversed(dimensions[1:]):
                element = TypeInfo(f"{element.name}[{count}]", element.size * count, 'array', element=element, count=count)
            info.kind = 'array'
            info.element = element
            info.count = dimensions[0] if dimensions else 0
            info.size = info.size or element.size * info.count
            info.name = f"{element.name}[{info.count}]"
        elif die.tag == 'DW_TAG_enumeration_type':
            info.kind = 'enum'
            info.size = info.size or 4
            info.enums = {self._int(child, 'DW_AT_const_value'): self._text(child, 'DW_AT_name')
                          for child in die.iter_children() if child.tag == 'DW_TAG_enumerator'}
            info.signed = any(value < 0 for value in info.enums)
        return info

    def children(self, variable, limit=512):
        info = variable.type
        if info.kind in ('struct', 'union'):
            return [Variable(f"{variable.expression}.{m.name}", variable.address + m.offset,
                             m.type, m.bit_size, m.bit_shift) for m in info.members]
        if info.kind == 'array':
            return [Variable(f"{variable.expression}[{i}]", variable.address + info.element.size * i, info.element)
                    for i in range(min(info.count, limit))]
        return []

    def resolve(self, expression):
        # 使用实际变量名前缀，支持同名static变量的文件限定名。
        roots = [name for name in self.variables if expression == name or expression.startswith(name + '.') or expression.startswith(name + '[')]
        if not roots:
            raise ValueError("找不到变量，请加载与设备固件匹配的AXF/ELF")
        root = max(roots, key=len)
        node = self.variables[root]
        suffix = expression[len(root):]
        while suffix:
            match = re.match(r'\.([A-Za-z_]\w*)|\[(\d+)\]', suffix)
            if not match:
                raise ValueError("变量表达式仅支持成员名和固定数组下标")
            if match.group(1):
                child = next((m for m in node.type.members if m.name == match.group(1)), None)
                if child is None:
                    raise ValueError(f"找不到成员 {match.group(1)}")
                node = Variable(node.expression + match.group(), node.address + child.offset, child.type, child.bit_size, child.bit_shift)
            else:
                index = int(match.group(2))
                if node.type.kind != 'array' or index >= node.type.count:
                    raise ValueError("数组下标超出范围")
                node = Variable(node.expression + match.group(), node.address + index * node.type.element.size, node.type.element)
            suffix = suffix[match.end():]
        return node

    def scalar_leaves(self, node, limit=32):
        result = []
        def visit(item):
            if len(result) >= limit:
                return
            if item.scalar:
                result.append(item)
            else:
                for child in self.children(item, limit):
                    visit(child)
        visit(node)
        return result


def filter_variables(variables, query):
    """按变量名、类型（含 typedef）和成员名筛选，并保留所属变量。"""
    query = query.strip().casefold()
    type_matches = {}

    def matches(info):
        key = id(info)
        if key not in type_matches:
            type_matches[key] = False  # 防止异常调试信息中的循环引用。
            type_matches[key] = (any(query in name.casefold() for name in (info.name, *info.aliases))
                                 or any(query in member.name.casefold() or matches(member.type)
                                        for member in info.members)
                                 or (info.element is not None and matches(info.element)))
        return type_matches[key]

    return [(name, variable) for name, variable in sorted(variables.items())
            if not query or query in name.casefold() or matches(variable.type)]


def plan_reads(variables, max_block=256, ram_ranges=()):
    """同一RAM区域允许64字节间隔合并，单块上限256字节并保留4KB边界。"""
    blocks = []
    for node in sorted(variables, key=lambda n: n.address):
        start, end = node.address, node.address + node.type.size
        gap = 16
        if blocks and any(low <= blocks[-1][0] and max(end, blocks[-1][1]) <= high
                          for low, high in ram_ranges):
            gap = 64
        if blocks and start <= blocks[-1][1] + gap and end - blocks[-1][0] <= max_block and start // 4096 == blocks[-1][0] // 4096:
            blocks[-1] = (blocks[-1][0], max(end, blocks[-1][1]))
        else:
            blocks.append((start, end))
    return [(start, end - start) for start, end in blocks]
