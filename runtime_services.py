"""调试线程、显示队列和记录线程之间的边界。"""
from collections import deque
from dataclasses import dataclass
import queue
import threading
import time

from analysis_tools import SessionWriter


@dataclass(frozen=True)
class DeviceState:
    connected: bool
    flashing: bool
    sampling: bool
    verified: bool | None
    replay: bool
    demo: bool

    @classmethod
    def current(cls, app):
        return cls(app.connected, app.flashing, app.sampling, app.symbols_match,
                   bool(app.replay_reader), getattr(app, 'demo', False))

    @property
    def label(self):
        if self.replay:
            return '历史回放'
        if self.demo:
            return '模拟设备'
        if self.flashing:
            return '烧录中'
        if not self.connected:
            return '未连接'
        return {True: '符号匹配', False: '符号不符', None: '待核验'}[self.verified]


class CommandQueue(queue.Queue):
    """只提升停止请求。取消尚未开始的同一轮启动，防止停止后又启动。"""
    def _put(self, item):
        name, args = item
        if name == 'prbs_command' and args[1] == 'stop':
            for pending in list(self.queue):
                cmd, data = pending
                if cmd == name and data[0] is args[0] and data[1] in ('start', 'stop'):
                    self.queue.remove(pending)
                    self.unfinished_tasks -= 1
            self.queue.appendleft(item)
        else:
            self.queue.append(item)


class DisplayQueue(queue.Queue):
    """限制未绘制的采样批次，保留控制消息顺序，磁盘记录不经过这里。"""
    def _init(self, maxsize):
        self.queue = deque()
        self.dropped = 0
        self.batches = 0

    def _put(self, item):
        if item[0] == 'samples':
            if self.batches >= 12:
                for i, (name, frames) in enumerate(self.queue):
                    if name == 'samples':
                        del self.queue[i]
                        self.dropped += len(frames)
                        self.unfinished_tasks -= 1
                        self.batches -= 1
                        break
            self.batches += 1
        self.queue.append(item)

    def _get(self):
        item = self.queue.popleft()
        if item[0] == 'samples':
            self.batches -= 1
        return item


class Recording:
    """SQLite 连接归写线程所有。拥塞时报告并结束记录，不静默漏帧。"""
    def __init__(self, path, metadata):
        self.path = path
        self.metadata = metadata
        self.jobs = queue.Queue(8192)
        self.ready = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.run, name='ChipView-Recorder', daemon=True)
        self.thread.start()
        self.ready.wait()
        self.check()

    def check(self):
        if self.error:
            raise RuntimeError(f'记录失败：{self.error}') from self.error

    def submit(self, item):
        self.check()
        try:
            self.jobs.put_nowait(item)
        except queue.Full:
            raise RuntimeError('磁盘记录队列已满，已停止记录，请检查磁盘速度')

    def append(self, timestamp, values):
        self.submit((timestamp, values))

    def run(self):
        import json
        writer = None
        try:
            writer = SessionWriter(self.path, self.metadata)
            self.ready.set()
            variables = {}
            while True:
                job = self.jobs.get()
                if job is None:
                    break
                timestamp, data = job
                if timestamp is None:
                    variables.update(data)
                    writer.db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                                      ('variables', json.dumps(variables)))
                else:
                    writer.append(timestamp, data)
        except Exception as exc:
            self.error = exc
        finally:
            self.ready.set()
            if writer:
                try:
                    writer.close()
                except Exception as exc:
                    self.error = exc

    def close(self):
        while self.thread.is_alive():
            try:
                self.jobs.put(None, timeout=.1)
                break
            except queue.Full:
                continue
        self.thread.join()
        self.check()


class TargetMemory:
    """真实探针和模拟设备共用的字节访问接口。写入授权由调用工具核验。"""
    def __init__(self, target):
        self.target = target

    def read(self, address, size):
        from debug_tools import read_block
        return read_block(self.target, address, size)

    def write(self, address, data):
        self.target.write_memory_block8(address, data)


class ReadCycle(TargetMemory):
    """同一轮调度内共享只读块。写操作、后续轮次与即时读取均不缓存。"""
    def __init__(self, target):
        super().__init__(target)
        self.blocks = []

    def read(self, address, size):
        for start, data in self.blocks:
            offset = address - start
            if 0 <= offset and offset + size <= len(data):
                return data[offset:offset+size]
        data = super().read(address, size)
        self.blocks.append((address, data))
        return data

    def write(self, address, data):
        self.blocks.clear()
        super().write(address, data)
