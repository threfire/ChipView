"""在DebugWorker线程上执行的有类型写入、暂停快照、调用栈和FreeRTOS检查。"""
import bisect
import math
import struct
from types import SimpleNamespace


def target_of(worker, halted=False):
    if worker.session is None: raise ValueError('请先连接探针')
    target = worker.session.target
    if halted and target.get_state().name != 'HALTED': raise ValueError('请先暂停CPU')
    return target


def _memory_regions(worker):
    target = target_of(worker)
    regions = []
    for region in target.memory_map:
        is_ram = bool(getattr(region, 'is_ram', False))
        is_flash = bool(getattr(region, 'is_flash', False))
        is_rom = bool(getattr(region, 'is_rom', False))
        if is_ram or is_flash or is_rom:
            regions.append({'name': getattr(region, 'name', '') or ('RAM' if is_ram else 'Flash'),
                            'start': int(region.start), 'end': int(region.end),
                            'kind': 'RAM' if is_ram else 'Flash' if is_flash else 'ROM',
                            'writable': is_ram})
    if worker.target_name.startswith('stm32h723') and not any(
            item['start'] <= 0x24000000 and item['end'] >= 0x2404FFFF for item in regions):
        regions.append({'name': 'AXI SRAM', 'start': 0x24000000, 'end': 0x2404FFFF,
                        'kind': 'RAM', 'writable': True})
    return sorted(regions, key=lambda item: item['start'])


def memory_regions(worker):
    target = target_of(worker)
    return {'regions': _memory_regions(worker), 'state': target.get_state().name}


def _memory_region(worker, address, length, writable=False):
    if not 1 <= length <= 4096 or not 0 <= address <= 0x100000000 - length:
        raise ValueError('读取范围须为1～4096字节且地址有效')
    region = next((item for item in _memory_regions(worker)
                   if item['start'] <= address and address + length - 1 <= item['end']), None)
    if region is None:
        raise ValueError('地址范围须完整位于RAM、Flash或ROM区域内')
    if writable and region['kind'] != 'RAM':
        raise ValueError('仅允许写入RAM，Flash写入请使用固件烧录')
    return region


def read_block(target, address, length):
    """对齐时直接打包 pyOCD 的 32 位块，避免先在 Python 中逐字拆成字节列表。"""
    read_words = getattr(target, 'read_memory_block32', None)
    if read_words and (address | length) & 3 == 0:
        try:
            words = read_words(address, length // 4)
        except NotImplementedError:
            pass
        else:
            if len(words) != length // 4:
                raise RuntimeError(f'0x{address:08X}读取长度不足')
            return struct.pack(f'<{len(words)}I', *words)
    data = bytes(target.read_memory_block8(address, length))
    if len(data) != length:
        raise RuntimeError(f'0x{address:08X}读取长度不足')
    return data


def read_memory(worker, address, length, raw=False):
    target = target_of(worker)
    address = int(address, 0) if isinstance(address, str) else int(address)
    length = int(length)
    region = _memory_region(worker, address, length)
    data = read_block(target, address, length)
    return {'address': address, 'length': length, 'data': data if raw else data.hex(), 'region': region,
            'state': target.get_state().name}


def write_memory(worker, address, data_hex, expected=None):
    target = target_of(worker, halted=True)
    address = int(address, 0) if isinstance(address, str) else int(address)
    try:
        data = bytes.fromhex(data_hex)
    except ValueError as exc:
        raise ValueError('请输入偶数个有效十六进制字符') from exc
    if not 1 <= len(data) <= 16:
        raise ValueError('单次内存编辑长度为1～16字节')
    region = _memory_region(worker, address, len(data), writable=True)
    if expected is not None and read_block(target, address, len(data)) != expected:
        raise ValueError('选中位置的内容已变化，请刷新后重新确认')
    target.write_memory_block8(address, data)
    actual = bytes(target.read_memory_block8(address, len(data)))
    if actual != data:
        raise RuntimeError('写入后读回校验失败')
    return {'address': address, 'bytes_written': len(data), 'verified': True,
            'region': region, 'state': target.get_state().name}


def verify_symbols(worker):
    if worker.symbol_table is None: raise ValueError('请加载与设备固件匹配的AXF/ELF')
    if worker.symbols_verified is None: worker.check_symbols(worker.symbol_table.path)
    if worker.symbols_verified is not True: raise ValueError('符号文件与设备固件不匹配')


def write_variable(worker, node, text, allow_running=False):
    from agent_api import AgentAPI
    if allow_running and node.bit_size:
        raise ValueError('位域与相邻字段共享存储字，运行中修改须暂停CPU')
    target = target_of(worker, halted=not allow_running)
    if not node.scalar: raise ValueError('请选择一个标量成员')
    if not node.expression.startswith('0x'): verify_symbols(worker)
    if node.type.kind == 'float':
        value = float(text)
        if not math.isfinite(value): raise ValueError('请输入有限数值')
        data = struct.pack('<f' if node.type.size == 4 else '<d', value)
    else:
        value = int(text, 0)
        bits = node.bit_size or node.type.size * 8
        low, high = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if node.type.signed else (0, (1 << bits) - 1)
        if not low <= value <= high: raise ValueError(f'数值范围为{low}～{high}')
        if node.type.kind == 'bool' and value not in (0, 1): raise ValueError('布尔值须为0或1')
        if node.bit_size:
            current = int.from_bytes(bytes(target.read_memory_block8(node.address, node.type.size)), 'little')
            mask = ((1 << bits) - 1) << node.bit_shift
            current = (current & ~mask) | ((value & ((1 << bits) - 1)) << node.bit_shift)
            data = current.to_bytes(node.type.size, 'little')
        else:
            data = value.to_bytes(node.type.size, 'little', signed=node.type.signed)
    if allow_running:
        ram = any(getattr(region, 'is_ram', False) and region.start <= node.address
                  and node.address + len(data) <= region.end + 1 for region in target.memory_map)
        axi = worker.target_name.startswith('stm32h723') and 0x24000000 <= node.address < node.address + len(data) <= 0x24050000
        if not ram and not axi: raise ValueError('变量不在已知RAM区域，运行中写入仅允许RAM标量')
        target.write_memory_block8(node.address, data)
        actual = bytes(target.read_memory_block8(node.address, len(data)))
        if actual != data:
            raise RuntimeError('写入已执行，但读回值已变化；运行中的CPU可能更新了该变量')
    else:
        AgentAPI(worker).write_memory(hex(node.address), data.hex())
        actual = data
    values = worker.read_once()
    return {'message': f'{node.expression} = {node.display(node.decode(data))}' +
            (' · 运行中写入，程序可能随即更新' if allow_running else ''), 'values': values,
            'readback': actual.hex(), 'cpu_halted': not allow_running}


def snapshot(worker):
    target = target_of(worker)
    if worker.symbol_table and any(not node.expression.startswith('0x') for node in worker.variables):
        verify_symbols(worker)
    was_running = target.get_state().name != 'HALTED'
    worker.stop_sampling()
    try:
        if was_running: target.halt()
        target.get_state()
        values = worker.read_once()
    finally:
        if was_running: target.resume()
    return {'message': '暂停快照已完成，CPU已恢复运行' if was_running else '暂停快照已完成，CPU保持暂停',
            'values': values, 'resumed': was_running,
            'note': '暂停CPU期间读取；DMA等总线主设备及数据缓存仍受目标硬件配置影响'}


def function_at(table, address):
    if not hasattr(table, '_function_ranges'):
        section = table.elf.get_section_by_name('.symtab')
        table._function_ranges = sorted((int(s['st_value']) & ~1, int(s['st_size']), s.name)
                                        for s in section.iter_symbols() if s['st_info']['type'] == 'STT_FUNC') if section else []
        table._function_starts = [item[0] for item in table._function_ranges]
    index = bisect.bisect_right(table._function_starts, address & ~1) - 1
    if index >= 0:
        start, size, name = table._function_ranges[index]
        if start <= (address & ~1) < start + max(size, 2): return f'{name}+0x{(address & ~1) - start:X}'
    return '未知函数'


def call_stack(worker, max_frames=64):
    from elftools.dwarf.callframe import FDE
    target = target_of(worker, halted=True)
    verify_symbols(worker)
    table = worker.symbol_table
    registers = dict(enumerate(target.read_core_registers_raw([f'r{i}' for i in range(13)] + ['sp', 'lr', 'pc'])))
    if not hasattr(table, '_cfi_entries'):
        entries = table.dwarf.CFI_entries() if table.dwarf.has_CFI() else table.dwarf.EH_CFI_entries() if table.dwarf.has_EH_CFI() else []
        table._cfi_entries = sorted((e['initial_location'], e['initial_location'] + e['address_range'], e)
                                    for e in entries if isinstance(e, FDE))
    frames, seen, reason = [], set(), '已到调用栈末端'
    for index in range(max_frames):
        pc, sp = registers.get(15, 0) & ~1, registers.get(13, 0)
        if not pc or (pc, sp) in seen: break
        seen.add((pc, sp))
        frames.append({'level': index, 'pc': f'0x{pc:08X}', 'sp': f'0x{sp:08X}', 'function': function_at(table, pc)})
        lookup = pc if index == 0 else max(0, pc - 2)
        entry = next((e for a, b, e in table._cfi_entries if a <= lookup < b), None)
        if entry is None:
            reason = '当前函数缺少调用帧信息，回溯在此停止'; break
        rows = entry.get_decoded().table
        row = next((item for item in reversed(rows) if item['pc'] <= lookup), None)
        if row is None: reason = '调用帧规则不可用'; break
        cfa = row['cfa']
        if cfa.expr is not None or cfa.reg not in registers:
            reason = '当前调用帧需要暂未支持的动态表达式'; break
        frame_address = registers[cfa.reg] + cfa.offset
        restored = dict(registers)
        try:
            for reg, rule in row.items():
                if not isinstance(reg, int): continue
                if rule.type == 'OFFSET': restored[reg] = target.read32(frame_address + rule.arg)
                elif rule.type == 'VAL_OFFSET': restored[reg] = frame_address + rule.arg
                elif rule.type == 'REGISTER': restored[reg] = registers[rule.arg]
                elif rule.type == 'UNDEFINED': restored.pop(reg, None)
                elif rule.type != 'SAME_VALUE': raise ValueError('调用帧使用动态寄存器规则')
        except (KeyError, ValueError) as exc:
            reason = str(exc); break
        return_register = entry.cie['return_address_register']
        if return_register not in restored: break
        restored[15], restored[13] = restored[return_register], frame_address
        registers = restored
    else: reason = f'已达到{max_frames}层回溯上限'
    return {'frames': frames, 'note': reason}


def threads(worker):
    from pyocd.rtos.freertos import FreeRTOSThreadProvider
    from pyocd.debug.elf.elf import ELFBinaryFile
    target = target_of(worker, halted=True)
    verify_symbols(worker)
    core = target.selected_core
    table = worker.symbol_table
    key = (core, table)
    if getattr(worker, '_rtos_key', None) != key:
        section = table.elf.get_section_by_name('.symtab')
        symbols = {s.name: int(s['st_value']) for s in section.iter_symbols()} if section else {}
        core.elf = ELFBinaryFile(table.path)
        provider = FreeRTOSThreadProvider(core)
        if not provider.init(SimpleNamespace(get_symbol_value=lambda name: symbols.get(name))):
            raise ValueError('当前固件缺少FreeRTOS任务符号或使用了不支持的任务布局')
        provider.read_from_target = True
        worker._rtos_key, worker._rtos_provider = key, provider
    provider = worker._rtos_provider
    provider.invalidate()
    # 暂停期间run_token保持不变，手动刷新仍需重新读取任务列表。
    provider._last_run_token = -1
    tasks = [{'id': f'0x{thread.unique_id:08X}', 'name': thread.name, 'state': thread.description,
              'sp': f'0x{thread.get_stack_pointer():08X}' if hasattr(thread, 'get_stack_pointer') else '',
              'current': thread.is_current} for thread in provider.get_threads()]
    return {'tasks': tasks, 'note': 'FreeRTOS任务列表' if tasks else '调度器尚未运行或任务列表为空'}


def execute(worker, action, *args):
    from agent_api import AgentAPI
    api = AgentAPI(worker)
    if action == 'snapshot': result = snapshot(worker)
    elif action == 'write': result = write_variable(worker, *args)
    elif action == 'write_live': result = write_variable(worker, *args, allow_running=True)
    elif action == 'write_ui':
        state = target_of(worker).get_state().name
        result = write_variable(worker, *args, allow_running=state != 'HALTED')
    elif action == 'memory_regions': result = memory_regions(worker)
    elif action == 'memory_read': result = read_memory(worker, *args)
    elif action == 'memory_write': result = write_memory(worker, *args)
    elif action == 'registers':
        result = api.read_registers([f'r{i}' for i in range(13)] + ['sp', 'lr', 'pc', 'xpsr', 'msp', 'psp', 'control', 'primask', 'basepri'])
    elif action == 'stack': result = call_stack(worker)
    elif action == 'tasks': result = threads(worker)
    elif action == 'breakpoints':
        target = target_of(worker, halted=True)
        result = [f'0x{address:08X}' for address in target.selected_core.bp_manager.get_breakpoints()]
    elif action == 'set_breakpoint': result = api.set_breakpoint(*args)
    elif action == 'remove_breakpoint': result = api.remove_breakpoint(*args)
    elif action == 'step': result = api.control('step')
    else: raise ValueError('未知调试操作')
    worker.emit('debug_result', (action, result))
