"""Agent调试操作；所有方法在DebugWorker线程内执行。"""

import csv
from dataclasses import asdict
import math
from pathlib import Path
import statistics
import time

from backend import find_pack, list_probes
from project import scan_project
from symbols import SymbolTable
from analysis_tools import MAX_WATCH


TOOL_NAMES = ('status', 'list_probes', 'open_project', 'connect', 'disconnect', 'load_symbols',
              'list_variables', 'describe_variable', 'read_variables', 'read_memory', 'capture',
              'read_registers', 'control', 'set_breakpoint', 'remove_breakpoint', 'flash_firmware', 'write_memory',
              'write_variable', 'snapshot', 'call_stack', 'threads')


def json_value(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    return value


class AgentAPI:
    def __init__(self, worker):
        self.worker = worker

    def execute(self, name, arguments):
        if name not in TOOL_NAMES:
            raise ValueError('未知Agent工具')
        if getattr(self.worker.prbs_stream, 'busy', False) and name not in ('status', 'list_variables', 'describe_variable'):
            raise RuntimeError('辨识期间保留控制通道，请先停止辨识')
        if self.worker.demo and name not in ('status', 'list_variables', 'describe_variable', 'read_variables', 'capture', 'read_memory'):
            raise RuntimeError('模拟设备仅提供只读数据')
        return json_value(getattr(self, name)(**arguments))

    def _target(self):
        if self.worker.session is None:
            raise RuntimeError('请先连接探针')
        return self.worker.session.target

    def _table(self, verify=False):
        table = self.worker.symbol_table
        if table is None:
            raise ValueError('请先打开工程或加载与设备固件匹配的AXF/ELF')
        if verify:
            self._target()
            if self.worker.symbols_verified is None:
                self.worker.check_symbols(table.path)
            if self.worker.symbols_verified is False:
                raise ValueError('符号文件与芯片Flash不匹配，请加载同次编译生成的AXF/ELF')
        return table

    def _nodes(self, expressions):
        if not expressions or len(expressions) > MAX_WATCH:
            raise ValueError(f'请提供1～{MAX_WATCH}个变量表达式')
        table = self._table(verify=True)
        nodes = []
        for expression in expressions:
            root = table.resolve(expression)
            leaves = table.scalar_leaves(root, limit=MAX_WATCH + 1)
            for node in leaves:
                if not any(item.expression == node.expression for item in nodes):
                    nodes.append(node)
        if not nodes or len(nodes) > MAX_WATCH:
            raise ValueError(f'展开后须为1～{MAX_WATCH}个可读取标量，请选择具体成员')
        return nodes

    def status(self):
        session = self.worker.session
        return {'demo': self.worker.demo, 'experiment': bool(getattr(self.worker.prbs_stream, 'busy', False)),
                'connected': session is not None, 'target': self.worker.target_name,
                'state': str(session.target.get_state()) if session else None,
                'sampling': self.worker.sampling, 'watch_count': len(self.worker.variables),
                'symbols': self.worker.symbol_table.path if self.worker.symbol_table else None,
                'symbols_verified': self.worker.symbols_verified,
                'project': self.worker.project_root, 'thread_serialized': True}

    def list_probes(self):
        return [{'uid': uid, 'description': description} for uid, description in list_probes()]

    def open_project(self, path, target_index=0):
        if self.worker.sampling:
            raise ValueError('请先停止界面采样再切换工程')
        root = Path(path).resolve()
        targets = scan_project(root)
        if not 0 <= target_index < len(targets):
            raise ValueError('工程目标下标超出范围')
        selected = targets[target_index]
        table = SymbolTable(selected.symbols[0]) if selected.symbols else None
        if self.worker.session and self.worker.target_name != selected.target:
            self.worker.disconnect()
        self.worker.set_project(root, targets, target_index)
        self.worker.set_symbols(table)
        self.worker.set_watch([])
        self.worker.emit('agent_project', (root, targets, target_index, table))
        return {'root': root, 'selected_index': target_index,
                'targets': [asdict(item) for item in targets], 'connected': self.worker.session is not None}

    def connect(self, uid='', target='', frequency=1000000, pack=''):
        if not target and self.worker.project_targets:
            target = self.worker.project_targets[self.worker.selected_target].target
        target = target.strip().lower()
        if not target:
            raise ValueError('请指定target或先打开可识别芯片的工程')
        if not 10000 <= frequency <= 20000000:
            raise ValueError('调试时钟须为10000～20000000Hz')
        if not uid:
            probes = list_probes()
            if len(probes) != 1:
                raise ValueError('请从list_probes结果指定探针uid')
            uid = probes[0][0]
        if self.worker.session:
            current_uid = self.worker.session.probe.unique_id
            current_target = self.worker.target_name
            if self.worker.check_connection():
                if current_uid == uid and current_target == target:
                    return {**self.status(), 'reused_session': True}
                raise ValueError('已有调试会话，请明确断开后更换探针或芯片')
        self.worker.connect(uid, target, frequency, pack or find_pack(target))
        return self.status()

    def disconnect(self):
        self.worker.disconnect()
        return self.status()

    def load_symbols(self, path, verify=True):
        if self.worker.sampling:
            raise ValueError('请先停止界面采样再加载符号')
        table = SymbolTable(path)
        self.worker.set_symbols(table)
        self.worker.set_watch([])
        self.worker.emit('agent_symbols', table)
        if verify and self.worker.session:
            self.worker.check_symbols(table.path)
        return {'path': table.path, 'variables': len(table.variables), 'verified': self.worker.symbols_verified}

    def list_variables(self, query='', offset=0, limit=100):
        if offset < 0 or not 1 <= limit <= 200:
            raise ValueError('offset须为非负数，limit须为1～200')
        table = self._table()
        names = sorted(name for name in table.variables if query.lower() in name.lower())
        return {'total': len(names), 'offset': offset,
                'variables': [self._describe(table.variables[name]) for name in names[offset:offset + limit]]}

    @staticmethod
    def _describe(node):
        return {'expression': node.expression, 'address': f'0x{node.address:08X}', 'type': node.type.name,
                'size': node.type.size, 'scalar': node.scalar}

    def describe_variable(self, expression):
        table = self._table()
        node = table.resolve(expression)
        return {**self._describe(node), 'children': [self._describe(child) for child in table.children(node, limit=100)],
                'array_count': node.type.count if node.type.kind == 'array' else None}

    def read_variables(self, expressions):
        nodes = self._nodes(expressions)
        original = self.worker.variables
        try:
            self.worker.set_watch(nodes)
            values, byte_count = self.worker.read_variables()
            return {'values': values, 'bytes_read': byte_count, 'cpu_state': str(self._target().get_state())}
        finally:
            self.worker.set_watch(original)

    def write_variable(self, expression, value, allow_running=True):
        from debug_tools import write_variable
        table = self._table(verify=True)
        return {'result': write_variable(self.worker, table.resolve(expression), value,
                                         allow_running=allow_running)}

    def snapshot(self):
        from debug_tools import snapshot
        return snapshot(self.worker)

    def call_stack(self):
        from debug_tools import call_stack
        return call_stack(self.worker)

    def threads(self):
        from debug_tools import threads
        return threads(self.worker)

    def read_memory(self, address, length=64):
        start = int(address, 0)
        if not 1 <= length <= 65536 or not 0 <= start <= 0x100000000 - length:
            raise ValueError('读取须在32位地址范围内，长度为1～65536字节')
        target = self._target()
        data = b''.join(bytes(target.read_memory_block8(start + offset, min(1024, length - offset)))
                        for offset in range(0, length, 1024))
        if len(data) != length:
            raise RuntimeError('探针返回的数据长度不足')
        return {'address': f'0x{start:08X}', 'length': length, 'hex': data.hex(' ')}

    def capture(self, expressions, duration=1.0, frequency=100, sample_limit=1000, csv_path=''):
        epoch = self.worker.request_epoch or self.worker.capture_epoch
        if epoch is not self.worker.capture_epoch:
            raise RuntimeError('排队中的采集已取消')
        if not math.isfinite(duration) or not 0.05 <= duration <= 10 or not math.isfinite(frequency) or not 1 <= frequency <= 2000:
            raise ValueError('采样时长须为0.05～10秒，频率为1～2000Hz')
        if not 0 <= sample_limit <= 2000:
            raise ValueError('返回样本数须为0～2000')
        if self.worker.sampling:
            raise ValueError('界面正在采样，可先停止采样或使用read_variables单次读取')
        nodes = self._nodes(expressions)
        original = self.worker.variables
        if getattr(self.worker.prbs_stream, 'busy', False):
            raise RuntimeError('辨识期间无法开始独占采集')
        rows, durations = [], []
        try:
            self.worker.set_watch(nodes)
            self.worker.sampling = True
            start, next_read = time.perf_counter(), time.perf_counter()
            while time.perf_counter() - start < duration and len(rows) < 20000:
                if epoch is not self.worker.capture_epoch:
                    raise RuntimeError('采集已取消，优先处理设备控制请求')
                delay = next_read - time.perf_counter()
                if delay > 0:
                    time.sleep(min(delay, 0.002))
                    continue
                begin = time.perf_counter()
                values, _ = self.worker.read_variables()
                end = time.perf_counter()
                rows.append({'time_s': begin - start, **values})
                durations.append(end - begin)
                next_read = max(next_read + 1 / frequency, end)
        finally:
            self.worker.sampling = False
            self.worker.set_watch(original)
        summaries = {}
        for node in nodes:
            values = [row[node.expression] for row in rows if math.isfinite(row[node.expression])]
            summaries[node.expression] = ({'min': min(values), 'max': max(values), 'mean': statistics.mean(values),
                                           'stdev': statistics.pstdev(values)} if values else {})
        if csv_path:
            with Path(csv_path).open('w', newline='', encoding='utf-8-sig') as stream:
                writer = csv.DictWriter(stream, fieldnames=['time_s'] + [node.expression for node in nodes])
                writer.writeheader(); writer.writerows(rows)
        elapsed = rows[-1]['time_s'] - rows[0]['time_s'] if len(rows) > 1 else 0
        stride = max(1, math.ceil(len(rows) / sample_limit)) if sample_limit else len(rows) + 1
        return {'frames': len(rows), 'requested_hz': frequency,
                'actual_hz': (len(rows) - 1) / elapsed if elapsed else 0,
                'mean_read_ms': statistics.mean(durations) * 1000 if durations else 0,
                'summary': summaries, 'samples': rows[::stride] if sample_limit else [],
                'csv_path': str(Path(csv_path).resolve()) if csv_path else None,
                'cpu_state': str(self._target().get_state())}

    def read_registers(self, names=None):
        target = self._target()
        if target.get_state().name != 'HALTED':
            raise ValueError('读取CPU寄存器前请明确执行control(halt)，读取后由调用方决定是否resume')
        names = names or ['r0', 'r1', 'r2', 'r3', 'r12', 'sp', 'lr', 'pc', 'xpsr']
        allowed = {f'r{i}' for i in range(16)} | {'sp', 'lr', 'pc', 'xpsr', 'msp', 'psp', 'primask', 'basepri', 'faultmask', 'control'}
        if not 1 <= len(names) <= 32 or not set(names) <= allowed:
            raise ValueError('请提供1～32个有效Cortex-M寄存器名')
        values = target.read_core_registers_raw(names)
        return dict(zip(names, [f'0x{value:08X}' for value in values]))

    def control(self, action):
        if action == 'step':
            target = self._target()
            if target.get_state().name != 'HALTED':
                raise ValueError('单步前请先暂停CPU')
            self.worker.stop_sampling()
            target.step()
        elif action in ('halt', 'resume', 'reset'):
            self.worker.control(action)
        elif action == 'stop_sampling':
            self.worker.stop_sampling()
        else:
            raise ValueError('action支持halt、resume、reset、step和stop_sampling')
        return self.status()

    def set_breakpoint(self, address):
        from pyocd.core.target import Target
        target = self._target()
        if target.get_state().name != 'HALTED':
            raise ValueError('设置硬件断点前请先暂停CPU')
        value = int(address, 0)
        if not 0 <= value < 0x100000000 or value % 2:
            raise ValueError('断点须为32位地址范围内的半字对齐地址')
        if not target.set_breakpoint(value, Target.BreakpointType.HW):
            raise RuntimeError('硬件断点设置失败，可能已用完可用断点')
        return {'address': f'0x{value:08X}', 'type': 'hardware', 'set': True}

    def remove_breakpoint(self, address):
        target = self._target()
        if target.get_state().name != 'HALTED':
            raise ValueError('移除断点前请先暂停CPU')
        value = int(address, 0)
        if not 0 <= value < 0x100000000 or value % 2:
            raise ValueError('断点须为32位地址范围内的半字对齐地址')
        target.remove_breakpoint(value)
        return {'removed': address}

    def write_memory(self, address, data_hex):
        start = int(address, 0)
        data = bytes.fromhex(data_hex)
        if not 1 <= len(data) <= 4096 or not 0 <= start <= 0x100000000 - len(data):
            raise ValueError('写入长度须为1～4096字节且地址有效')
        target = self._target()
        if target.get_state().name != 'HALTED':
            raise ValueError('写入RAM前请先暂停CPU')
        if not any(getattr(r, 'is_ram', False) and r.start <= start and start + len(data) <= r.end + 1
                   for r in target.memory_map) and not (self.worker.target_name.startswith('stm32h723') and 0x24000000 <= start < start + len(data) <= 0x24050000):
            raise ValueError('此工具仅写入已知RAM区域，Flash写入请使用flash_firmware')
        target.write_memory_block8(start, data)
        if bytes(target.read_memory_block8(start, len(data))) != data:
            raise RuntimeError('RAM写入读回校验失败')
        return {'address': f'0x{start:08X}', 'bytes_written': len(data), 'verified': True}

    def flash_firmware(self, path='', base_address='0x08000000', full_erase=False):
        if not path and self.worker.project_targets:
            candidates = self.worker.project_targets[self.worker.selected_target].firmware
            path = str(candidates[0]) if candidates else ''
        if not path:
            raise ValueError('请指定固件文件或打开含编译产物的工程')
        self.worker.emit('agent_flash_start')
        try:
            if not self.worker.flash(path, int(base_address, 0), full_erase=full_erase):
                raise RuntimeError(self.worker.last_flash_error or '固件烧录失败')
        except Exception as exc:
            self.worker.emit('flash_error', str(exc))
            raise
        return {'path': str(Path(path).resolve()), 'full_erase': full_erase, 'verified': True,
                'cpu_state': str(self._target().get_state())}
