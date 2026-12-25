"""同步时间轴、分轨波形及游标测量。"""
import bisect
import math
from operator import itemgetter

from PIL import Image, ImageColor, ImageDraw, ImageTk


MONO = ('Consolas', -13)
UI = ('Microsoft YaHei UI', -12)
AXIS_MODES = ('自动纵轴', '固定纵轴', '独立纵轴', '分轨显示')
TIME_MIN, TIME_MAX = .2, 600.0
RIGHT_GUTTER = 16


def history_bounds(app):
    if app.replay_reader:
        return app.replay_reader.begin, app.replay_reader.end
    if app.wave:
        return app.wave[0][0], app.wave[-1][0]


def view_bounds(app):
    seconds = app._wave_seconds()
    latest = app.replay_position.get() if app.replay_reader else app.wave[-1][0] if app.wave else 0
    end = latest if app.plot_end is None else app.plot_end
    return end - seconds, end


def data_window(app):
    start, end = view_bounds(app)
    if app.replay_reader:
        points = list(app.replay_reader.window(start, end))
    else:
        # 实时窗口在队尾。按时间倒序扫描，抵达左边界后即可停止。
        points = []
        for point in reversed(app.wave):
            if point[0] < start:
                break
            if point[0] <= end:
                points.append(point)
        points.reverse()
    return start, end, points


def _minmax_envelope(series, width, start, end):
    """时间有序的样本按像素列分组，每列保留首末点和极值。"""
    if len(series) <= width * 4 or end <= start:
        return series
    reduced = []
    step = (end - start) / width
    first = 0
    value = itemgetter(1)
    for col in range(1, width + 1):
        last = len(series) if col == width else bisect.bisect_left(series, (start + col * step,), first)
        bucket = series[first:last]
        if len(bucket) > 4:
            low = min(bucket, key=value)
            high = max(bucket, key=value)
            bucket = sorted({bucket[0], bucket[-1], low, high})
        reduced.extend(bucket)
        first = last
    return reduced


def _ticks(low, high, count):
    """让刻度落在 1、2、5 的十进制倍数上。"""
    step = (high - low) / max(count, 1)
    if step <= 0 or not math.isfinite(step):
        return []
    scale = 10 ** math.floor(math.log10(step))
    step = next(n * scale for n in (1, 2, 5, 10) if n * scale >= step)
    return [i * step for i in range(math.ceil(low / step), math.floor(high / step) + 1)]


def _padded(low, high):
    pad = max((high - low) * .08, max(abs(low), abs(high), 1) * .01)
    return low - pad, high + pad


def _ranges(app, series):
    limits = {name: (min(points, key=itemgetter(1))[1], max(points, key=itemgetter(1))[1])
              for name, points in series.items() if points}
    common = _padded(min(a for a, _ in limits.values()), max(b for _, b in limits.values())) if limits else (-1, 1)
    mode = app.axis_mode.get()
    if mode == '固定纵轴':
        try:
            low, high = float(app.axis_low.get()), float(app.axis_high.get())
            if low >= high or not math.isfinite(high - low):
                raise ValueError
            common = low, high
        except ValueError:
            app.plot_measure_var.set('纵轴范围须为有限数值，且下限小于上限')
    ranges = dict.fromkeys(series, common)
    if mode in ('独立纵轴', '分轨显示'):
        for name, bounds in limits.items():
            ranges[name] = app.axis_ranges.get(name, _padded(*bounds))
    return common, ranges


def _blend(background, foreground, ratio):
    rgb = zip(ImageColor.getrgb(background), ImageColor.getrgb(foreground))
    return tuple(round(a + (b - a) * ratio) for a, b in rgb)


def _hex(rgb):
    return '#%02x%02x%02x' % rgb


def _channel_color(app, name):
    color = app.wave_colors[name]
    if app.theme_var.get() == '浅色':
        color = _hex(_blend(color, '#19354a', .43))
    return color


def _legend(app, canvas, channels, width, height):
    canvas._plot_buttons = []
    canvas._plot_page_count = 1
    p = app.palette
    if not channels:
        canvas.create_text(12, 23, anchor='w', text='通道  0', font=UI, fill=p['muted'])
        canvas.create_line(0, 46, width, 46, fill=p['border'])
        return []
    stacked = app.axis_mode.get() == '分轨显示'
    heading = 76
    available = width - heading - 12
    capacity = max(1, available // 138)
    if stacked:
        capacity = min(capacity, max(1, (height - 132) // 70))
    if len(channels) > capacity:
        available -= 84
        capacity = max(1, min(capacity, available // 118))
        if available < 85:
            heading = 12
            available = width - heading - 96
    pages = canvas._plot_page_count = math.ceil(len(channels) / capacity)
    page = canvas._plot_page = min(getattr(canvas, '_plot_page', 0), pages - 1)
    shown = channels[page * capacity:(page + 1) * capacity]
    cell = min(235, available // min(capacity, len(channels)))
    if heading > 12:
        canvas.create_text(12, 23, anchor='w', text=f'通道  {len(channels)}', font=UI, fill=p['muted'])
    for i, name in enumerate(shown):
        x = heading + i * cell
        hidden = name in app.plot_hidden
        color = p['muted'] if hidden else _channel_color(app, name)
        canvas.create_rectangle(x, 5, x + cell - 6, 41,
                                fill=p['editor'] if hidden else _hex(_blend(p['editor'], color, .09)),
                                outline=p['border'])
        canvas.create_oval(x + 7, 11, x + 14, 18, outline=color, fill='' if hidden else color)
        chars = max(4, (cell - 35) // 8)
        label = name if len(name) <= chars else '…' + name[1 - chars:]
        canvas.create_text(x + 22, 15, text=label, anchor='w', font=MONO, fill=color)
        if not hidden:
            item = canvas.create_text(x + 22, 30, anchor='w', font=MONO, fill=p['text'], tags='reading')
            canvas._plot_readings[item] = name
        else:
            canvas.create_text(x + 22, 30, anchor='w', font=UI, fill=p['muted'], text='已隐藏')
        canvas._plot_buttons.append((x, x + cell, name))
    if pages > 1:
        canvas.create_text(width - 46, 23, text=f'{page + 1}/{pages}', fill=p['muted'], font=MONO)
        for x, direction in ((width - 83, -1), (width - 10, 1)):
            canvas.create_line(x - 3 * direction, 18, x + 2 * direction, 23,
                               x - 3 * direction, 28, fill=p['text'], width=2)
            canvas._plot_buttons.append((x - 9, x + 9, direction))
    canvas.create_line(0, 46, width, 46, fill=p['border'])
    return shown if stacked else channels


def _grid(app, canvas, layer):
    left, top, right, bottom, start, end, common = canvas._plot_geometry
    width, height = layer.size
    p = app.palette
    painter = ImageDraw.Draw(layer)
    border = p['border']
    minor = _blend(canvas._plot_background, border, .52)
    origin = canvas._plot_origin
    ticks = _ticks(start - origin, end - origin, (right - left) / 80)
    for tick in ticks:
        x = round((tick - (start - origin)) / (end - start) * width)
        painter.line((x, 0, x, height), fill=border, width=2)
        if len(ticks) > 1:
            for i in (1, 2, 3, 4):
                xx = x + (ticks[1] - ticks[0]) / (end - start) * width * i / 5
                painter.line((xx, 0, xx, height), fill=minor, width=1)
        label_x = left + x / 2
        label = f'{tick:.8g}'
        # 最后一段时间刻度向左对齐内容，为右侧单位留出空间。
        half_width = len(label) * 4
        canvas.create_text(min(label_x, right - half_width), bottom + 14,
                           text=label, fill=p['muted'], font=MONO)
    canvas.create_text(right + RIGHT_GUTTER // 2, bottom + 14, text='s', fill=p['muted'], font=MONO)
    mode = app.axis_mode.get()
    names = list(canvas._plot_ranges)
    if names and mode == '分轨显示':
        axes = names
    elif names and mode == '独立纵轴':
        axes = names[:canvas._plot_axis_count]
    else:
        axes = [None]
    canvas._plot_axes = []
    for i, name in enumerate(axes):
        low, high = canvas._plot_ranges.get(name, common)
        y1, y2 = canvas._plot_lanes.get(name, (top, bottom))
        color = _channel_color(app, name) if name else p['muted']
        on_right = i > 0 and mode == '独立纵轴'
        x = right + 8 + (i - 1) * 64 if on_right else left - 9
        canvas._plot_axes.append((x, name))
        if not on_right:
            painter.line((0, (y1 - top) * 2, width, (y1 - top) * 2), fill=border, width=2)
        for tick in _ticks(low, high, (y2 - y1) / 34):
            y = y1 + (high - tick) / (high - low) * (y2 - y1)
            if not on_right:
                yy = round((y - top) * 2)
                painter.line((0, yy, width, yy), fill=border, width=2)
                if tick == 0:
                    for xx in range(0, width, 14):
                        painter.line((xx, yy, xx + 6, yy), fill=p['muted'], width=1)
            if mode != '分轨显示' or y1 + 6 <= y <= y2 - 6:
                canvas.create_text(x, y, text=f'{tick:.5g}', anchor='w' if on_right else 'e',
                                   fill=color, font=MONO)
    painter.rectangle((0, 0, width - 1, height - 1), outline=border, width=2)


def _paths(app, canvas, layer, series):
    left, top, right, _, start, end, _ = canvas._plot_geometry
    painter = ImageDraw.Draw(layer)
    for name, points in series.items():
        y1, y2 = canvas._plot_lanes[name]
        low, high = canvas._plot_ranges[name]
        dx = (layer.width - 1) / (end - start)
        dy = (2 * (y2 - y1) - 2) / (high - low)
        coords = [((t - start) * dx, (y1 - top) * 2 + (high - v) * dy)
                  for t, v in _minmax_envelope(points, right - left, start, end)]
        color = _channel_color(app, name)
        clip_top, clip_bottom = (y1 - top) * 2, (y2 - top) * 2 - 2
        ref = getattr(app,'reference',{}).get(name,())
        if ref:
            pixels = [(t*dx, (y1-top)*2+(high-v)*dy) for t,v in ref if t <= end-start]
            if len(pixels)>1:
                for segment in _clip_trace(pixels,clip_top,clip_bottom):
                    painter.line(segment,fill='#9099a5',width=2)
        if len(coords) >= 2:
            if all(clip_top <= y <= clip_bottom for _, y in coords):
                painter.line(coords, fill=color, width=3)
            else:
                for segment in _clip_trace(coords, clip_top, clip_bottom):
                    painter.line(segment, fill=color, width=3)
        elif coords:
            x, y = coords[0]
            if clip_top <= y <= clip_bottom:
                painter.ellipse((x - 4, y - 4, x + 4, y + 4), fill=color)


def _clip_trace(coords, top, bottom):
    """保留真实的边界交点，避免超量程的信号沿边缘形成假平线。"""
    line = []
    for (x0, y0), (x1, y1) in zip(coords, coords[1:]):
        if max(y0, y1) < top or min(y0, y1) > bottom or not all(map(math.isfinite, (y0, y1))):
            if line:
                yield line
                line = []
            continue
        p0, p1 = (x0, y0), (x1, y1)
        if not top <= y0 <= bottom:
            edge = min(bottom, max(top, y0))
            p0 = (x0 + (x1 - x0) * ((edge - y0) / (y1 - y0)), edge)
        if not top <= y1 <= bottom:
            edge = min(bottom, max(top, y1))
            p1 = (x0 + (x1 - x0) * ((edge - y0) / (y1 - y0)), edge)
        if line and line[-1] != p0:
            yield line
            line = []
        if not line:
            line.append(p0)
        line.append(p1)
    if line:
        yield line


def draw(app, canvas):
    canvas.delete('all')
    canvas._plot_geometry = None
    canvas._plot_timeline = None
    canvas._timeline_signature = None
    width, height = canvas.winfo_width(), canvas.winfo_height()
    if width < 180 or height < 140:
        return
    p = app.palette
    canvas.configure(background=p['panel'])
    canvas._plot_readings = {}
    channels = [n.expression for n in app.watch if n.expression in app.wave_colors]
    channels.extend(k for k in getattr(app,'math_channels',{}) if k in app.wave_colors)
    shown = _legend(app, canvas, channels, width, height)
    names = [n for n in shown if n not in app.plot_hidden]
    if names or app.replay_reader:
        start, end, points = data_window(app)
    else:
        end = app.plot_end if app.plot_end is not None else app.wave[-1][0] if app.wave else 0
        start, points = end - app._wave_seconds(), ()
    if app.replay_reader:
        app.last_values = points[-1][1] if points else {}
        for node in app.watch:
            value = app.last_values.get(node.expression)
            app.watch_tree.set(node.expression, 'value', node.display(value) if value is not None else '—')
    series = {name: [] for name in names}
    # 观测列少时按列取值，只有少数通道出现在一帧时按帧分发。
    if len(names) <= 4:
        for name in names:
            series[name] = [(t, v) for t, values in points
                            if (v := values.get(name)) is not None and math.isfinite(v)]
    else:
        for t, values in points:
            keys = names if len(names) <= len(values) else values
            for name in keys:
                if (items := series.get(name)) is not None and (v := values.get(name)) is not None and math.isfinite(v):
                    items.append((t, v))
    common, ranges = _ranges(app, series)
    mode = app.axis_mode.get()
    extra = min(3, max(0, (width - 330) // 130), max(0, len(names) - 1)) if mode == '独立纵轴' else 0
    canvas._plot_axis_count = 1 + extra
    left, right, top, bottom = 72, width - RIGHT_GUTTER - extra * 64, 56, height - 68
    plot_width, plot_height = right - left, bottom - top
    canvas._plot_geometry = (left, top, right, bottom, start, end, common)
    canvas._plot_origin = app.replay_reader.begin if app.replay_reader else (app.origin or 0)
    canvas._plot_ranges = ranges
    canvas._plot_series = series
    canvas._plot_series_points = {name: len(items) for name, items in series.items()}
    canvas._plot_lanes = dict.fromkeys(names, (top, bottom))
    if mode == '分轨显示':
        for i, name in enumerate(names):
            canvas._plot_lanes[name] = (top + plot_height * i // len(names), top + plot_height * (i + 1) // len(names))
    canvas._plot_background = '#ffffff' if app.theme_var.get() == '浅色' else '#17191c'
    layer = Image.new('RGB', (plot_width * 2, plot_height * 2), canvas._plot_background)
    _grid(app, canvas, layer)
    _paths(app, canvas, layer, series)
    # 直接传输抗锯齿 RGB 图像，避免逐帧调色板量化和 GIF 编解码。
    resized = layer.resize((plot_width, plot_height), Image.Resampling.BILINEAR)
    canvas._plot_image = ImageTk.PhotoImage(resized, master=canvas)
    tags = ('wave', 'wave_layer', 'grid') if names else ('wave_layer', 'grid')
    canvas.create_image(left, top, image=canvas._plot_image, anchor='nw', tags=tags)
    for t,idx in getattr(app,'markers',()):
        if start <= t <= end:
            x = left + (t-start)*plot_width/(end-start)
            canvas.create_line(x,top,x,bottom,dash=(3,4),fill=p['warning'],tags='marker')
            canvas.create_text(x-3,top+10,text=f'M{idx}',fill=p['warning'],anchor='e',tags='marker')
    draw_timeline(app, canvas)
    _cursors(app, canvas)
    _readout(app, canvas, getattr(canvas, '_plot_pointer', None))


def draw_timeline(app, canvas):
    geometry = getattr(canvas, '_plot_geometry', None)
    if not geometry:
        return
    bounds = history_bounds(app)
    _, _, _, _, start, end, _ = geometry
    signature = (bounds, start, end)
    if signature == canvas._timeline_signature:
        return
    canvas._timeline_signature = signature
    canvas.delete('timeline')
    canvas._plot_timeline = None
    p = app.palette
    width, height = canvas.winfo_width(), canvas.winfo_height()
    left, right, top, bottom = 72, width - RIGHT_GUTTER, height - 39, height - 18
    canvas.create_text(12, (top + bottom) / 2, text='历史', anchor='w', fill=p['muted'], font=UI, tags='timeline')
    canvas.create_rectangle(left, top + 3, right, bottom - 3, fill=p['editor'], outline=p['border'], tags='timeline')
    if not bounds:
        return
    first, last = bounds
    span = last - first
    if span <= 0:
        x1, x2 = left, right
    else:
        pixel = lambda t: left + (right - left) * max(0., min(1., (t - first) / span))
        x1, x2 = pixel(start), pixel(end)
        canvas._plot_timeline = (left, top, right, bottom, first, last)
    if end >= first and start <= last:
        x1 = min(x1, right - 2)
        x2 = max(x2, x1 + 2)
        canvas.create_rectangle(x1, top + 2, x2, bottom - 2,
                                fill=_hex(_blend(p['panel'], p['accent'], .26)), outline=p['accent'], tags='timeline')
        for x in (x1, x2):
            canvas.create_line(x, top + 2, x, bottom - 2, fill=p['accent'], width=2, tags='timeline')
    for x, t, anchor in ((left, first, 'w'), (right, last, 'e')):
        canvas.create_text(x, bottom + 7, anchor=anchor, text=f'{t - canvas._plot_origin:.7g} s', font=MONO,
                           fill=p['muted'], tags='timeline')

def _nearest(series, timestamp):
    if not series or timestamp < series[0][0] or timestamp > series[-1][0]:
        return None
    i = bisect.bisect_left(series, (timestamp,))
    if i and timestamp - series[i - 1][0] <= series[i][0] - timestamp:
        i -= 1
    return series[i]


def _readout(app, canvas, pointer):
    """悬浮时只移动十字线和更新图例，不重绘采样层。"""
    canvas.delete('crosshair')
    left, top, right, bottom, start, end, _ = canvas._plot_geometry
    if pointer and left <= pointer[0] <= right and top <= pointer[1] <= bottom:
        x, y = pointer
        p = app.palette
        timestamp = start + (x - left) / (right - left) * (end - start)
        canvas.create_line(x, top, x, bottom, fill=p['muted'], dash=(2, 3), tags='crosshair')
        canvas.create_line(left, y, right, y, fill=p['muted'], dash=(2, 3), tags='crosshair')
        tx = max(left, min(x, canvas.winfo_width() - 54))
        canvas.create_rectangle(tx - 53, bottom + 5, tx + 53, bottom + 26, fill=p['panel'],
                                outline=p['accent'], tags='crosshair')
        canvas.create_text(tx, bottom + 15, text=f'{timestamp - canvas._plot_origin:.8g} s',
                           font=MONO, fill=p['text'], tags='crosshair')
    else:
        timestamp = None
    for item, name in canvas._plot_readings.items():
        series = canvas._plot_series[name]
        sample = _nearest(series, timestamp) if timestamp is not None else series[-1] if series else None
        canvas.itemconfigure(item, text=f'{sample[1]:.6g}' if sample else '—')
        if sample and timestamp is not None:
            t, value = sample
            low, high = canvas._plot_ranges[name]
            y1, y2 = canvas._plot_lanes[name]
            if low <= value <= high:
                x = left + (t - start) / (end - start) * (right - left)
                y = y1 + (high - value) / (high - low) * (y2 - y1)
                canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill=_channel_color(app, name),
                                   outline=app.palette['editor'], tags='crosshair')


def _button(canvas, x, y):
    if 4 <= y <= 42:
        return next((name for a, b, name in canvas._plot_buttons if a <= x < b), None)


def _over_timeline(canvas, x, y):
    timeline = getattr(canvas, '_plot_timeline', None)
    return timeline and timeline[0] <= x <= timeline[2] and timeline[1] <= y <= timeline[3]


def _seek_timeline(app, canvas, x, timeline, offset):
    left, _, right, _, first, last = timeline
    seconds = app._wave_seconds()
    anchor = first + max(0., min(1., (x - left) / (right - left))) * (last - first)
    app.plot_end = min(last, max(first + seconds, anchor + offset))
    app.draw_wave()


def hover(app, event):
    canvas = event.widget
    geometry = getattr(canvas, '_plot_geometry', None)
    if not geometry or getattr(app, '_plot_drag', None) or getattr(app, '_timeline_drag', None):
        return
    left, top, right, bottom, *_ = geometry
    over_button = (_button(canvas, event.x, event.y) is not None
                   or _over_timeline(canvas, event.x, event.y))
    pointer = ((event.x, event.y) if left <= event.x <= right and top <= event.y <= bottom
               and any(canvas._plot_series.values()) else None)
    canvas.configure(cursor='hand2' if over_button else 'crosshair' if pointer else '')
    if getattr(canvas, '_plot_pointer', None) != pointer:
        canvas._plot_pointer = pointer
        _readout(app, canvas, pointer)


def leave(app, event):
    canvas = event.widget
    canvas._plot_pointer = None
    if getattr(canvas, '_plot_geometry', None):
        _readout(app, canvas, None)
    canvas.configure(cursor='')


def _cursors(app, canvas):
    left, top, right, bottom, start, end, _ = canvas._plot_geometry
    canvas.delete('cursor')
    if not app.plot_cursors:
        return
    for label, timestamp in app.plot_cursors.items():
        if start <= timestamp <= end:
            x = left + (timestamp - start) / (end - start) * (right - left)
            color = '#ffb454' if label == 'A' else '#c695ff'
            canvas.create_line(x, top, x, bottom, fill=color, dash=(4, 3), tags='cursor')
            canvas.create_rectangle(x - 8, top, x + 8, top + 17, fill=color, outline='', tags='cursor')
            canvas.create_text(x, top + 8, text=label, font=MONO, fill='#161921', tags='cursor')
    if len(app.plot_cursors) == 1:
        label, t = next(iter(app.plot_cursors.items()))
        app.plot_measure_var.set(f'游标 {label}   {t - canvas._plot_origin:.8g} s')
        return
    a, b = app.plot_cursors['A'], app.plot_cursors['B']
    measurements = [f'Δt={b - a:.6g}s']
    if b != a:
        measurements.append(f'{1 / abs(b - a):.6g} Hz')
    for name in list(canvas._plot_series)[:4]:
        series = canvas._plot_series[name]
        va, vb = _nearest(series, a), _nearest(series, b)
        values = f'A={va[1]:.6g} B={vb[1]:.6g} Δ={vb[1] - va[1]:.6g}' if va and vb else 'Δ=—'
        measurements.append(f'{name}  {values}')
    app.plot_measure_var.set(' · '.join(measurements))


def press(app, event):
    canvas = event.widget
    geometry = getattr(canvas, '_plot_geometry', None)
    if not geometry:
        return
    button = _button(canvas, event.x, event.y)
    if button is not None:
        if isinstance(button, int):
            canvas._plot_page = (canvas._plot_page + button) % canvas._plot_page_count
            canvas._last_signature = None
        else:
            app.plot_hidden.symmetric_difference_update({button})
        app.draw_wave()
        return
    left, top, right, bottom, start, end, _ = geometry
    if _over_timeline(canvas, event.x, event.y):
        timeline = canvas._plot_timeline
        tleft, _, tright, _, first, last = timeline
        time_at_x = first + (event.x - tleft) / (tright - tleft) * (last - first)
        offset = end - time_at_x if start <= time_at_x <= end else (end - start) / 2
        app._timeline_drag = (canvas, timeline, offset)
        canvas._plot_pointer = None
        _seek_timeline(app, canvas, event.x, timeline, offset)
        return
    if not (left <= event.x <= right and top <= event.y <= bottom):
        return
    mode = app.plot_mode.get()
    timestamp = start + (event.x - left) / (right - left) * (end - start)
    canvas._plot_pointer = None
    _readout(app, canvas, None)
    if mode.startswith('游标'):
        app.plot_end = end
        app.plot_cursors[mode[-1]] = timestamp
        app.draw_wave()
    app._plot_drag = (canvas, event.x, event.y, geometry, mode)


def motion(app, event):
    timeline_drag = getattr(app, '_timeline_drag', None)
    if timeline_drag and event.widget is timeline_drag[0]:
        _seek_timeline(app, timeline_drag[0], event.x, *timeline_drag[1:])
        return
    drag = getattr(app, '_plot_drag', None)
    if not drag or event.widget is not drag[0]:
        return
    canvas, x, y, geometry, mode = drag
    left, top, right, bottom, start, end, _ = geometry
    if mode == '平移':
        app.plot_end = end - (event.x - x) / (right - left) * (end - start)
        app.draw_wave()
    elif mode.startswith('游标'):
        app.plot_cursors[mode[-1]] = start + (min(right, max(left, event.x)) - left) / (right - left) * (end - start)
        _cursors(app, canvas)
    else:
        canvas.delete('zoom_box')
        canvas.create_rectangle(x, y, max(left, min(right, event.x)), max(top, min(bottom, event.y)),
                                outline=app.palette['accent'], dash=(4, 3), tags='zoom_box')


def release(app, event):
    timeline_drag = getattr(app, '_timeline_drag', None)
    if timeline_drag and event.widget is timeline_drag[0]:
        app._timeline_drag = None
        return
    drag, app._plot_drag = getattr(app, '_plot_drag', None), None
    if not drag:
        return
    canvas, x, y, geometry, mode = drag
    canvas.delete('zoom_box')
    if mode != '框选':
        return
    left, top, right, bottom, start, end, common = geometry
    x2, y2 = max(left, min(right, event.x)), max(top, min(bottom, event.y))
    if abs(x2 - x) < 8:
        return
    app.plot_end = start + (max(x, x2) - left) / (right - left) * (end - start)
    app.seconds_var.set(f'{max(TIME_MIN, abs(x2 - x) / (right - left) * (end - start)):.8g}')
    if abs(y2 - y) >= 8 and app.axis_mode.get() not in ('分轨显示', '独立纵轴'):
        low, high = common
        limits = sorted((high - (y - top) / (bottom - top) * (high - low), high - (y2 - top) / (bottom - top) * (high - low)))
        app.axis_low.set(f'{limits[0]:.9g}')
        app.axis_high.set(f'{limits[1]:.9g}')
        app.axis_mode.set('固定纵轴')
    app.draw_wave()


def _zoom_time(app, x, geometry, factor):
    left, _, right, _, start, end, _ = geometry
    fraction = min(1.0, max(0.0, (x - left) / (right - left)))
    duration = min(TIME_MAX, max(TIME_MIN, (end - start) * factor))
    anchor = start + fraction * (end - start)
    app.plot_end = anchor + (1 - fraction) * duration
    app.seconds_var.set(f'{duration:.8g}')


def _zoom_range(limits, fraction, factor):
    low, high = limits
    span = max(1e-12, (high - low) * factor)
    anchor = low + fraction * (high - low)
    new_low = anchor - fraction * span
    return new_low, new_low + span


def _zoom_y(app, canvas, y, geometry, factor, axis_name=None):
    left, top, right, bottom, _, _, common = geometry
    if app.axis_mode.get() == '分轨显示':
        for name, (y1, y2) in canvas._plot_lanes.items():
            if y1 <= y <= y2 and y2 > y1:
                app.axis_ranges[name] = _zoom_range(canvas._plot_ranges[name], (y2 - y) / (y2 - y1), factor)
                break
        return
    fraction = min(1.0, max(0.0, (bottom - y) / (bottom - top)))
    if app.axis_mode.get() == '独立纵轴' and axis_name == '*':
        app.axis_ranges.update({name: _zoom_range(limits, fraction, factor)
                                for name, limits in canvas._plot_ranges.items()})
        return
    if app.axis_mode.get() == '独立纵轴' and axis_name in canvas._plot_ranges:
        app.axis_ranges[axis_name] = _zoom_range(canvas._plot_ranges[axis_name], fraction, factor)
        return
    low, high = _zoom_range(canvas._plot_ranges.get(None, common), fraction, factor)
    app.axis_low.set(f'{low:.9g}')
    app.axis_high.set(f'{high:.9g}')
    app.axis_mode.set('固定纵轴')


def zoom(app, event):
    canvas = getattr(event, 'widget', None)
    if canvas is None:
        seconds = min(TIME_MAX, max(TIME_MIN, app._wave_seconds() * (.8 if event.delta > 0 else 1.25)))
        app.seconds_var.set(f'{seconds:.8g}')
        app.draw_wave()
        return 'break'
    geometry = getattr(canvas, '_plot_geometry', None)
    if not geometry or not event.delta:
        return 'break'
    left, top, right, bottom, _, _, _ = geometry
    factor = .8 if event.delta > 0 else 1.25
    on_x_axis = left <= event.x <= right and bottom < event.y < bottom + 28
    on_y_axis = top <= event.y <= bottom and (event.x < left or event.x > right)
    on_plot = left <= event.x <= right and top <= event.y <= bottom
    if on_x_axis or on_plot:
        _zoom_time(app, event.x, geometry, factor)
    if on_y_axis or on_plot:
        axis_name = None
        if on_plot and app.axis_mode.get() == '独立纵轴':
            axis_name = '*'
        elif app.axis_mode.get() == '独立纵轴' and canvas._plot_axes:
            axis_name = min(canvas._plot_axes, key=lambda item: abs(item[0] - event.x))[1]
        _zoom_y(app, canvas, event.y, geometry, factor, axis_name)
    if on_x_axis or on_y_axis or on_plot:
        app._draw_wave(canvas)
    return 'break'
