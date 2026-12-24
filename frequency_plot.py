"""监视页的单通道频谱及频点读数。"""

import bisect
import math

from advanced_plot import MONO, RIGHT_GUTTER, UI, _blend, _channel_color, _hex, _ticks
from analysis_tools import envelope


def _axis_ticks(limit, count):
    if not 1e-300 <= limit <= 1e300:
        return [limit * (i / 4) for i in range(5)]
    return _ticks(0, limit, count)


def draw(app, canvas, name, result, note=''):
    """绘制频谱，不改变当前时域窗口和采样状态。"""
    canvas.delete('all')
    canvas._plot_geometry = None
    canvas._plot_timeline = None
    canvas._spectrum_geometry = None
    canvas._spectrum_result = result
    canvas._spectrum_bin = None
    colors = app.palette
    canvas.configure(background=colors['panel'], cursor='')
    width, height = canvas.winfo_width(), canvas.winfo_height()
    if width < 180 or height < 140:
        return

    left, top, right, bottom = 72, 57, width - RIGHT_GUTTER, height - 43
    light = app.theme_var.get() == '浅色'
    background = '#ffffff' if light else '#17191c'
    trace = _channel_color(app, name) if name in app.wave_colors else colors['accent']
    peak_color = '#9d4e00' if light else '#ffc37d'
    canvas._spectrum_color = trace
    canvas._spectrum_background = background

    canvas.create_text(12, 16, text='频谱', anchor='w', fill=colors['text'], font=UI)
    if name:
        limit = max(8, (width - 71) // 8)
        shown_name = name if len(name) <= limit else '…' + name[-limit + 1:]
        canvas.create_oval(50, 12, 58, 20, fill=trace, outline='')
        canvas.create_text(65, 16, text=shown_name, anchor='w', fill=trace, font=MONO)
    canvas.create_line(0, 45, width, 45, fill=colors['border'])
    canvas.create_rectangle(left, top, right, bottom, fill=background, outline=colors['border'],
                            tags='spectrum_axis')
    canvas.create_text(left - 8, top - 5, text='幅值', fill=colors['muted'], font=UI, anchor='se',
                       tags='spectrum_axis')
    canvas.create_text(right, height - 8, text='频率 / Hz', fill=colors['muted'], font=UI, anchor='se',
                       tags='spectrum_axis')

    points = result['points'] if result else ()
    if not points:
        _note(canvas, colors, left, top, right, bottom,
              note or '选择一个观测变量并采集数据后可查看频谱')
        return
    max_hz = points[-1][0]
    amplitude = max((value for _, value in points if math.isfinite(value)), default=0.)
    max_amplitude = amplitude * 1.08 or 1.
    if not math.isfinite(max_amplitude):
        max_amplitude = amplitude
    if not math.isfinite(max_hz) or max_hz <= 0 or any(not math.isfinite(value) for _, value in points):
        _note(canvas, colors, left, top, right, bottom, '频谱数据超出可绘制范围')
        return
    canvas._spectrum_geometry = (left, top, right, bottom, max_hz, max_amplitude)

    for tick in _axis_ticks(max_hz, (right - left) / 84):
        px = left + tick / max_hz * (right - left)
        if tick:
            canvas.create_line(px, top, px, bottom, fill=colors['border'], tags='spectrum_axis')
        label = f'{tick:.6g}'
        label_x = min(right - len(label) * 4, px)
        canvas.create_text(label_x, bottom + 13, text=label, fill=colors['muted'], font=MONO,
                           tags='spectrum_axis')
    for tick in _axis_ticks(max_amplitude, (bottom - top) / 39):
        py = bottom - tick / max_amplitude * (bottom - top)
        if tick:
            canvas.create_line(left, py, right, py, fill=colors['border'], tags='spectrum_axis')
        canvas.create_text(left - 8, py, text=f'{tick:.5g}', anchor='e', fill=colors['muted'], font=MONO,
                           tags='spectrum_axis')

    def location(frequency, value):
        return left + frequency / max_hz * (right - left), bottom - value / max_amplitude * (bottom - top)

    def flatten(pairs):
        return [coordinate for pair in pairs for coordinate in pair]

    reduced = points if len(points) <= (right - left) * 4 else envelope(points, 0, max_hz, right - left)
    trace_coords = [location(frequency, value) for frequency, value in reduced]
    if len(trace_coords) >= 2:
        fill = _hex(_blend(background, trace, .12))
        canvas.create_polygon(*flatten([(left, bottom), *trace_coords, (right, bottom)]),
                              fill=fill, outline='', tags='spectrum_area')
        canvas.create_line(*flatten(trace_coords), fill=trace, width=2, joinstyle='round',
                           tags=('spectrum', 'spectrum_curve', 'spectrum_trace'))

    stats = f'{result["count"]} 点  ·  采样 {result["sample_hz"]:.6g} Hz'
    if width >= 345:
        stats += f'  ·  上限 {max_hz:.6g} Hz'
    if width >= 560:
        stats += f'  ·  Δf {result["sample_hz"] / result["count"]:.5g} Hz'
    canvas.create_text(12, 34, text=stats, anchor='w', fill=colors['muted'], font=UI)
    peak_hz, peak_amplitude = result['peak_hz'], result['peak_amplitude']
    if math.isfinite(peak_hz) and math.isfinite(peak_amplitude) and peak_hz > 0 and peak_amplitude > 0:
        px, py = location(peak_hz, peak_amplitude)
        canvas.create_line(px, top, px, bottom, fill=peak_color, dash=(3, 4), tags='spectrum_peak')
        canvas.create_oval(px - 4, py - 4, px + 4, py + 4, fill=peak_color, outline=background,
                           tags='spectrum_peak')
        label = f'峰值 {peak_hz:.6g} Hz  ·  幅值 {peak_amplitude:.5g}'
        canvas.create_text(min(right - len(label) * 4, max(left + len(label) * 4, px)), top + 11,
                           text=label, fill=peak_color, font=UI, tags='spectrum_peak')
    elif peak_amplitude == 0:
        _note(canvas, colors, left, top, right, bottom, '当前窗口内没有可见的交流分量')
    if note:
        canvas.create_text((left + right) / 2, height - 8, text=note, fill=colors['muted'], font=UI, anchor='s',
                           width=max(1, right - left - 130), tags='spectrum_note')
    _readout(app, canvas, getattr(canvas, '_spectrum_pointer', None))


def _note(canvas, colors, left, top, right, bottom, note):
    canvas.create_text((left + right) / 2, (top + bottom) / 2, text=note, width=max(1, right - left - 18),
                       justify='center', fill=colors['muted'], font=UI, tags='spectrum_note')


def _readout(app, canvas, pointer):
    canvas.delete('spectrum_crosshair')
    canvas._spectrum_bin = None
    geometry = getattr(canvas, '_spectrum_geometry', None)
    if not geometry or not pointer:
        return
    left, top, right, bottom, max_hz, max_amplitude = geometry
    x, y = pointer
    if not (left <= x <= right and top <= y <= bottom):
        return
    frequency = (x - left) / (right - left) * max_hz
    points = canvas._spectrum_result['points']
    i = min(len(points) - 1, bisect.bisect_left(points, (frequency,)))
    if i and frequency - points[i - 1][0] <= points[i][0] - frequency:
        i -= 1
    frequency, amplitude = canvas._spectrum_bin = points[i]
    px = left + frequency / max_hz * (right - left)
    py = bottom - amplitude / max_amplitude * (bottom - top)
    p = app.palette
    tag = 'spectrum_crosshair'
    canvas.create_line(px, top, px, bottom, fill=p['muted'], dash=(3, 3), tags=tag)
    canvas.create_line(left, py, right, py, fill=p['muted'], dash=(3, 3), tags=tag)
    canvas.create_oval(px - 4, py - 4, px + 4, py + 4, fill=canvas._spectrum_color,
                       outline=canvas._spectrum_background, tags=tag)
    # 读数靠近鼠标，指针移到右侧时把读数放在左边。
    labels = (f'{frequency:.7g} Hz', f'幅值 {amplitude:.6g}')
    label_width = max(map(len, labels)) * 8 + 21
    x0 = min(max(8, px + 11 if px + label_width + 11 <= right else px - label_width - 11),
             max(8, canvas.winfo_width() - label_width - 8))
    y0 = min(max(top, y + 12), bottom - 38)
    canvas.create_rectangle(x0, y0, x0 + label_width, y0 + 38, fill=p['panel'], outline=p['border'], tags=tag)
    for row, label in enumerate(labels):
        canvas.create_text(x0 + 7, y0 + 11 + row * 16, text=label, fill=p['text'], font=MONO, anchor='w', tags=tag)


def hover(app, event):
    canvas = event.widget
    geometry = getattr(canvas, '_spectrum_geometry', None)
    if geometry:
        left, top, right, bottom, *_ = geometry
        pointer = (event.x, event.y) if left <= event.x <= right and top <= event.y <= bottom else None
    else:
        pointer = None
    if pointer != getattr(canvas, '_spectrum_pointer', None):
        canvas._spectrum_pointer = pointer
        _readout(app, canvas, pointer)
    canvas.configure(cursor='crosshair' if pointer else '')


def leave(app, event):
    event.widget._spectrum_pointer = None
    _readout(app, event.widget, None)
    event.widget.configure(cursor='')
