"""仅在内存运行的模拟设备，使用同一套读取计划和 PRBS 界面。"""
import math
import struct
import time
from types import SimpleNamespace
from symbols import SymbolTable, Variable, TypeInfo, Member

BASE = 0x20000000


def demo_symbols():
    from wheel_prbs_window import FIELDS
    table = SymbolTable.__new__(SymbolTable)
    table.path = '模拟设备'
    root = TypeInfo('wheel_prbs_id_state_t', 48, 'struct')
    offsets = (0, 1, 2, 3, 4, 6, 8, 10, 12, 16, 20, 24, 28, 30, 32, 34, 36, 38, 40, 44)
    for name, offset, fmt in zip(FIELDS, offsets, 'BBBBBhhHHIIIhhhhhhff', strict=True):
        size = struct.calcsize('<'+fmt)
        signed = fmt == 'h'
        kind = 'float' if fmt == 'f' else 'int'
        label = 'float' if kind == 'float' else ('int' if signed else 'uint') + str(size*8)
        root.members.append(Member(name, offset, TypeInfo(label, size, kind, signed)))
    table.variables = {'wheel_prbs_id': Variable('wheel_prbs_id', BASE, root)}
    for i, name in enumerate(('目标转速', '实际转速', '方波', '位置误差')):
        table.variables[name] = Variable(name, BASE+48+i*4, TypeInfo('float', 4, 'float'))
    return table


class DemoTarget:
    memory_map = [SimpleNamespace(is_ram=True, is_flash=False, start=BASE, end=BASE+4095,
                                 name='模拟 RAM', length=4096)]

    def __init__(self):
        self.origin = time.perf_counter()
        self.ram = bytearray(4096)
        self.ram[0] = 1
        struct.pack_into('<hhHH2xI', self.ram, 6, 800, 1200, 40, 500, 15000)
        self.fault = False
        self.started = None
        self.angle = self.speed = self.last = 0

    def get_state(self):
        return SimpleNamespace(name='RUNNING')

    def read32(self, address):
        if address == 0xE000ED00:
            return 0x410FC270
        return int.from_bytes(self.read_memory_block8(address, 4), 'little')

    def _tick(self):
        now = time.perf_counter() - self.origin
        dt = max(0, now-self.last)
        self.last = now
        m = self.ram
        signal = 300 * math.sin(now*4)
        response = 276 * math.sin(now*4-.4) + 9 * math.sin(now*30)
        struct.pack_into('<4f', m, 48, signal, response, 180 if int(now*2)%2 else -180, signal-response)
        if m[2]:
            m[1:3] = b'\0\0'
            m[4], self.started = 3, None
        elif m[1]:
            m[1] = 0
            if self.started is None:
                self.started, m[4] = now, 1
                self.params = struct.unpack_from('<hhHH2xI', m, 6)
                self.wheel = m[3]
                self.angle = self.speed = 0
                a, cap, period, ramp, duration = self.params
                if not (0 < a <= cap <= 16384 and period >= 2 and duration > ramp*2 and self.wheel in (0,1)):
                    self.started, m[4] = None, 5
        cmd = 0
        if self.started is not None:
            a, cap, period, ramp, duration = self.params
            ms = min(duration, int((now-self.started)*1000))
            sign = 1 if (((ms//period + 1) * 2654435761) >> 27) & 1 else -1
            struct.pack_into('<IIh', m, 20, ms, ms, sign)
            if self.fault or ms >= duration:
                m[4], self.started = (4 if self.fault else 2), None
            else:
                cmd = int(sign*a*min(1, ms/max(1,ramp), (duration-ms)/max(1,ramp)))
        self.speed += (cmd*.28-self.speed)*(1-math.exp(-dt*18))
        self.angle += self.speed*dt*math.pi/30
        struct.pack_into('<5h2f', m, 30, cmd, 0, 0, 0, 0, 0., 0.)
        side = getattr(self, 'wheel', 0)
        struct.pack_into('<h', m, 32+side*2, int(cmd*.95))
        struct.pack_into('<h', m, 36+side*2, int(self.speed))
        struct.pack_into('<f', m, 40+side*4, self.angle)

    def read_memory_block8(self, address, length):
        if not BASE <= address <= address+length <= BASE+4096:
            raise ValueError('超出模拟 RAM')
        self._tick()
        return bytes(self.ram[address-BASE:address-BASE+length])

    def write_memory_block8(self, address, data):
        if not BASE <= address <= address+len(data) <= BASE+4096:
            raise ValueError('超出模拟 RAM')
        self.ram[address-BASE:address-BASE+len(data)] = data
        self._tick()


class DemoSession:
    def __init__(self):
        self.target = DemoTarget()

    def close(self):
        pass
