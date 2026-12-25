"""分析、会话记录回放和调试面板。"""
from collections import deque
import csv
from itertools import islice
import logging
import json
import math
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from analysis_tools import FFT_MAX, MAX_WATCH, SessionReader, SessionWriter, session_spectrum_points, spectrum
from advanced_plot import AXIS_MODES, TIME_MAX, TIME_MIN, history_bounds, view_bounds
from symbols import Variable, TypeInfo, manual_variable


SPECTRUM_SIZES = ('自动', '256', '512', '1024', '2048', '4096', '8192', str(FFT_MAX))


class Workbench:
    def init_workbench(self):
        self.plot_end = None
        self.plot_cursors = {}
        self.plot_hidden = set()
        self.plot_mode = tk.StringVar(value='平移')
        self.plot_follow_var = tk.StringVar(value='暂停滚屏')
        self.axis_mode = tk.StringVar(value='自动纵轴')
        self.axis_low, self.axis_high = tk.StringVar(value='-1'), tk.StringVar(value='1')
        self.axis_ranges = {}
        self.plot_measure_var = tk.StringVar(value='拖动平移 · 滚轮缩放 · 点击通道切换显示')
        self.wave_domain_var = tk.StringVar(value='时域')
        self.spectrum_channel_var = tk.StringVar()
        self.spectrum_size_var = tk.StringVar(value='自动')
        self.spectrum_result = None
        self.spectrum_note = ''
        self._spectrum_scope = None
        self._spectrum_key = None
        self._spectrum_work = None
        self._spectrum_epoch = 0
        self._spectrum_due = 0.0
        self.replay_reader = None
        self.replay_position = tk.DoubleVar(value=0)
        self.replay_speed = tk.StringVar(value='1')
        self.replay_playing = False
        self.recording_var = tk.StringVar(value='未记录')
        self.trigger_expression = tk.StringVar()
        self.trigger_level = tk.StringVar(value='0')
        self.trigger_edge = tk.StringVar(value='上升沿')
        self.trigger_post = tk.StringVar(value='1')
        self.buffer_frames = tk.StringVar(value='100000')
        self._replay_loading = False

    def add_workbench_menu(self):
        menu = tk.Menu(self.menu_bar, tearoff=False)
        menu.add_command(label='波形分析与记录…', command=self.show_analysis)
        menu.add_command(label='调试面板…', command=self.show_debug)
        menu.add_command(label='暂停后快照', command=lambda: self.worker.submit('debug_action', 'snapshot'))
        self.menu_bar.insert_cascade(4, label='工具', menu=menu)
        return menu

    def live_plot(self):
        self.plot_end = None
        self.plot_cursors.clear()
        self.axis_ranges.clear()
        self.axis_mode.set('自动纵轴')
        self.plot_measure_var.set('拖动平移 · 滚轮缩放 · 点击通道切换显示')
        self.draw_wave()

    def toggle_plot_follow(self):
        bounds = history_bounds(self)
        if self.plot_end is None and bounds:
            self.plot_end = self.replay_position.get() if self.replay_reader else bounds[1]
        else:
            self.plot_end = None
        self.draw_wave()

    def fit_plot_history(self):
        bounds = history_bounds(self)
        if bounds:
            first, last = bounds
            self.seconds_var.set(f'{min(TIME_MAX, max(TIME_MIN, last - first)):.9g}')
            self.plot_end = last
            self.autoscale_plot()

    def autoscale_plot(self):
        self.axis_ranges.clear()
        if self.axis_mode.get() == '固定纵轴':
            self.axis_mode.set('自动纵轴')
        self.draw_wave()

    def show_analysis(self):
        if 'analysis' not in self.config_panels:
            body = self._create_config_panel('analysis', '波形分析与会话')
            notebook = ttk.Notebook(body)
            notebook.pack(fill='both', expand=True)
            axes, sessions = ttk.Frame(notebook, padding=8), ttk.Frame(notebook, padding=8)
            notebook.add(axes, text='波形'); notebook.add(sessions, text='记录 / 回放')
            for frame in (axes, sessions): frame.columnconfigure(1, weight=1)
            ttk.Label(axes, text='鼠标操作').grid(row=0, column=0, sticky='w', pady=5)
            ttk.Combobox(axes, textvariable=self.plot_mode, values=('平移', '框选', '游标A', '游标B'), state='readonly', width=12).grid(row=0, column=1, sticky='ew')
            ttk.Label(axes, text='纵轴模式').grid(row=1, column=0, sticky='w', pady=5)
            combo = ttk.Combobox(axes, textvariable=self.axis_mode, values=AXIS_MODES, state='readonly', width=12)
            combo.grid(row=1, column=1, sticky='ew'); combo.bind('<<ComboboxSelected>>', lambda _: self.draw_wave())
            for row, (label, variable) in enumerate((('下限', self.axis_low), ('上限', self.axis_high)), 2):
                ttk.Label(axes, text=label).grid(row=row, column=0, sticky='w', pady=5)
                entry = ttk.Entry(axes, textvariable=variable, width=12); entry.grid(row=row, column=1, sticky='ew')
                entry.bind('<Return>', lambda _: self.draw_wave())
            ttk.Button(axes, text='应用纵轴', command=self.draw_wave).grid(row=4, column=0, columnspan=2, sticky='ew', pady=5)
            ttk.Button(axes, text='恢复跟随 / 自动纵轴', command=self.live_plot).grid(row=5, column=0, columnspan=2, sticky='ew', pady=5)
            ttk.Button(axes, text='打开频域视图', command=self.show_spectrum).grid(row=6, column=0, columnspan=2, sticky='ew', pady=5)
            ttk.Label(axes, textvariable=self.plot_measure_var, wraplength=275).grid(row=7, column=0, columnspan=2, sticky='ew', pady=8)
            ttk.Separator(axes).grid(row=8, column=0, columnspan=2, sticky='ew', pady=8)
            ttk.Label(axes, text='阈值触发变量').grid(row=9, column=0, columnspan=2, sticky='w')
            self.trigger_combo = ttk.Combobox(axes, textvariable=self.trigger_expression, width=22)
            self.trigger_combo.grid(row=10, column=0, columnspan=2, sticky='ew', pady=5)
            for row, (label, variable) in enumerate((('阈值', self.trigger_level), ('触发后秒数', self.trigger_post)), 11):
                ttk.Label(axes, text=label).grid(row=row, column=0, sticky='w', pady=4)
                ttk.Entry(axes, textvariable=variable, width=10).grid(row=row, column=1, sticky='ew')
            ttk.Combobox(axes, textvariable=self.trigger_edge, values=('上升沿', '下降沿'), state='readonly', width=12).grid(row=13, column=0, columnspan=2, sticky='ew', pady=4)
            ttk.Button(axes, text='等待触发', command=self.arm_plot_trigger).grid(row=14, column=0, sticky='ew', pady=5)
            ttk.Button(axes, text='取消触发', command=lambda: self.worker.submit('cancel_trigger')).grid(row=14, column=1, sticky='ew', pady=5)
            ttk.Label(axes, text='跨越阈值后继续采集指定时长并停止；触发前数据保留在内存窗或磁盘会话中。', wraplength=275, style='Muted.TLabel').grid(row=15, column=0, columnspan=2, sticky='ew')
            ttk.Label(sessions, textvariable=self.recording_var, wraplength=275).grid(row=0, column=0, columnspan=2, sticky='ew', pady=6)
            ttk.Button(sessions, text='开始持续记录…', command=self.start_disk_recording).grid(row=1, column=0, columnspan=2, sticky='ew', pady=4)
            ttk.Button(sessions, text='停止并保存记录', command=lambda: self.worker.submit('stop_recording')).grid(row=2, column=0, columnspan=2, sticky='ew', pady=4)
            ttk.Label(sessions, text='波形缓存帧数').grid(row=3, column=0, sticky='w', pady=8)
            ttk.Entry(sessions, textvariable=self.buffer_frames, width=10).grid(row=3, column=1, sticky='ew')
            ttk.Button(sessions, text='应用缓存容量', command=self.resize_wave_buffer).grid(row=4, column=0, columnspan=2, sticky='ew')
            ttk.Separator(sessions).grid(row=5, column=0, columnspan=2, sticky='ew', pady=12)
            ttk.Button(sessions, text='打开会话 / CSV 回放…', command=self.open_replay).grid(row=6, column=0, columnspan=2, sticky='ew', pady=4)
            self.replay_scale = ttk.Scale(sessions, variable=self.replay_position, command=self.seek_replay)
            self.replay_scale.grid(row=7, column=0, columnspan=2, sticky='ew', pady=8)
            ttk.Button(sessions, text='播放 / 暂停', command=self.toggle_replay).grid(row=8, column=0, sticky='ew')
            ttk.Combobox(sessions, textvariable=self.replay_speed, values=('.25', '.5', '1', '2', '4', '10'), width=7).grid(row=8, column=1, sticky='ew')
            ttk.Button(sessions, text='导出完整会话 CSV…', command=self.export_session).grid(row=9, column=0, columnspan=2, sticky='ew', pady=6)
            ttk.Button(sessions, text='退出回放', command=self.close_replay).grid(row=10, column=0, columnspan=2, sticky='ew')
            ttk.Label(sessions, text='持续记录直接写入磁盘，覆盖全部采集帧；缓存容量仅影响实时窗口。', wraplength=275, style='Muted.TLabel').grid(row=11, column=0, columnspan=2, sticky='ew', pady=10)
        self.trigger_combo['values'] = [node.expression for node in self.watch]
        self.show_config('analysis')

    def arm_plot_trigger(self):
        if self.replay_reader: return
        try:
            expression = self.trigger_expression.get()
            level, post, frequency = float(self.trigger_level.get()), float(self.trigger_post.get()), float(self.hz_var.get())
            if expression not in {node.expression for node in self.watch}:
                self.status_var.set('请选择观测表中的触发变量'); return
            if not all(math.isfinite(value) for value in (level, post, frequency)) or post < 0 or not 1 <= frequency <= 2000:
                raise ValueError()
            self.worker.submit('arm_trigger', expression, level,
                               'rising' if self.trigger_edge.get() == '上升沿' else 'falling', post)
            if not self.sampling:
                self.worker.submit('start_sampling', frequency)
        except ValueError: self.status_var.set('请输入有效阈值和时长')

    def resize_wave_buffer(self):
        try:
            count = int(self.buffer_frames.get())
            if not 1000 <= count <= 2000000: raise ValueError()
            self.wave = deque(self.wave, maxlen=count)
            self.status_var.set(f'波形缓存已设为{count}帧，磁盘记录保留全部帧')
        except ValueError: self.status_var.set('缓存帧数范围为1000～2000000')

    def start_disk_recording(self):
        if self.replay_reader: self.status_var.set('请先退出回放'); return
        path = filedialog.asksaveasfilename(defaultextension='.cvsession', filetypes=[('ChipView会话', '*.cvsession')])
        if path: self.worker.submit('start_recording', path)

    def open_replay(self):
        if self.block_reconfigure(): return
        if self.flashing or self._replay_loading: return
        if self.sampling or self.worker.recorder:
            self.status_var.set('请先停止采样和记录，再打开回放'); return
        path = filedialog.askopenfilename(filetypes=[('会话 / CSV', '*.cvsession *.csv'), ('全部文件', '*.*')])
        if not path: return
        if Path(path).suffix.lower() == '.csv':
            destination = filedialog.asksaveasfilename(defaultextension='.cvsession', title='将CSV转换为磁盘会话')
            if not destination: return
            self._replay_loading = True
            def convert():
                writer = None
                try:
                    writer = SessionWriter(destination)
                    with open(path, newline='', encoding='utf-8-sig') as stream:
                        reader = csv.DictReader(stream)
                        if not reader.fieldnames or 'time_s' not in reader.fieldnames: raise ValueError('CSV须包含time_s列')
                        previous = -math.inf
                        for row in reader:
                            timestamp = float(row['time_s'])
                            if not math.isfinite(timestamp) or timestamp < previous: raise ValueError('CSV时间戳须有限且递增')
                            previous = timestamp
                            writer.append(timestamp, {key: float(value) if value else math.nan for key, value in row.items() if key != 'time_s'})
                    writer.close(); writer = None
                    self.events.put(('replay_open', destination))
                except Exception as exc:
                    if writer: writer.close()
                    self.events.put(('replay_error', str(exc)))
            threading.Thread(target=convert, daemon=True).start()
        else: self.load_replay(path)

    def load_replay(self, path):
        reader = SessionReader(path)
        if self.replay_reader: self.close_replay()
        self._live_math, self.math_channels = self.math_channels, {}
        self._live_watch = (list(self.watch), list(self.watch_roots), dict(self.wave_colors), self.symbols,
                            dict(self.last_values), set(self.plot_hidden))
        self._clear_watch()
        variables = reader.metadata.get('variables', {})
        if not variables:
            first = next(reader.window(reader.begin, reader.end), (0, {}))[1]
            variables = {name: {'address': 0, 'type': {'name': 'double', 'size': 8, 'kind': 'float'}} for name in first}
        nodes = []
        for name, info in variables.items():
            kind = TypeInfo(**info['type'])
            kind.enums = {int(key): value for key, value in kind.enums.items()}
            nodes.append(Variable(name, info['address'], kind, info.get('bit_size', 0), info.get('bit_shift', 0)))
        self.last_values.clear()
        self._add_watch(nodes[:MAX_WATCH], sync_worker=False)
        self.replay_reader = reader
        self.plot_end = None
        self.replay_position.set(min(reader.end, reader.begin + self._wave_seconds()))
        self._set_wave_visible(True, nodes[:4])
        self.show_workspace('monitor')
        self.show_analysis()
        self.replay_scale.configure(from_=reader.begin, to=max(reader.end, reader.begin + .001))
        self.status_var.set(f'已打开回放：{reader.count}帧 · {reader.end-reader.begin:.3f}s')
        self.draw_wave()

    def seek_replay(self, value=None):
        if self.replay_reader:
            self.plot_end = None
            self._spectrum_epoch += 1
            self.draw_wave()

    def toggle_replay(self):
        if not self.replay_reader: return
        self.replay_playing = not self.replay_playing
        if self.replay_playing:
            self._replay_tick_time = time.monotonic()
            self._replay_tick()

    def _replay_tick(self):
        if not self.replay_playing or not self.replay_reader: return
        now = time.monotonic()
        try: speed = max(.05, min(100, float(self.replay_speed.get())))
        except ValueError: speed = 1
        position = min(self.replay_reader.end, self.replay_position.get() + (now - self._replay_tick_time) * speed)
        self._replay_tick_time = now
        self.replay_position.set(position)
        self.draw_wave()
        if position >= self.replay_reader.end: self.replay_playing = False
        else: self.after(50, self._replay_tick)

    def close_replay(self):
        self.replay_playing = False
        if not self.replay_reader: return
        self.replay_reader.close(); self.replay_reader = None
        self._clear_watch()
        (self.watch, self.watch_roots, self.wave_colors, self.symbols,
         self.last_values, self.plot_hidden) = self._live_watch
        self.math_channels = self._live_math
        self._rebuild_watch_tree()
        self.plot_end = None
        self.status_var.set('已退出回放')

    def export_session(self):
        if not self.replay_reader: self.status_var.set('请先打开需要导出的会话'); return
        path = filedialog.asksaveasfilename(defaultextension='.csv')
        if not path: return
        source = self.replay_reader.path
        if Path(path).resolve() == Path(source).resolve():
            self.status_var.set('请选择独立的CSV输出路径')
            return
        def export():
            reader = None
            try:
                reader = SessionReader(source)
                names = list(reader.metadata.get('variables', {}))
                if not names: names = list(next(reader.window(reader.begin, reader.end))[1])
                with open(path, 'w', newline='', encoding='utf-8-sig') as stream:
                    writer = csv.writer(stream); writer.writerow(['time_s'] + names)
                    for timestamp, values in reader.window(reader.begin, reader.end):
                        writer.writerow([timestamp] + [values.get(name, '') for name in names])
                self.events.put(('status', f'已完整导出{reader.count}帧'))
            except Exception as exc: self.events.put(('error', str(exc)))
            finally:
                if reader: reader.close()
        threading.Thread(target=export, daemon=True).start()

    def show_spectrum(self):
        nodes = self._selected_watch_leaves()
        if len(nodes) == 1:
            self.spectrum_channel_var.set(nodes[0].expression)
        self.show_workspace('monitor')
        self.set_wave_domain('频域')

    def set_wave_domain(self, domain):
        if domain not in ('时域', '频域'):
            raise ValueError('波形视图须为时域或频域')
        if self.wave_domain_var.get() != domain:
            self.wave_domain_var.set(domain)
            self._plot_drag = self._timeline_drag = None
            for canvas in (self.canvas, self.wave_canvas):
                if canvas is not None:
                    canvas._plot_pointer = canvas._spectrum_pointer = None
                    canvas.configure(cursor='')
        self.draw_wave()

    def refresh_spectrum(self, schedule=True):
        """限频计算画面所选变量的一路频谱。后台任务不访问 Tk 或探针。"""
        if self.wave_domain_var.get() != '频域':
            return
        channels = tuple(node.expression for node in self.watch if node.scalar)
        name = self.spectrum_channel_var.get()
        if name not in channels:
            name = next((channel for channel in channels
                         if channel in self.wave_colors and channel not in self.plot_hidden),
                        channels[0] if channels else '')
            if self.spectrum_channel_var.get() != name:
                self.spectrum_channel_var.set(name)
        for bar in (self.wave_toolbar, getattr(self, 'expanded_wave_toolbar', None)):
            if bar and getattr(bar, '_spectrum_channels', None) != channels:
                bar._spectrum_channels = channels
                bar.spectrum_channels.configure(values=channels, state='readonly' if channels else 'disabled')

        reader = self.replay_reader
        fft_size = self.spectrum_size_var.get()
        fft_size = int(fft_size) if fft_size in SPECTRUM_SIZES[1:] else None
        start, end = view_bounds(self)
        scope = (name, reader, self._spectrum_epoch, self.plot_end, self._wave_seconds(), fft_size)
        if self._spectrum_scope != scope:
            self._spectrum_scope = scope
            self._spectrum_key = None
            self._spectrum_due = 0
            self.spectrum_result = None
            self.spectrum_note = '正在计算频谱…'
        if not name or (not reader and not self.wave):
            self.spectrum_result = None
            self._spectrum_key = None
            self.spectrum_note = ('请先在右侧添加观测变量' if not name else '开始采样或打开回放后显示频谱')
            return
        if not schedule:
            return

        if reader:
            extent = (end,)
        else:
            oldest, latest = self.wave[0][0], self.wave[-1][0]
            extent = (min(end, latest), max(start, oldest),
                      self.total_sample_frames if latest <= end else None)
        key = scope, extent
        now = time.monotonic()
        if self._spectrum_work is not None or self._spectrum_key == key or now < self._spectrum_due:
            return

        # 取现有采样的尾段。短窗只扫描到左边界，避免为 FFT 复制整个波形缓存。
        limit = FFT_MAX
        path = reader.path if reader else None
        points = []
        if path is None:
            rows = ((t, row) for t, row in reversed(self.wave) if t <= end)
            for t, row in islice(rows, limit):
                if t < start:
                    break
                if (value := row.get(name)) is not None:
                    points.append((t, value))
            points.reverse()
        self._spectrum_key = self._spectrum_work = key
        self._spectrum_due = now + .25
        events = self.events

        def calculate():
            replay_values = None
            try:
                if path:
                    data, replay_values = session_spectrum_points(path, start, end, name, limit)
                else:
                    data = points
                result, note = spectrum(data, fft_size), ''
            except (ValueError, OSError) as exc:
                result, note = None, str(exc)
            except Exception:
                logging.exception('频谱计算失败')
                result, note = None, '频谱计算失败，详细信息已写入 debug.log'
            events.put(('spectrum_result', (key, result, note, replay_values)))

        threading.Thread(target=calculate, name='ChipView-FFT', daemon=True).start()

    def finish_spectrum(self, key, result, note, replay_values):
        if self._spectrum_work != key:
            return
        self._spectrum_work = None
        # 先同步当前选择。迟到的其他通道或回放文件结果直接丢弃。
        if self.wave_domain_var.get() != '频域':
            self._spectrum_key = None
            return
        self.refresh_spectrum(schedule=False)
        if key == self._spectrum_key:
            self.spectrum_result, self.spectrum_note = result, note
            if replay_values is not None:
                self.last_values = replay_values
                for node in self.watch:
                    if node.expression not in replay_values and self.watch_tree.exists(node.expression):
                        self.watch_tree.set(node.expression, 'value', '—')

    def show_debug(self):
        if 'debug' not in self.config_panels:
            body = self._create_config_panel('debug', '调试')
            controls = ttk.Frame(body); controls.pack(fill='x')
            for label, action in (('暂停', 'halt'), ('运行', 'resume'), ('复位', 'reset')):
                ttk.Button(controls, text=label, command=lambda a=action: self.control_cpu(a)).pack(side='left')
            ttk.Button(body, text='暂停后快照并恢复', command=lambda: self.worker.submit('debug_action', 'snapshot')).pack(fill='x', pady=5)
            ttk.Button(body, text='单步指令', command=lambda: self.worker.submit('debug_action', 'step')).pack(fill='x', pady=5)
            ttk.Label(body, text='寄存器、调用栈、任务和断点操作要求CPU已暂停。快照会暂停CPU，完成后恢复原运行状态。', wraplength=275).pack(fill='x', pady=8)
            self.debug_tab = ttk.Notebook(body); self.debug_tab.pack(fill='both', expand=True)
            self.debug_views = {}
            for title, action, columns in [('寄存器', 'registers', ('名称', '值')), ('调用栈', 'stack', ('层', 'PC', 'SP', '函数')),
                                            ('任务', 'tasks', ('TCB', '名称', '状态', 'SP')), ('断点', 'breakpoints', ('地址',))]:
                frame = ttk.Frame(self.debug_tab); self.debug_tab.add(frame, text=title)
                ttk.Button(frame, text='刷新', command=lambda a=action: self.worker.submit('debug_action', a)).pack(fill='x', pady=5)
                if action == 'breakpoints':
                    self.breakpoint_var = tk.StringVar(value='0x08000000')
                    ttk.Entry(frame, textvariable=self.breakpoint_var).pack(fill='x', pady=4)
                    ttk.Button(frame, text='添加硬件断点', command=lambda: self.worker.submit('debug_action', 'set_breakpoint', self.breakpoint_var.get())).pack(fill='x')
                    ttk.Button(frame, text='移除选中断点', command=self.remove_debug_breakpoint).pack(fill='x', pady=4)
                tree = ttk.Treeview(frame, columns=columns, show='headings', height=10)
                for column in columns:
                    tree.heading(column, text=column); tree.column(column, width=95, minwidth=60)
                scroll = ttk.Scrollbar(frame, orient='horizontal', command=tree.xview)
                scroll.pack(side='bottom', fill='x'); tree.configure(xscrollcommand=scroll.set)
                tree.pack(fill='both', expand=True)
                self.debug_views[action] = tree
        if hasattr(self, 'memory_view'):
            self.show_workspace('memory')
        self.show_config('debug')

    def _build_memory_view(self, notebook):
        frame = ttk.Frame(notebook, padding=6)
        notebook.add(frame, text='内存')
        frame.rowconfigure(3, weight=1)
        frame.columnconfigure(0, weight=1)
        self.memory_regions = []
        self.memory_previous = {}
        self.memory_address_var = tk.StringVar(value='0x20000000')
        self.memory_length_var = tk.StringVar(value='256')
        self.memory_offset_var = tk.StringVar(value='0')
        self.memory_byte_var = tk.StringVar(value='0x00')
        self.memory_state_var = tk.StringVar(value='选择内存区域并读取')
        region_row = ttk.Frame(frame)
        region_row.grid(row=0, column=0, sticky='ew')
        region_row.columnconfigure(0, weight=1)
        self.memory_region_combo = ttk.Combobox(region_row, state='readonly')
        self.memory_region_combo.grid(row=0, column=0, sticky='ew')
        self.memory_region_combo.bind('<<ComboboxSelected>>', self._select_memory_region)
        ttk.Button(region_row, text='刷新区域', command=self.refresh_memory_regions).grid(row=0, column=1, padx=(5, 0))

        controls = ttk.Frame(frame)
        controls.grid(row=1, column=0, sticky='ew', pady=5)
        ttk.Label(controls, text='地址').grid(row=0, column=0, padx=(0, 4))
        ttk.Entry(controls, textvariable=self.memory_address_var, width=12).grid(row=0, column=1, sticky='ew')
        ttk.Combobox(controls, textvariable=self.memory_length_var, values=('256', '512', '1024', '2048', '4096'),
                     state='readonly', width=6).grid(row=0, column=2, padx=4)
        ttk.Button(controls, text='读取', style='Accent.TButton', command=self.read_memory_page).grid(row=0, column=3, padx=(3, 0))
        controls.columnconfigure(1, weight=1)

        navigation = ttk.Frame(frame)
        navigation.grid(row=2, column=0, sticky='ew', pady=(0, 5))
        ttk.Button(navigation, text='上一页', command=lambda: self.read_memory_page(-1)).pack(side='left')
        ttk.Button(navigation, text='下一页', command=lambda: self.read_memory_page(1)).pack(side='left', padx=4)
        ttk.Button(navigation, text='转到选中变量', command=self.read_selected_watch_memory).pack(side='left')

        table = ttk.Frame(frame)
        table.grid(row=3, column=0, sticky='nsew')
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.memory_tree = ttk.Treeview(table, columns=('address', 'hex', 'ascii'), show='headings',
                                        height=12, style='Memory.Treeview')
        self.memory_tree.heading('address', text='地址')
        self.memory_tree.heading('hex', text='字节')
        self.memory_tree.heading('ascii', text='ASCII')
        self.memory_tree.column('address', width=100, minwidth=95, stretch=False, anchor='e')
        self.memory_tree.column('hex', width=390, minwidth=280, stretch=False, anchor='w')
        self.memory_tree.column('ascii', width=150, minwidth=100, stretch=False, anchor='w')
        self.memory_tree.grid(row=0, column=0, sticky='nsew')
        self._apply_memory_theme()
        ybar = ttk.Scrollbar(table, orient='vertical', command=self.memory_tree.yview)
        ybar.grid(row=0, column=1, sticky='ns')
        xbar = ttk.Scrollbar(table, orient='horizontal', command=self.memory_tree.xview)
        xbar.grid(row=1, column=0, sticky='ew')
        self.memory_tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.memory_tree.bind('<Double-1>', self._select_memory_byte)
        self.memory_tree.bind('<Control-c>', self.copy_memory_row)

        edit = ttk.Frame(frame)
        edit.grid(row=4, column=0, sticky='ew', pady=(5, 0))
        ttk.Label(edit, text='偏移').pack(side='left')
        ttk.Combobox(edit, textvariable=self.memory_offset_var, values=tuple(str(i) for i in range(16)),
                     state='readonly', width=4).pack(side='left', padx=4)
        ttk.Label(edit, text='字节值').pack(side='left', padx=(4, 0))
        ttk.Entry(edit, textvariable=self.memory_byte_var, width=8).pack(side='left', padx=4)
        ttk.Button(edit, text='写入选中字节', command=self.write_selected_memory_byte).pack(side='left', padx=4)
        ttk.Button(edit, text='保存BIN', command=self.save_memory_dump).pack(side='left', padx=4)
        ttk.Label(frame, textvariable=self.memory_state_var, style='Muted.TLabel').grid(
            row=5, column=0, sticky='ew', pady=(4, 0))

    def refresh_memory_regions(self):
        if not self.connected:
            self.memory_state_var.set('请先连接目标芯片')
            return
        self.worker.submit('debug_action', 'memory_regions')
        self.memory_state_var.set('正在读取目标内存映射')

    def _select_memory_region(self, event=None):
        index = self.memory_region_combo.current()
        if 0 <= index < len(self.memory_regions):
            region = self.memory_regions[index]
            self.memory_address_var.set(f"0x{region['start']:08X}")

    def read_memory_page(self, direction=0):
        if not self.connected:
            self.memory_state_var.set('请先连接目标芯片')
            return
        try:
            address = int(self.memory_address_var.get().strip(), 0)
            length = int(self.memory_length_var.get())
            if direction:
                address += direction * length
                if not 0 <= address <= 0xFFFFFFFF:
                    raise ValueError()
                self.memory_address_var.set(f'0x{address:08X}')
        except ValueError:
            self.memory_state_var.set('地址或长度无效')
            return
        self.worker.submit('debug_action', 'memory_read', f'0x{address:08X}', length)
        self.memory_state_var.set('正在读取内存')

    def read_selected_watch_memory(self):
        if hasattr(self, 'memory_view'):
            nodes = self._selected_watch_leaves()
            if len(nodes) != 1:
                self.memory_view.status.set('璇峰湪瑙傛祴琛ㄩ€夋嫨涓€涓垚鍛?')
                return
            self.show_workspace('memory')
            self.memory_view.address.set(f'0x{nodes[0].address:08X}')
            self.memory_view.read()
            return
        nodes = self._selected_watch_leaves()
        if len(nodes) != 1:
            self.memory_state_var.set('请在观测表选择一个成员')
            return
        self.memory_address_var.set(f'0x{nodes[0].address:08X}')
        self.read_memory_page()

    def _select_memory_byte(self, event):
        tree = event.widget
        item = tree.identify_row(event.y)
        column = tree.identify_column(event.x)
        if not item:
            return
        tree.selection_set(item)
        offset = 0
        if column == '#2':
            box = tree.bbox(item, 'hex')
            if box:
                cell_width = max(1, self.tk.call('font', 'measure', ('Consolas', 9), '00 '))
                offset = min(15, max(0, int((event.x - box[0]) / cell_width)))
        self.memory_offset_var.set(str(offset))
        value = self.memory_bytes.get(int(item, 16) + offset)
        if value is not None:
            self.memory_byte_var.set(f'0x{value:02X}')

    def write_selected_memory_byte(self):
        selected = self.memory_tree.selection()
        if not selected:
            self.memory_state_var.set('请先选择一行内存数据')
            return
        try:
            offset = int(self.memory_offset_var.get())
            value = int(self.memory_byte_var.get().strip(), 0)
            address = int(selected[0], 16) + offset
            if not 0 <= value <= 0xFF or address not in self.memory_bytes:
                raise ValueError()
        except ValueError:
            self.memory_state_var.set('偏移或字节值无效，请输入0～255范围内的数值')
            return
        self.worker.submit('debug_action', 'memory_write', f'0x{address:08X}', f'{value:02x}')
        self.memory_state_var.set(f'正在写入 0x{address:08X}，操作要求CPU暂停')

    def copy_memory_row(self, event=None):
        selected = self.memory_tree.selection()
        if not selected:
            return 'break'
        values = self.memory_tree.item(selected[0], 'values')
        self.clipboard_clear()
        self.clipboard_append(f'{values[0]}  {values[1]}  {values[2]}')
        self.memory_state_var.set(f'已复制 {values[0]} 这一行')
        return 'break'

    def save_memory_dump(self):
        if not getattr(self, 'memory_bytes', None):
            self.memory_state_var.set('请先读取内存')
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension='.bin',
                                            filetypes=[('二进制内存转储', '*.bin')])
        if not path:
            return
        start = min(self.memory_bytes)
        end = max(self.memory_bytes) + 1
        try:
            Path(path).write_bytes(bytes(self.memory_bytes[address] for address in range(start, end)))
        except OSError as exc:
            self.memory_state_var.set(f'保存失败：{exc}')
        else:
            self.memory_state_var.set(f'已保存 {end-start}字节至 {path}')

    def remove_debug_breakpoint(self):
        tree = self.debug_views['breakpoints']
        for item in tree.selection(): self.worker.submit('debug_action', 'remove_breakpoint', tree.item(item, 'values')[0])

    def edit_watch_value(self, node=None):
        if self.replay_reader: return
        if node is None:
            nodes = self._selected_watch_leaves()
            if len(nodes) != 1: self.status_var.set('请选择一个标量成员'); return
            node = nodes[0]
        if not node.scalar: return
        current = self.watch_tree.set(node.expression, 'value')
        text = simpledialog.askstring('修改变量', f'{node.expression}\n地址 0x{node.address:08X}\nCPU须已暂停，整数支持0x前缀：',
                                      initialvalue=current if current != '—' else '', parent=self)
        if text is not None: self.worker.submit('debug_action', 'write', node, text)

    def _begin_inline_watch_edit(self, node):
        if self.replay_reader or self.flashing: return
        self._cancel_inline_watch_edit()
        box = self.watch_tree.bbox(node.expression, 'value')
        if not box: return
        x, y, width, height = box
        self._inline_watch_node = node
        self._inline_watch_value = tk.StringVar(value=self.watch_tree.set(node.expression, 'value'))
        self._inline_watch_entry = ttk.Entry(self.watch_tree, textvariable=self._inline_watch_value)
        self._inline_watch_entry.place(x=x, y=y, width=width, height=height)
        self._inline_watch_entry.bind('<Return>', self._commit_inline_watch_edit)
        self._inline_watch_entry.bind('<Escape>', self._cancel_inline_watch_edit)
        self._inline_watch_entry.bind('<FocusOut>', self._commit_inline_watch_edit)
        self._inline_watch_entry.focus_set()
        self._inline_watch_entry.selection_range(0, 'end')

    def _position_inline_edit(self):
        entry = getattr(self, '_inline_watch_entry', None)
        node = getattr(self, '_inline_watch_node', None)
        if entry is None or node is None or not entry.winfo_exists(): return
        box = self.watch_tree.bbox(node.expression, 'value')
        if box:
            entry.place(x=box[0], y=box[1], width=box[2], height=box[3])
        else:
            self._cancel_inline_watch_edit()

    def _commit_inline_watch_edit(self, event=None):
        entry = getattr(self, '_inline_watch_entry', None)
        node = getattr(self, '_inline_watch_node', None)
        if entry is None or node is None: return 'break'
        value = self._inline_watch_value.get().strip()
        entry.destroy()
        self._inline_watch_entry = self._inline_watch_node = self._inline_watch_value = None
        if value:
            self.status_var.set(f'正在写入 {node.expression}')
            self.worker.submit('debug_action', 'write_ui', node, value)
        return 'break'

    def _cancel_inline_watch_edit(self, event=None):
        entry = getattr(self, '_inline_watch_entry', None)
        if entry is not None:
            entry.destroy()
        self._inline_watch_entry = self._inline_watch_node = self._inline_watch_value = None
        return 'break'

    def workbench_event(self, kind, payload):
        if kind == 'recording': self.recording_var.set('正在记录：' + payload if payload else '记录已停止并保存')
        elif kind == 'triggered':
            self.plot_end = None
            self.status_var.set(f'阈值触发完成 · 触发时刻 {payload-(self.origin or 0):.6g}s')
        elif kind == 'replay_open':
            self._replay_loading = False
            try: self.load_replay(payload)
            except Exception as exc: self.status_var.set(str(exc))
        elif kind == 'replay_error': self._replay_loading = False; self.status_var.set(payload)
        elif kind == 'spectrum_result': self.finish_spectrum(*payload)
        elif kind == 'debug_result':
            action, result = payload
            if action in ('memory_regions', 'memory_read', 'memory_write') and hasattr(self, 'memory_view'):
                self.memory_view.result(action, result)
            elif action in ('snapshot', 'write', 'write_live'): self.status_var.set(result['message'] if isinstance(result, dict) else result)
            elif action == 'memory_regions':
                self.memory_regions = result['regions']
                labels = [f"{item['kind']} 0x{item['start']:08X}–0x{item['end']:08X} · {item['name']}"
                          for item in self.memory_regions]
                self.memory_region_combo['values'] = labels
                if labels:
                    self.memory_region_combo.current(0)
                    self._select_memory_region()
                    self.after_idle(self.read_memory_page)
                self.memory_state_var.set(f"{len(labels)}个区域 · CPU {result['state']}")
            elif action == 'memory_read':
                data = bytes.fromhex(result['data'])
                start = result['address']
                previous = self.memory_previous
                self.memory_bytes = {start + index: value for index, value in enumerate(data)}
                changed = {address for address, value in self.memory_bytes.items()
                           if previous.get(address, value) != value}
                self.memory_tree.delete(*self.memory_tree.get_children())
                for offset in range(0, len(data), 16):
                    chunk = data[offset:offset + 16]
                    address = start + offset
                    hex_text = ' '.join(f'{value:02X}' for value in chunk)
                    ascii_text = ''.join(chr(value) if 32 <= value < 127 else '·' for value in chunk)
                    tags = ('changed',) if any(address + index in changed for index in range(len(chunk))) else ()
                    self.memory_tree.insert('', 'end', iid=f'{address:08X}',
                                            values=(f'0x{address:08X}', hex_text, ascii_text), tags=tags)
                self.memory_previous.update(self.memory_bytes)
                self.memory_state_var.set(
                    f"{result['region']['kind']} · CPU {result['state']} · {len(data)}字节 · {len(changed)}字节变化 · 双击字节可编辑")
            elif action == 'memory_write':
                self.memory_state_var.set(f"已写入并校验 0x{result['address']:08X} · {result['bytes_written']}字节")
                self.read_memory_page()
            elif action in ('set_breakpoint', 'remove_breakpoint'): self.worker.submit('debug_action', 'breakpoints')
            elif hasattr(self, 'debug_views') and action in self.debug_views:
                tree = self.debug_views[action]; tree.delete(*tree.get_children())
                if action == 'registers': rows = result.items()
                elif action == 'stack': rows = [(x['level'], x['pc'], x['sp'], x['function']) for x in result['frames']]
                elif action == 'tasks': rows = [(x['id'], x['name'], x['state'], x['sp']) for x in result['tasks']]
                else: rows = [(address,) for address in result]
                for row in rows: tree.insert('', 'end', values=row)
                self.status_var.set(result.get('note', '调试数据已刷新') if isinstance(result, dict) else '调试数据已刷新')
