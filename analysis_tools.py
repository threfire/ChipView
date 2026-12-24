"""波形分析与磁盘会话；不依赖界面及调试探针。"""
import bisect
import cmath
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time

MAX_WATCH = 1024
FFT_MAX = 16384


def envelope(points, start, end, pixels):
    """按屏幕像素保留首尾及极值，避免窄脉冲在缩绘时消失。"""
    buckets = {}
    span = max(end - start, 1e-12)
    for timestamp, value in points:
        if not math.isfinite(value) or not start <= timestamp <= end:
            continue
        index = min(pixels - 1, max(0, int((timestamp - start) / span * pixels)))
        bucket = buckets.get(index)
        point = (timestamp, value)
        if bucket is None:
            buckets[index] = [point, point, point, point]
        else:
            bucket[1] = point
            if value < bucket[2][1]: bucket[2] = point
            if value > bucket[3][1]: bucket[3] = point
    return [point for bucket in buckets.values() for point in sorted(set(bucket))]


def spectrum(points, fft_size=None):
    points = [(t, v) for t, v in points if math.isfinite(t) and math.isfinite(v)]
    if len(points) < 16:
        raise ValueError('频谱分析至少需要16个有效样本')
    times = [p[0] for p in points]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError('时间戳须严格递增')
    if fft_size is not None:
        if not 16 <= fft_size <= FFT_MAX or fft_size & (fft_size - 1):
            raise ValueError('FFT 点数须为 16 到 16384 之间的 2 次幂')
        if len(points) < fft_size:
            raise ValueError(f'需要 {fft_size} 个有效样本，当前有 {len(points)} 个。可增大时间窗或改用自动点数。')
    count = fft_size if fft_size is not None else min(FFT_MAX, 1 << (len(points).bit_length() - 1))
    # 选择最近的完整变换窗口，保持原始时间密度，避免为凑点数降低采样率。
    points = points[-count:]
    times = [p[0] for p in points]
    begin, end = times[0], times[-1]
    step = (end - begin) / (count - 1)
    intervals = [b - a for a, b in zip(times, times[1:])]
    ordered = sorted(intervals)
    median = ordered[len(ordered) // 2]
    if max(intervals) > median * 5:
        raise ValueError('数据存在超过5倍中位采样间隔的缺口，请缩小时间窗')
    # 使用实际时间戳线性重采样；窗函数抑制截断泄漏。
    values = []
    for i in range(count):
        t = begin + step * i
        index = max(0, min(len(points) - 2, bisect.bisect_right(times, t) - 1))
        a, b = points[index:index + 2]
        values.append(a[1] + (b[1] - a[1]) * (t - a[0]) / (b[0] - a[0]))
    average = values[0] if min(values) == max(values) else math.fsum(values) / count
    window = [.5 - .5 * math.cos(2 * math.pi * i / (count - 1)) for i in range(count)]
    data = [complex((v - average) * w) for v, w in zip(values, window)]
    j = 0
    for i in range(1, count):
        bit = count >> 1
        while j & bit:
            j ^= bit; bit >>= 1
        j ^= bit
        if i < j: data[i], data[j] = data[j], data[i]
    size = 2
    while size <= count:
        factor = cmath.exp(-2j * math.pi / size)
        for base in range(0, count, size):
            w = 1
            for offset in range(size // 2):
                even, odd = data[base + offset], w * data[base + offset + size // 2]
                data[base + offset], data[base + offset + size // 2] = even + odd, even - odd
                w *= factor
        size *= 2
    scale = sum(window)
    result = [(i / (count * step), abs(data[i]) * (1 if i in (0, count // 2) else 2) / scale)
              for i in range(count // 2 + 1)]
    peak = max(result[1:], key=lambda item: item[1])
    return {'points': result, 'peak_hz': peak[0], 'peak_amplitude': peak[1], 'sample_hz': 1 / step,
            'count': count, 'begin': begin, 'end': end, 'max_interval_s': max(intervals), 'resampled': True}


def session_spectrum_points(path, start, end, name, limit):
    """按时间索引取回放区间末尾的原始帧，供频谱线程读取。"""
    with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute('SELECT time,data FROM samples WHERE time>=? AND time<=? '
                          'ORDER BY time DESC,id DESC LIMIT ?', (start, end, limit)).fetchall()
    newest = ({key: value for key, value in json.loads(rows[0][1]).items() if value is not None}
              if rows else {})
    points = [(t, v) for t, row in reversed(rows) if (v := json.loads(row).get(name)) is not None]
    return points, newest


class SessionWriter:
    def __init__(self, path, metadata=None):
        self.path = str(Path(path).resolve())
        if Path(self.path).exists():
            raise ValueError('记录文件已存在，请选择新的文件名')
        self.db = sqlite3.connect(self.path)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT)')
        self.db.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY, time REAL NOT NULL, data TEXT NOT NULL)')
        self.db.execute('CREATE INDEX sample_time ON samples(time)')
        for key, value in (metadata or {}).items():
            self.db.execute('INSERT INTO metadata VALUES (?,?)', (key, json.dumps(value, ensure_ascii=False)))
        self.db.commit()
        self.origin = None
        self.count = 0
        self.last_commit = time.monotonic()

    def append(self, timestamp, values):
        if self.origin is None: self.origin = timestamp
        clean = {name: value if math.isfinite(value) else None for name, value in values.items()}
        self.db.execute('INSERT INTO samples(time,data) VALUES (?,?)',
                        (timestamp - self.origin, json.dumps(clean, ensure_ascii=False, allow_nan=False)))
        self.count += 1
        if self.count % 256 == 0 or time.monotonic() - self.last_commit >= 1:
            self.db.commit()
            self.last_commit = time.monotonic()

    def close(self):
        self.db.commit()
        self.db.close()


class SessionReader:
    def __init__(self, path):
        self.path = str(Path(path).resolve())
        self.db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
        try:
            self.metadata = {key: json.loads(value) for key, value in self.db.execute('SELECT key,value FROM metadata')}
            self.count, self.begin, self.end = self.db.execute('SELECT COUNT(*),MIN(time),MAX(time) FROM samples').fetchone()
            if not self.count: raise ValueError('会话没有样本')
            self.begin, self.end = float(self.begin), float(self.end)
        except Exception:
            self.db.close()
            raise

    def window(self, start, end):
        for timestamp, data in self.db.execute('SELECT time,data FROM samples WHERE time>=? AND time<=? ORDER BY time,id', (start, end)):
            yield timestamp, {key: math.nan if value is None else value for key, value in json.loads(data).items()}

    def close(self): self.db.close()


class ThresholdTrigger:
    def __init__(self, expression, level, edge='rising', post_seconds=1):
        if not math.isfinite(level) or not math.isfinite(post_seconds) or post_seconds < 0:
            raise ValueError('触发阈值和后置时长须有效')
        if edge not in ('rising', 'falling'): raise ValueError('触发方向须为rising或falling')
        self.expression, self.level, self.edge, self.post_seconds = expression, level, edge, post_seconds
        self.previous = None
        self.fired_at = None

    def update(self, timestamp, values):
        value = values.get(self.expression, math.nan)
        if math.isfinite(value):
            if self.fired_at is None and self.previous is not None:
                crossed = (self.previous < self.level <= value if self.edge == 'rising' else self.previous > self.level >= value)
                if crossed: self.fired_at = timestamp
            self.previous = value
        return self.fired_at is not None and timestamp >= self.fired_at + self.post_seconds
