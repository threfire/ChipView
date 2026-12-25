"""pyOCD后台线程：探针连接、运行控制、批量采样和固件烧录。"""

import io
import ctypes
import logging
import json
import math
from pathlib import Path
import queue
import struct
import sys
import threading
import time
from concurrent.futures import Future

from elftools.elf.constants import SH_FLAGS
from elftools.elf.elffile import ELFFile
from intelhex import IntelHex
from pyocd.core import exceptions as pyocd_errors
from pyocd.core.helpers import ConnectHelper
from pyocd.core.target import Target
from pyocd.flash.file_programmer import FileProgrammer
from pyocd.target.pack.pack_target import PackTargets

from symbols import SymbolTable, plan_reads
from analysis_tools import ThresholdTrigger
from runtime_services import CommandQueue, Recording, ReadCycle, TargetMemory
from debug_tools import execute

LOG = logging.getLogger(__name__)
FLASH_BASE = 0x08000000
CONNECTION_RETRY_DELAY = 0.2
CONNECTION_RETRY_ERRORS = (OSError, pyocd_errors.ProbeError, pyocd_errors.DebugError, pyocd_errors.TimeoutError)
COMMON_TARGETS = ('stm32g484cetx', 'stm32f103c8', 'stm32f103cb', 'stm32f103rc',
                  'stm32f103re', 'stm32f103ze', 'stm32f407ve', 'stm32f407vg',
                  'stm32f407zg', 'stm32f407ig', 'stm32h723xx', 'stm32h743xx',
                  'stm32h750xx', 'stm32h7b0xx')
DEVICE_PACKS = {'stm32g4': 'Keil.STM32G4xx_DFP.2.2.0.pack',
                'stm32f103': 'Keil.STM32F1xx_DFP.2.2.0.pack',
                'stm32f407': 'Keil.STM32F4xx_DFP.2.17.0.pack'}
# 前缀、CPU内核、芯片编号地址、允许编号、容量寄存器、允许容量(KB)。
FLASH_PROFILES = (
    ('stm32g4', 'Cortex-M4', 0xE0042000, (0x469,), 0x1FFF75E0, (128, 256, 512)),
    ('stm32f103', 'Cortex-M3', 0xE0042000, (0x410, 0x412, 0x414, 0x430), 0x1FFFF7E0,
     (16, 32, 64, 128, 256, 384, 512, 768, 1024)),
    ('stm32f407', 'Cortex-M4', 0xE0042000, (0x413,), 0x1FFF7A22, (512, 1024)),
    ('stm32h723', 'Cortex-M7', 0x5C001000, (0x483,), 0x1FF1E880, (512, 1024)),
)


def flash_profile(name):
    return next((profile for profile in FLASH_PROFILES if name.startswith(profile[0])), None)


def device_capacity(target, name):
    """按系列读取芯片标识和容量，F103同时检查页大小对应的容量档位。"""
    profile = flash_profile(name)
    if profile is None:
        raise ValueError('烧录支持STM32G47/G48、F103、F407和H723，请选择对应目标')
    prefix, core, id_address, ids, size_address, sizes = profile
    if target.selected_core.name != core:
        raise ValueError(f'所选目标要求{core}，当前识别为{target.selected_core.name}；请选择板上芯片对应的目标型号')
    if prefix == 'stm32f103':
        ids = {'4': (0x412,), '6': (0x412,), '8': (0x410,), 'b': (0x410,),
               'c': (0x414,), 'd': (0x414,), 'e': (0x414,), 'f': (0x430,), 'g': (0x430,)}.get(name[-1], ids)
    device_id = target.read32(id_address) & 0xFFF
    if device_id not in ids:
        raise ValueError(f'芯片编号0x{device_id:03X}与所选目标{name}不符，请选择完整型号对应的目标')
    capacity = target.read16(size_address)
    if capacity not in sizes:
        raise ValueError(f'设备Flash容量异常：{capacity}KB')
    return capacity


def flash_contains(target, address, size):
    """按目标内存映射检查范围，允许连续跨越两个Flash Bank。"""
    end = address + size
    for region in sorted((r for r in target.memory_map if r.is_flash), key=lambda r: r.start):
        if region.start <= address <= region.end:
            address = min(end, region.end + 1)
            if address == end:
                return True
    return False


def find_pack(target='stm32g484cetx'):
    """优先使用用户配置，其次检查常见Keil安装目录。"""
    filename = next((name for prefix, name in DEVICE_PACKS.items() if target.startswith(prefix)), '')
    if not filename:
        return ''
    bundled = Path(__file__).resolve().parent / 'packs' / filename
    if bundled.is_file():
        return str(bundled)
    family = filename.split('.')[1]
    roots = [Path('D:/Keil5/ARM/PACK/Keil') / family,
             Path('C:/Keil_v5/ARM/PACK/Keil') / family,
             Path.home() / 'AppData/Local/Arm/Packs/Keil' / family]
    for root in roots:
        if root.is_dir():
            versions = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)
            for folder in versions:
                if list(folder.glob('*.pdsc')):
                    return str(folder)
    return ''


def list_probes():
    return [(probe.unique_id, f"{probe.description} · {probe.unique_id}")
            for probe in ConnectHelper.get_all_connected_probes(blocking=False)]


ELF_SUFFIXES = ('.elf', '.axf')


def _elf_segments(elf, *, sections_only=False):
    sections = [section for section in elf.iter_sections()
                if section['sh_flags'] & SH_FLAGS.SHF_ALLOC and section['sh_type'] != 'SHT_NOBITS'
                and section['sh_size']] if sections_only else []
    for segment in elf.iter_segments():
        if segment['p_type'] != 'PT_LOAD' or not segment['p_filesz']:
            continue
        payload = segment.data()
        base = segment['p_paddr']
        ranges = []
        for section in sections:
            offset = section['sh_offset'] - segment['p_offset']
            end = offset + section['sh_size']
            if 0 <= offset < end <= len(payload) and segment.section_in_segment(section):
                # 用装载地址处理 .data。它运行在 RAM，但初值存放在 Flash。
                ranges.append((base + offset, payload[offset:end]))
        yield from ranges or [(base, payload)]


def _image_contains(image, required):
    if not required:
        return False
    for address, data in required:
        offset = 0
        for start, payload in image:
            end = start + len(payload)
            pos = address + offset
            if end <= pos:
                continue
            if start > pos:
                break
            size = min(end - pos, len(data) - offset)
            if payload[pos - start:pos - start + size] != data[offset:offset + size]:
                return False
            offset += size
            if offset == len(data):
                break
        if offset < len(data):
            return False
    return True


def firmware_segments(filename, base_address=FLASH_BASE, *, elf_image=None):
    """先解析固件地址，写入前检查完整范围，支持HEX/BIN/AXF/ELF。"""
    path = Path(filename)
    extension = path.suffix.lower()
    if extension == '.bin':
        data = path.read_bytes()
        segments = [(base_address, data)]
    elif extension == '.hex':
        image = IntelHex(str(path))
        segments = [(start, bytes(image.tobinarray(start=start, end=end - 1))) for start, end in image.segments()]
    elif extension in ELF_SUFFIXES:
        with (path.open('rb') if elf_image is None else io.BytesIO(elf_image)) as stream:
            segments = list(_elf_segments(ELFFile(stream)))
    else:
        raise ValueError('请选择 .hex / .bin / .axf / .elf 固件')
    segments = sorted((address, data) for address, data in segments if data)
    if not segments:
        raise ValueError('固件中没有可烧录的数据')
    if any(a + len(d) > b for (a, d), (b, _) in zip(segments, segments[1:])):
        raise ValueError('固件加载段地址重叠')
    return segments


def validate_firmware(segments, capacity_kb, reserve_parameters=True, ram_ranges=None):
    limit = FLASH_BASE + capacity_kb * 1024 - (4096 if reserve_parameters else 0)
    for address, data in segments:
        if address < FLASH_BASE or address + len(data) > limit:
            raise ValueError(f'固件段0x{address:08X}超出允许Flash范围0x{FLASH_BASE:08X}～0x{limit:08X}')
    first = segments[0][1] if segments else b''
    if len(first) < 8:
        raise ValueError('固件首个Flash段必须包含有效向量表')
    stack, reset = struct.unpack_from('<II', first)
    if ram_ranges is None:
        ram_ranges = [(0x20000000, 0x20020000)]
    if not (any(start + 8 <= stack <= end for start, end in ram_ranges) and stack % 8 == 0 and reset & 1
            and any(a <= (reset & ~1) < a + len(d) for a, d in segments)):
        raise ValueError('固件栈地址或复位入口无效')


class DebugWorker(threading.Thread):
    def __init__(self, events):
        super().__init__(daemon=True)
        self.events = events
        self.commands = CommandQueue()
        self.capture_epoch = object()
        self.request_epoch = None
        self.demo = False
        self.session = None
        self.target_name = ''
        self.variables = []
        self._read_plan = []
        self._plan_target = None
        self.sampling = False
        self.hz = 100.0
        self.next_sample = 0.0
        self.deadline_misses = 0
        self._closing = False
        self.symbol_table = None
        self.symbols_verified = None
        self._zero_read_reported = False
        self.last_flash_error = ''
        self.project_root = None
        self.project_targets = []
        self.selected_target = 0
        self._next_connection_check = 0.0
        self.recorder = None
        self.trigger = None
        self.prbs_stream = None

    def set_project(self, root, targets, index):
        self.project_root, self.project_targets, self.selected_target = root, targets, index

    def call(self, function, *args, timeout=180, **kwargs):
        """Agent请求与界面操作共用同一工作线程。"""
        if not self.is_alive() or self._closing:
            raise RuntimeError('ChipView后台线程已停止，请重新打开软件')
        future = Future()
        self.commands.put(('_call', (future, function, args, kwargs, self.capture_epoch)))
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise TimeoutError('调试请求超时；已开始的操作可能仍在执行，请查询状态后再操作')

    def set_symbols(self, table):
        self.prbs_stream = None
        self.symbol_table = table
        self.symbols_verified = None
        self._zero_read_reported = False

    @property
    def sampling(self):
        return getattr(self, '_sampling', False)

    @sampling.setter
    def sampling(self, enabled):
        # Windows默认计时粒度会限制后台采样；仅连续采样期间请求1ms计时粒度。
        enabled = bool(enabled)
        if sys.platform == 'win32' and enabled != getattr(self, '_sampling', False):
            if enabled:
                ctypes.windll.winmm.timeBeginPeriod(1)
            else:
                ctypes.windll.winmm.timeEndPeriod(1)
        self._sampling = enabled

    def cancel_capture(self):
        # 正在执行和已排队的采集都作废，之后新请求使用新的标识。
        self.capture_epoch = object()

    def submit(self, command, *args):
        if command in ('disconnect', 'close') or (command == 'prbs_command' and args[1] == 'stop'):
            self.cancel_capture()
        self.commands.put((command, args))

    def emit(self, kind, payload=None):
        # 主线程定期消费；样本按批发送，控制消息与采样消息使用独立处理。
        self.events.put((kind, payload))

    def run(self):
        batch = []
        last_publish = time.perf_counter()
        while not self._closing:
            session_before = self.session
            try:
                # 连续采样使用Python高精度sleep，避免Windows队列超时的粗计时粒度。
                fast = self.sampling or (self.prbs_stream and self.prbs_stream.next_read - time.perf_counter() < 0.05)
                name, args = self.commands.get_nowait() if fast else self.commands.get(timeout=0.05)
                if name == '_call':
                    future, function, call_args, call_kwargs, *epoch = args
                    if future.set_running_or_notify_cancel():
                        try:
                            self.request_epoch = epoch[0] if epoch else self.capture_epoch
                            future.set_result(function(*call_args, **call_kwargs))
                        except Exception as exc:
                            future.set_exception(exc)
                        finally:
                            self.request_epoch = None
                elif name == 'close':
                    self._closing = True
                    try:
                        self.stop_recording()
                    finally:
                        self.disconnect()
                else:
                    getattr(self, name)(*args)
            except queue.Empty:
                if fast:
                    deadline = self.next_sample if self.sampling else self.prbs_stream.next_read
                    if self.prbs_stream:
                        deadline = min(deadline, self.prbs_stream.next_read)
                    delay = deadline - time.perf_counter()
                    if delay > 0:
                        time.sleep(min(delay, 0.002))
            except Exception as exc:
                LOG.exception('调试操作失败')
                self.sampling = False
                self.emit('error', str(exc))
                self.emit('sampling', False)
            if self.session is not session_before:
                batch.clear()  # 旧探针会话的样本不能在重连后继续发布。
            cycle = None
            if self.prbs_stream and self.session and time.perf_counter() >= self.prbs_stream.next_read:
                cycle = ReadCycle(self.session.target)
                self.prbs_stream.poll(self, cycle)
            if self.sampling and self.session and time.perf_counter() >= self.next_sample:
                try:
                    begin = time.perf_counter()
                    values, count = self.read_variables(cycle) if cycle else self.read_variables()
                    end = time.perf_counter()
                    batch.append((begin, values, count, end - begin))
                    if values and all(value == 0 for value in values.values()):
                        if not self._zero_read_reported:
                            self._report_zero_read(len(values))
                            self._zero_read_reported = True
                    else:
                        self._zero_read_reported = False
                    period = 1 / self.hz
                    self.next_sample += period
                    if end > self.next_sample:
                        self.deadline_misses += 1
                        self.next_sample = end
                except Exception as exc:
                    self.sampling = False
                    LOG.exception('采样读取失败')
                    self.emit('error', f'采样停止：{exc}')
                    self.emit('sampling', False)
            if batch and (time.perf_counter() - last_publish >= 0.04 or not self.sampling):
                self.emit('samples', batch)
                batch = []
                last_publish = time.perf_counter()
            if self.session and time.perf_counter() >= self._next_connection_check:
                self.check_connection()
        if batch:
            self.emit('samples', batch)

    def open_demo(self, table):
        from demo_device import DemoSession
        if self.session or self.sampling or self.recorder:
            self.emit('demo_failed', '请先断开设备并停止记录')
            return
        self.demo = True
        self.session = DemoSession()
        self.target_name = 'demo'
        self.set_symbols(table)
        self.symbols_verified = True
        self.set_watch([])
        self.emit('demo_ready', table)

    def demo_fault(self, enabled):
        if self.demo:
            self.session.target.fault = enabled

    def request_connect(self, uid, target, frequency, pack):
        if getattr(self.prbs_stream,'busy',False):
            self.emit('connect_failed','请先停止辨识')
            return
        if self.demo:
            self.emit('connect_failed', '请先退出模拟设备')
            return
        """界面只处理本次连接的最终结果，避免第一次尝试覆盖连接状态。"""
        try:
            self.connect(uid, target, frequency, pack)
        except Exception as exc:
            LOG.warning('连接探针失败：%s', exc, exc_info=True)
            self.emit('connect_failed', str(exc))

    def connect(self, uid, target, frequency, pack):
        # 旧目标断电后，关闭旧会话可能失败。一次点击仍应继续建立全新的会话。
        was_sampling = self.sampling
        previous = self._take_session()
        self._release_session(previous)
        if was_sampling:
            self.emit('sampling', False)
        target = target.strip().lower()
        try:
            if pack:
                PackTargets.populate_targets_from_pack(pack)
            for attempt in range(2):
                try:
                    self._connect_once(uid, target, frequency, pack)
                    return
                except Exception as exc:
                    self._release_session(self._take_session())
                    # pyOCD 的 DP 初始化会以通用 Error 包装底层传输异常。
                    retryable = (isinstance(exc, CONNECTION_RETRY_ERRORS)
                                 or isinstance(exc.__cause__, CONNECTION_RETRY_ERRORS))
                    if attempt or not retryable:
                        raise
                    LOG.info('首次连接失败，释放探针后重试：%s', exc)
                    time.sleep(CONNECTION_RETRY_DELAY)
        except Exception:
            self.emit('disconnected')
            raise

    def _connect_once(self, uid, target, frequency, pack):
        self.session = ConnectHelper.session_with_chosen_probe(
            unique_id=uid, target_override=target, frequency=frequency,
            blocking=False,
            connect_mode='attach', auto_unlock=False, resume_on_disconnect=False,
            vector_catch='none', pack=[pack] if pack else None)
        if self.session is None:
            raise pyocd_errors.ProbeError('找不到所选探针')
        # Horco探针的大块传输采用单请求，避免USB批量请求管道中断。
        if 'horco' in str(self.session.probe.description).lower():
            self.session.options['cmsis_dap.limit_packets'] = True
        self.session.open()
        device = self.session.target
        device.set_vector_catch(0)
        if flash_profile(target):
            capacity = device_capacity(device, target)
            flash_label = f'Flash {capacity}KB'
        else:
            capacity = sum(r.length for r in device.memory_map if r.is_flash) // 1024
            flash_label = f'Flash映射 {capacity}KB'
        state = str(device.get_state())
        self.target_name = target
        self._build_read_plan()
        self._next_connection_check = time.perf_counter() + 1
        self.emit('connected', {'uid': uid, 'target': target, 'frequency': frequency,
                                'pack': pack, 'capacity': capacity, 'flash_label': flash_label,
                                'state': state})

    def _take_session(self):
        self.demo = False
        self.prbs_stream = None
        session, self.session = self.session, None
        self.sampling = False
        self.target_name = ''
        self.symbols_verified = None
        self._plan_target = None
        self._read_plan = []
        self._rtos_key = None
        self._rtos_provider = None
        return session

    @staticmethod
    def _release_session(session, *, link_lost=False):
        if session is None:
            return
        probe = getattr(session, 'probe', None)
        # 链路已失效时跳过目标级清理，避免再次访问断电的内核。
        if not link_lost or getattr(probe, 'is_open', False) is not True:
            try:
                session.close()
            except Exception:
                LOG.exception('关闭调试会话失败')
        # pyOCD 某些关闭错误只记录日志。若会话关闭不完整或打开失败，仍尝试释放探针。
        if getattr(probe, 'is_open', False) is True:
            try:
                probe.close()
            except Exception:
                LOG.exception('释放探针失败')

    def disconnect(self):
        self._release_session(self._take_session())
        self.emit('disconnected')
        self.emit('sampling', False)

    def check_connection(self):
        """每秒只读检查CPU标识，检测探针拔出及SWD目标断开。"""
        self._next_connection_check = time.perf_counter() + 1
        if self.session is None:
            return False
        try:
            cpuid = self.session.target.read32(0xE000ED00)
            if cpuid >> 24 != 0x41:
                raise RuntimeError('无法读取有效的CPU标识')
        except Exception as exc:
            self._release_session(self._take_session(), link_lost=True)
            self.emit('disconnected')
            self.emit('sampling', False)
            self.emit('error', f'连接已断开：{exc}')
            return False
        return True

    def set_watch(self, variables):
        self.variables = list(variables)
        self._build_read_plan()
        if self.recorder:
            self._record_metadata()

    def _record_metadata(self):
        from dataclasses import asdict
        self.recorder.submit((None, {node.expression: {
            'address': node.address, 'type': asdict(node.type),
            'bit_size': node.bit_size, 'bit_shift': node.bit_shift} for node in self.variables}))

    def start_recording(self, path):
        if self.recorder: raise ValueError('当前正在记录，请先停止记录')
        self.recorder = Recording(path, {'target': self.target_name, 'symbols': self.symbol_table.path if self.symbol_table else ''})
        self._record_metadata()
        self.emit('recording', path)

    def stop_recording(self):
        if self.recorder:
            recorder, self.recorder = self.recorder, None
            recorder.close()
        self.emit('recording', '')

    def arm_trigger(self, expression, level, edge, post_seconds):
        if expression not in {node.expression for node in self.variables}:
            raise ValueError('触发变量须在观测表中')
        self.trigger = ThresholdTrigger(expression, level, edge, post_seconds)
        self.emit('status', f'等待阈值触发：{expression}')

    def cancel_trigger(self):
        self.trigger = None
        self.emit('status', '触发已取消')

    def prbs_command(self, stream, action, values=None):
        if action == 'detach':
            if self.prbs_stream is stream:
                self.prbs_stream = None
            return
        try:
            if action == 'attach':
                stream.check(self)
                self.prbs_stream = stream
            elif self.prbs_stream is stream:
                stream.command(self, action, values)
            else:
                raise ValueError('辨识会话已失效，请重新打开辨识页')
        except Exception as exc:
            self.emit('prbs', (stream, [], str(exc)))

    def debug_action(self, action, *args):
        if getattr(self.prbs_stream,'busy',False) and action in ('snapshot','write','write_live','write_ui','memory_write','set_breakpoint','remove_breakpoint','step'):
            raise ValueError('请先停止辨识再执行此操作')
        try:
            execute(self, action, *args)
        except Exception as exc:
            if not action.startswith('memory_'):
                raise
            # 内存页独立完成请求，输入、权限或传输错误只暂停本页自动刷新。
            self.emit('debug_result', (action, {'error': str(exc)}))

    def _build_read_plan(self):
        """仅在变量或连接变化时规划读取块及每个变量的解码偏移。"""
        target = self.session.target if self.session else None
        ram_ranges = [(r.start, r.end + 1) for r in target.memory_map if getattr(r, 'is_ram', False)] if target else []
        if self.target_name.startswith('stm32h723'):
            ram_ranges.append((0x24000000, 0x24050000))
        plan = []
        ram_only = all(any(low <= node.address and node.address + node.type.size <= high
                           for low, high in ram_ranges) for node in self.variables)
        for address, length in plan_reads(self.variables, max_block=1024 if ram_only else 256,
                                          ram_ranges=ram_ranges):
            members = [(node, node.address - address) for node in self.variables
                       if address <= node.address and node.address + node.type.size <= address + length]
            plan.append((address, length, members))
        self._read_plan = plan
        self._plan_target = target

    def start_sampling(self, hz):
        if self.session is None:
            raise RuntimeError('请先连接探针')
        if not self.variables:
            raise RuntimeError('请先添加变量或结构体成员')
        if not math.isfinite(hz) or not 1 <= hz <= 2000:
            raise ValueError('采样频率范围为1～2000Hz')
        self._verify_watch_symbols()
        self.hz = hz
        self.next_sample = time.perf_counter()
        self.deadline_misses = 0
        self.sampling = True
        self.emit('sampling', True)

    def stop_sampling(self):
        self.sampling = False
        self.emit('sampling', False)

    def read_variables(self, cycle=None):
        timestamp = time.perf_counter()
        if self.session is None:
            raise RuntimeError('请先连接探针')
        if self._plan_target is not self.session.target:
            self._build_read_plan()
        values = {}
        total = 0
        for address, length, members in self._read_plan:
            data = (cycle or TargetMemory(self.session.target)).read(address, length)
            total += length
            for variable, offset in members:
                values[variable.expression] = variable.decode(data[offset:offset + variable.type.size])
        if self.recorder:
            try:
                self.recorder.append(timestamp, values)
            except Exception:
                self.stop_recording()
                raise
        if self.trigger and self.trigger.update(timestamp, values):
            fired = self.trigger.fired_at
            self.trigger = None
            self.stop_sampling()
            self.emit('triggered', fired)
        return values, total

    def _verify_watch_symbols(self):
        if not any(not node.expression.startswith('0x') for node in self.variables):
            return
        table = self.symbol_table
        if table is None:
            raise ValueError('请先加载与芯片当前固件对应的 AXF 或 ELF')
        if self.symbols_verified is None:
            self.emit('status', f'正在核对 {table.path} 与芯片固件…')
            self.check_symbols(table.path, report_details=True)
        if self.symbols_verified is not True:
            raise ValueError(f'已停止读取：{table.path} 与芯片固件不一致，请加载同次编译的符号文件')

    def read_once(self, diagnose_zero=False):
        if self.session is None:
            raise RuntimeError('请先连接探针')
        self._verify_watch_symbols()
        begin = time.perf_counter()
        values, total = self.read_variables()
        self.emit('samples', [(begin, values, total, time.perf_counter() - begin)])
        if diagnose_zero and values and all(value == 0 for value in values.values()):
            self._report_zero_read(len(values))
        return values

    def _report_zero_read(self, count):
        target = self.session.target
        hints = [f'本次 SWD 读取的 {count} 项均为 0']
        try:
            state = target.get_state()
            if getattr(state, 'name', '') == 'HALTED':
                hints.append('CPU 当前已暂停')
            if self.target_name.startswith('stm32h7') and any(0x24000000 <= node.address < 0x24100000
                                                            for node in self.variables):
                if target.read32(0xE000ED14) & (1 << 16):  # Cortex-M7 SCB->CCR.DC
                    hints.append('D-Cache 已启用，SWD 看到的 AXI SRAM 可能滞后于 CPU')
        except (pyocd_errors.Error, OSError):
            LOG.debug('无法读取全零诊断所需的 CPU 状态', exc_info=True)
        self.emit('status', ' · '.join(hints))

    def check_symbols(self, filename, report_details=False):
        if self.demo:
            raise ValueError('模拟设备不包含 Flash')
        if self.session is None:
            raise RuntimeError('请先连接探针')
        target = self.session.target
        path = Path(filename).resolve()
        active = self.symbol_table
        loaded = active is not None and path == Path(active.path)
        if loaded:
            # 核对变量地址所属的文件快照。重新编译可能已覆盖同一路径。
            segments = _elf_segments(active.elf, sections_only=path.suffix.lower() == '.elf')
        else:
            segments = firmware_segments(filename)
        matched = False
        detail = '没有可核对的 Flash 数据'
        for address, data in segments:
            if not any(r.is_flash and r.start <= address <= r.end for r in target.memory_map):
                continue
            if not flash_contains(target, address, len(data)):
                matched, detail = False, f'0x{address:08X} 起的文件加载范围超出 Flash 映射'
                break
            matched, detail = True, ''
            for offset in range(0, len(data), 1024):
                block = data[offset:offset + 1024]
                actual = bytes(target.read_memory_block8(address + offset, len(block)))
                if len(actual) != len(block):
                    raise RuntimeError(f'未能完整读取 Flash 地址 0x{address + offset:08X}')
                if actual != block:
                    index = next(i for i, (a, b) in enumerate(zip(actual, block)) if a != b)
                    matched, detail = False, f'首个不一致地址 0x{address + offset + index:08X}'
                    break
            if not matched:
                break
        if loaded:
            self.symbols_verified = matched
        if report_details:
            self.emit('firmware_check_result', (active if loaded else None, path, matched, detail))
        else:
            self.emit('symbols_match', matched)
        return matched

    def _matching_flash_symbols(self, path, elf_image, segments, target):
        # ELF/AXF 直接共享写入时的字节。HEX/BIN 只选用同目录、同名且内容吻合的符号文件。
        for candidate in ((path,) if elf_image is not None else (path.with_suffix(suffix) for suffix in ELF_SUFFIXES)):
            try:
                image = elf_image if elf_image is not None else candidate.read_bytes()
                if elf_image is None:
                    elf = ELFFile(io.BytesIO(image))
                    required = [(address, data) for address, data in
                                _elf_segments(elf, sections_only=candidate.suffix.lower() == '.elf')
                                if flash_contains(target, address, len(data))]
                    if not _image_contains(segments, required):
                        continue
                if self.symbol_table is not None and self.symbol_table.matches_image(candidate, image):
                    return self.symbol_table, ''
                return SymbolTable(candidate, image=image), ''
            except FileNotFoundError:
                continue
            except Exception as exc:
                if elf_image is not None:
                    LOG.warning('固件已校验，但无法载入符号 %s: %s', candidate, exc)
                    return None, str(exc)
                LOG.debug('无法使用配套符号 %s: %s', candidate, exc)
        return None, ''

    def _sync_flashed_symbols(self, path, elf_image, segments, target):
        table, issue = self._matching_flash_symbols(path, elf_image, segments, target)
        if table is not None or elf_image is not None:
            if table is not self.symbol_table:
                self.set_symbols(table)
                self.set_watch([])
            self.symbols_verified = True if table is not None else None
        self.emit('flash_symbols', (path, table, issue, elf_image is not None))

    def control(self, action):
        if getattr(self.prbs_stream,'busy',False):
            raise ValueError('请先停止辨识再控制 CPU')
        if self.demo:
            raise ValueError('模拟设备不支持 CPU 控制')
        if self.session is None:
            raise RuntimeError('请先连接探针')
        target = self.session.target
        self.stop_sampling()
        if action == 'halt':
            target.halt()
        elif action == 'resume':
            target.resume()
        elif action == 'reset':
            target.set_vector_catch(0)
            target.reset(Target.ResetType.SYSRESETREQ)
            target.resume()
        else:
            raise ValueError('未知运行控制')
        state = str(target.get_state())
        self.emit('cpu_state',state)
        self.emit('status', f'CPU状态：{state}')

    def flash(self, filename, base, preserve=None, full_erase=False):
        if self.demo or getattr(self.prbs_stream, 'busy', False):
            raise RuntimeError('请先退出模拟设备或停止辨识')
        self.prbs_stream = None
        self.last_flash_error = ''
        self.symbols_verified = None
        if self.session is None:
            raise RuntimeError('请先连接探针')
        if flash_profile(self.target_name) is None:
            raise ValueError('烧录支持STM32G47/G48、F103、F407和H723，请选择对应目标')
        is_g4 = self.target_name.startswith('stm32g4')
        if preserve is None:
            preserve = is_g4 and not full_erase
        if preserve and (full_erase or not is_g4):
            raise ValueError('参数区保留用于G4的按扇区烧录，请检查擦除选项')
        if not any(region.is_flash and region.flash is not None for region in self.session.target.memory_map):
            raise RuntimeError('当前目标缺少Flash算法，请选择对应型号并载入设备包')
        self.stop_sampling()
        target = self.session.target
        path = Path(filename).resolve()
        elf_image = path.read_bytes() if path.suffix.lower() in ELF_SUFFIXES else None
        segments = (firmware_segments(filename, base, elf_image=elf_image) if elf_image is not None
                    else firmware_segments(filename, base))
        capacity = device_capacity(target, self.target_name)
        ram_ranges = [(r.start, r.end + 1) for r in target.memory_map if getattr(r, 'is_ram', False)]
        if self.target_name.startswith('stm32f103'):
            # F103内置RC目标按64KB RAM建模，实际256KB Flash型号的RAM为48KB。
            ram_kb = {16: 6, 32: 10, 64: 20, 128: 20, 256: 48, 384: 64,
                      512: 64, 768: 96, 1024: 96}[capacity]
            ram_ranges = [(0x20000000, 0x20000000 + ram_kb * 1024)]
        # pyOCD 0.46内置H723映射缺少AXI SRAM，补入该系列的320KB区域。
        if self.target_name.startswith('stm32h723'):
            ram_ranges.append((0x24000000, 0x24050000))
        validate_firmware(segments, capacity, preserve, ram_ranges)
        if any(not flash_contains(target, address, len(data)) for address, data in segments):
            raise ValueError('固件超出所选目标的Flash映射，请检查目标完整型号')
        if is_g4 and target.read32(0x40022020) & (1 << 20):
            raise ValueError('当前启用Bank交换，请恢复标准Flash映射后烧录')
        if full_erase and any(r.flash is None or not r.flash.is_erase_all_supported for r in target.memory_map
                              if r.is_flash and FLASH_BASE <= r.start < FLASH_BASE + capacity * 1024):
            raise ValueError('当前目标的Flash算法未提供整片擦除，请使用按扇区烧录')
        try:
            # attach连接保留了应用中断状态；擦除向量表前先复位暂停并屏蔽中断。
            self.emit('flash_progress', (0, '复位并准备烧录'))
            target.reset_and_halt(Target.ResetType.SYSRESETREQ)
            target.write_core_register('primask', 1)
            programmer = FileProgrammer(self.session, chip_erase='chip' if full_erase else 'sector',
                                       smart_flash=not full_erase,
                                       trust_crc=False, keep_unwritten=not full_erase,
                                       progress=lambda p: self.emit('flash_progress', (p * 80, '擦写固件')))
            for address, data in segments:
                programmer.add_file(io.BytesIO(data), file_format='bin', base_address=address)
            programmer.commit()
            done = 0
            total = sum(len(data) for _, data in segments)
            for address, data in segments:
                for offset in range(0, len(data), 1024):
                    block = data[offset:offset + 1024]
                    if bytes(target.read_memory_block8(address + offset, len(block))) != block:
                        raise RuntimeError(f'烧录读回校验失败：0x{address + offset:08X}')
                    done += len(block)
                    self.emit('flash_progress', (80 + done * 20 / total, '读回校验'))
            target.set_vector_catch(0)
            target.reset(Target.ResetType.SYSRESETREQ)
            target.resume()
        except Exception as exc:
            self.last_flash_error = str(exc)
            LOG.exception('固件烧录失败')
            self.emit('flash_error', str(exc))
            return False
        try:
            self._sync_flashed_symbols(path, elf_image, segments, target)
        except Exception as exc:
            LOG.exception('固件已校验，更新符号失败')
            self.emit('flash_symbols', (path, self.symbol_table if self.symbols_verified else None,
                                        str(exc), elf_image is not None))
        self.emit('flash_done', '固件烧录、读回校验完成，设备已复位运行')
        return True
