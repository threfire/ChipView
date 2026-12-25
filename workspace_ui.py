"""工作台导航、欢迎页动效、工程会话与状态历史。"""
from collections import deque
import json
import math
from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk, filedialog
from PIL import Image, ImageTk
from runtime_services import DeviceState


class FlowLogo(ttk.Label):
    """保留原图透明度，沿波形从左至右扫过一束高光。"""
    def __init__(self, parent):
        super().__init__(parent, cursor='hand2', takefocus=True, style='Welcome.TLabel')
        with Image.open(Path(__file__).parent/'assets/chipview.png') as source:
            src = source.convert('RGBA')
            self.base = src.crop(src.getbbox()).resize((172, 108), Image.Resampling.LANCZOS)
        self.light = Image.new('RGBA', self.base.size, (178, 255, 247, 255))
        self.light.putalpha(self.base.getchannel('A'))
        self.timer = None
        self.paused = False
        self.bind('<Map>', self.play)
        self.bind('<Unmap>', self.stop)
        self.bind('<Button-1>', self.toggle)
        self.bind('<space>', self.toggle)
        self.bind('<Return>', self.toggle)
        self.paint(0)

    def paint(self, phase):
        center = int(phase*260)-38
        strip = Image.new('L', (172, 1))
        strip.putdata([round(239*math.exp(-((x-center)/(29 if x<center else 10))**2)) for x in range(172)])
        frame = Image.composite(self.light, self.base, strip.resize(self.base.size))
        self.frame = ImageTk.PhotoImage(frame, master=self)
        self.configure(image=self.frame)

    def stop(self, event=None):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

    def play(self, event=None):
        self.stop()
        if not self.paused and self.winfo_ismapped():
            self.paint((time.monotonic()/2.35) % 1)
            self.timer = self.after(33, self.play)

    def toggle(self, event=None):
        self.paused = not self.paused
        self.play()


class WorkspaceUI:
    def init_shell(self, path, persistent):
        self.history = deque(maxlen=250)
        self.extra_tools = {}
        self.demo = self.demo_pending = False
        self.math_channels = {}
        self.markers = deque(maxlen=100)
        self.reference = {}
        self._profiles_path = path if persistent else None
        self.profiles = {}
        self._profile_key = None
        self._last_state = None
        if persistent:
            try:
                data = json.loads(path.read_text(encoding='utf8'))
                if isinstance(data, dict):
                    self.profiles = {k:v for k,v in data.items() if isinstance(v,dict)}
            except (OSError, ValueError):
                pass
        self.status_var.trace_add('write', self.track_message)

    def track_message(self, *_):
        text = self.status_var.get().strip()
        if text and (not self.history or text != self.history[0][1]):
            self.history.appendleft((time.strftime('%H:%M:%S'), text))

    def build_welcome(self):
        welcome = ttk.Frame(self.welcome_page)
        welcome.place(relx=.5, rely=.49, anchor='center')
        self.flow_logo = FlowLogo(welcome)
        self.flow_logo.pack(pady=(0, 8))
        self._bind_sidebar_tooltip(self.flow_logo, '点击暂停或继续波形')
        ttk.Label(welcome, text='ChipView', style='Welcome.TLabel', font=('Segoe UI', 28, 'bold')).pack()
        ttk.Label(welcome, text='嵌入式调试与信号分析', style='WelcomeMuted.TLabel').pack(pady=(0,18))
        actions = ttk.Frame(welcome)
        actions.pack()
        for i, (name, fn) in enumerate([('打开工程', self.open_project), ('打开源文件', self.open_editor_file),
                                        ('开始监视', lambda:self.show_workspace('monitor')), ('模拟设备', self.toggle_demo)]):
            ttk.Button(actions, text=name, style='Accent.TButton' if not i else 'TButton',
                       command=fn).pack(side='left', padx=4)
        self.recent_box = ttk.Frame(welcome)
        self.recent_box.pack(fill='x', pady=(18,6))
        self.refresh_recent()
        ttk.Button(welcome, text='搜索命令、文件和变量     Ctrl + Shift + P',
                   command=self.command_palette).pack(fill='x', padx=4)

    def refresh_recent(self):
        for child in self.recent_box.winfo_children():
            child.destroy()
        if self.profiles:
            ttk.Separator(self.recent_box).pack(fill='x')
            ttk.Label(self.recent_box, text='最近工程', style='WelcomeMuted.TLabel').pack(anchor='w', pady=6)
            for path, cfg in list(self.profiles.items())[:3]:
                line = ttk.Frame(self.recent_box)
                line.pack(fill='x')
                ttk.Button(line, text=Path(path).name, command=lambda p=path:self.open_recent(p)).pack(side='left')
                ttk.Label(line, text=path if len(path)<42 else '…'+path[-40:], style='WelcomeMuted.TLabel').pack(side='right')

    def open_recent(self, path):
        cfg = self.profiles.get(path, {})
        self._open_project_path(path, cfg.get('index',0) if isinstance(cfg.get('index'),int) else 0)

    def remember_project(self):
        if not self._profile_key or self.demo or self.demo_pending or self.replay_reader:
            return
        path, index = self._profile_key
        cfg = dict(self.profiles.get(path, {}))
        cfg['index'] = index
        cfg['clock'] = self.clock_var.get()
        cfg['probe'] = self.probe_var.get()
        cfg['hz'] = self.hz_var.get()
        cfg['seconds'] = self.seconds_var.get()
        cfg['axis'] = self.axis_mode.get()
        cfg['roots'] = [n.expression for n in self.watch_roots if not n.expression.startswith('0x')]
        cfg['active'] = self.active_workspace
        cfg['left'] = self.active_panel
        cfg['rightVisible'] = self.right_sidebar_visible
        cfg['hidden'] = sorted(self.plot_hidden)
        cfg['trigger'] = [v.get() for v in (self.trigger_expression,self.trigger_level,self.trigger_edge,self.trigger_post)]
        cfg['right'] = self.right_mode.get()
        cfg['tabs'] = [t for t in self.workspace_tab_order if t in ('monitor','memory','wheel_prbs')]
        for side, widget in [('leftWidth',self.dock), ('rightWidth',self.right_dock)]:
            if widget.winfo_ismapped():
                cfg[side] = widget.winfo_width()
        if self.symbols:
            cfg['watch'] = [n.expression for n in self.watch if not n.expression.startswith('0x')]
            cfg['colors'] = dict(self.wave_colors)
        self.profiles.pop(path, None)
        self.profiles = dict([(path,cfg), *list(self.profiles.items())[:9]])
        if self._profiles_path:
            try:
                dest = self._profiles_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_suffix('.tmp')
                tmp.write_text(json.dumps(self.profiles, ensure_ascii=False, indent=2), encoding='utf8')
                tmp.replace(dest)
            except OSError as exc:
                self.status_var.set(f'工程状态保存失败：{exc}')
        self.refresh_recent()

    def restore_project(self, index):
        path = str(self.project_root)
        self._profile_key = (path,index)
        cfg = self.profiles.get(path, {})
        if cfg.get('index') == index:
            from advanced_plot import AXIS_MODES
            if cfg.get('axis') in AXIS_MODES:
                self.axis_mode.set(cfg['axis'])
            for key, var, low, high in [('clock',self.clock_var,10,20000), ('hz',self.hz_var,1,2000),
                                        ('seconds',self.seconds_var,.2,600)]:
                try:
                    if low <= float(cfg[key]) <= high:
                        var.set(cfg[key])
                except (KeyError, TypeError, ValueError):
                    pass
            if cfg.get('probe') in self.probes and not self.connected:
                self.probe_var.set(cfg['probe'])
            if self.symbols and isinstance(cfg.get('watch'),list):
                nodes = []
                for name in cfg['watch'][:256]:
                    try:
                        nodes.append(self.symbols.resolve(name))
                    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
                        continue
                if nodes:
                    self._add_watch(nodes)
                    roots = []
                    for name in cfg.get('roots',[]) if isinstance(cfg.get('roots'),list) else ():
                        try:
                            roots.append(self.symbols.resolve(name))
                        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                            continue
                    if roots and all(any(self._watch_contains(r.expression,n.expression) for r in roots) for n in nodes):
                        self.watch_roots = roots
                        self._rebuild_watch_tree()
                    colors = cfg.get('colors', {})
                    for node in nodes:
                        if isinstance(colors,dict) and node.expression in colors:
                            color = colors[node.expression]
                            try:
                                self.winfo_rgb(color)
                                self.wave_colors[node.expression] = color
                            except (tk.TclError, TypeError):
                                continue
                    self._style_watch_rows()
            for key, panel in [('leftWidth', self.dock), ('rightWidth',self.right_dock)]:
                if isinstance(cfg.get(key),int):
                    panel.configure(width=min(550,max(175,cfg[key])))
            if isinstance(cfg.get('tabs'),list):
                for name in cfg['tabs']:
                    if name in ('monitor','memory','wheel_prbs'):
                        self.show_workspace(name)
            if cfg.get('active') in ('monitor','memory','wheel_prbs'):
                self.show_workspace(cfg['active'])
            if cfg.get('left') in ('connection','explorer','variables','flash'):
                self.show_config(cfg['left'])
            elif cfg.get('left','') is None:
                self.hide_config()
            if isinstance(cfg.get('rightVisible'),bool) and cfg['rightVisible'] != self.right_sidebar_visible:
                self.toggle_right_sidebar()
            if isinstance(cfg.get('trigger'),list):
                for v,x in zip((self.trigger_expression,self.trigger_level,self.trigger_edge,self.trigger_post),cfg['trigger']):
                    v.set(x)
            if isinstance(cfg.get('hidden'),list):
                self.plot_hidden.update(k for k in self.wave_colors if k in cfg['hidden'])
            if cfg.get('right') in ('monitor','compile','download','debug'):
                self._set_right_panel(cfg['right'])
        self.remember_project()

    def register_tool(self, label, action):
        """为内置扩展同时注册工具菜单和命令面板入口。"""
        if not label.strip() or not callable(action) or label in self.builtin_tools():
            raise ValueError('工具名称重复或回调无效')
        menu = self.menus['工具']
        menu.add_command(label=label, command=action)
        self.extra_tools[label] = action

    def builtin_tools(self):
        return {'轮式底盘 PRBS 辨识':lambda:self.show_workspace('wheel_prbs'),
                '波形测量与计算通道':self.wave_math, '波形分析与记录…':self.show_analysis,
                '调试面板…':self.show_debug, 'Agent 活动与权限':self.show_agent,
                '标记当前时间':self.mark_wave, '冻结或清除参考波形':self.wave_reference,
                '保存时域绘图区 PNG':self.save_wave_image,
                '通知历史':self.show_history, '进入或退出模拟设备':self.toggle_demo,
                '模拟电机反馈故障 / 恢复':self.toggle_demo_fault, **self.extra_tools}

    def command_palette(self, event=None):
        commands = {**self.builtin_tools(), '打开工程':self.open_project, '打开源文件':self.open_editor_file,
                    '加载 AXF / ELF':self.load_symbols, '连接设置':lambda:self.show_config('connection'),
                    '监视波形':lambda:self.show_workspace('monitor'), '内存查看':lambda:self.show_workspace('memory'),
                    '放大波形窗口':self.open_wave_window, '历史回放':self.open_replay,
                    '选择观测变量':lambda:self.show_config('variables'), '返回欢迎页':self.show_welcome,
                    '保存观测配置':self.save_config, '载入观测配置':self.load_config,
                    '个性化':self.show_appearance, '核验固件':self.check_symbols}
        commands.update({'切换布局  '+mode:lambda m=mode:self.layout_preset(m)
                         for mode in ('编程','调试','调参','辨识','分析')})
        commands.update({'最近工程  '+p:lambda p=p:self.open_recent(p) for p in self.profiles})
        for path in self._editor_documents:
            commands['文件  '+str(path)] = lambda p=path:self._open_editor_path(p)
        win = tk.Toplevel(self)
        win.title('命令面板')
        win.transient(self)
        self._center_window(win, 590, 400)
        query = tk.StringVar()
        entry = ttk.Entry(win, textvariable=query, font=('Microsoft YaHei UI',11))
        entry.pack(fill='x', padx=12, pady=12, ipady=5)
        listing = tk.Listbox(win, background=self.palette['panel'], foreground=self.palette['text'],
                             selectbackground=self.palette['selection'], selectforeground=self.palette['text'],
                             relief='flat', borderwidth=0, activestyle='none', font=('Microsoft YaHei UI',10))
        listing.pack(fill='both', expand=True, padx=12, pady=(0,12))
        matches = []
        def refresh(*_):
            words = query.get().casefold().split()
            matches.clear()
            matches.extend((k,fn) for k,fn in commands.items() if all(w in k.casefold() for w in words))
            if words and self.symbols:
                for name,node in self.symbols.variables.items():
                    if all(w in name.casefold() for w in words):
                        matches.append(('观测  '+name,lambda n=node:self._add_watch([n])))
                    if len(matches)>=100:
                        break
            listing.delete(0,'end')
            for key,_ in matches:
                listing.insert('end','  '+key)
            listing.selection_set(0)
        def move(delta):
            if matches:
                i = ((listing.curselection() or (0,))[0]+delta)%len(matches)
                listing.selection_clear(0,'end')
                listing.selection_set(i)
                listing.see(i)
            return 'break'
        def run(_):
            if listing.curselection():
                fn = matches[listing.curselection()[0]][1]
                win.destroy()
                self.after_idle(fn)
            return 'break'
        query.trace_add('write',refresh)
        entry.bind('<Down>',lambda _:move(1))
        entry.bind('<Up>',lambda _:move(-1))
        win.bind('<Return>',run)
        listing.bind('<Double-1>',run)
        win.bind('<Escape>',lambda _:win.destroy())
        refresh()
        entry.focus_set()
        return 'break'

    def show_history(self, event=None):
        win = tk.Toplevel(self)
        win.title('通知历史 · 最近 250 条')
        self._center_window(win, 760, 420)
        view = tk.Text(win, bg=self.palette['editor'],fg=self.palette['text'], wrap='word',
                       font=('Microsoft YaHei UI',10), padx=14,pady=12,relief='flat')
        view.pack(fill='both',expand=True)
        for timestamp,message in self.history:
            view.insert('end',timestamp+'    '+message+'\n\n')
        view.configure(state='disabled')

    def toggle_demo_fault(self):
        if not self.demo:
            self.status_var.set('请先进入模拟设备')
            return
        self.demo_fault = not self.demo_fault
        self.worker.submit('demo_fault',self.demo_fault)
        self.status_var.set('模拟电机故障已启用' if self.demo_fault else '模拟电机反馈已恢复')

    def toggle_demo(self):
        if self.demo:
            self.disconnect_probe()
            return
        if self.demo_pending or self.connected or self.sampling or self.flashing or self.replay_reader or self._probe_connect_pending or self._project_loading:
            self.status_var.set('请先停止采样、断开设备并退出回放')
            return
        from demo_device import demo_symbols
        self.demo_pending = True
        self.worker.submit('open_demo',demo_symbols())

    def begin_demo(self, table):
        self.demo_pending = False
        self._demo_plot = self.reference,self.markers
        self.reference,self.markers = {},deque(maxlen=100)
        self._before_demo = self.symbols, list(self.watch), list(self.watch_roots), dict(self.wave_colors)
        self._demo_buffers = (self.samples,self.wave,self.origin,self.stats,self.total_sample_frames,
                              self.math_channels,self.plot_end,self.plot_hidden,self.axis_ranges)
        self.samples, self.wave = deque(maxlen=self.samples.maxlen),deque(maxlen=self.wave.maxlen)
        self.stats, self.total_sample_frames = deque(),0
        self.math_channels, self.plot_hidden, self.axis_ranges = {},set(),{}
        self.demo = self.connected = True
        self.demo_fault = False
        self._apply_symbol_table(table, sync_worker=False)
        self.symbols_match = True
        self.connection_var.set('模拟设备 · 点击退出')
        self._set_quick_connection_state('connected')
        self._add_watch(list(table.variables.values())[1:])
        self.show_workspace('monitor')
        self._set_wave_visible(True,self.watch[:2])
        self.status_var.set('模拟数据 · 无硬件写入 · 可在工具菜单打开 PRBS')
        self.start_samples()

    def end_demo(self):
        self.demo = False
        table, nodes, roots, colors = self._before_demo
        self.sampling = False
        self._apply_symbol_table(table)
        self._add_watch(nodes)
        self.watch_roots = roots
        self.wave_colors.update(colors)
        self._rebuild_watch_tree()
        (self.samples,self.wave,self.origin,self.stats,self.total_sample_frames,
         self.math_channels,self.plot_end,self.plot_hidden,self.axis_ranges) = self._demo_buffers
        self.reference,self.markers = self._demo_plot
        self._demo_buffers = self._before_demo = self._demo_plot = None

    def refresh_shell(self):
        state = DeviceState.current(self)
        if getattr(self, '_display_state', None) != state:
            self._display_state = state
            self.verify_label.configure(text=state.label if state.connected or state.replay else '命令面板',
                                        foreground=self.palette['danger' if state.verified is False else 'text'])
        experiment = self.wheel_prbs_page
        if experiment.active or experiment.pending:
            if not self.stop_experiment.winfo_manager():
                self.stop_experiment.pack(side='left',before=self.verify_label,padx=6)
        elif self.stop_experiment.winfo_manager():
            self.stop_experiment.pack_forget()
        if self.connected and not self.demo and self.winfo_width() > 1120:
            health = getattr(self,'cpu_state','')
        else:
            health = ''
        if self.health_label.cget('text') != health:
            self.health_label.configure(text=health)
        if self.events.dropped != getattr(self,'_shown_drops',0):
            self._shown_drops = self.events.dropped
            self.status_var.set(f'显示队列已跳过 {self.events.dropped} 帧，独立磁盘记录不受影响')

    def bind_status(self):
        self.stop_experiment = ttk.Button(self.connection_frame,text='停止辨识',style='Stop.TButton',
                                          command=self.wheel_prbs_page.stop)
        self.health_label = ttk.Label(self.connection_frame,style='BottomBar.TLabel',cursor='hand2')
        self.health_label.pack(side='left',before=self.connection_dot,padx=(0,8))
        self.health_label.bind('<Button-1>',lambda _: self.show_debug())
        self.verify_label = ttk.Label(self.connection_frame,style='BottomBar.TLabel',cursor='hand2')
        self.verify_label.pack(side='left',before=self.connection_dot,padx=(4,14))
        self.verify_label.bind('<Button-1>',lambda _:self.check_symbols() if self.connected and not self.demo else self.command_palette())
        for widget,fn,tip in [(self.connection_label,lambda _:self.toggle_demo() if self.demo else self.show_config('connection'),'设备与 SWD 设置'),
                              (self.status_label,self.show_history,'查看通知历史'),
                              (self.rate_label,lambda _:self.show_analysis(),'采样分析与记录')]:
            widget.configure(cursor='hand2')
            widget.bind('<Button-1>',fn)
            self._bind_sidebar_tooltip(widget,tip)
        self.bind_all('<Control-Shift-P>', self.command_palette)
        self.refresh_shell()

    def derived_values(self, values):
        row = values.copy()
        for name, (left, op, right, scale) in self.math_channels.items():
            a, b = row.get(left), row.get(right)
            if a is None or (op != '倍率' and b is None):
                continue
            v = {'倍率':lambda:a, '差值':lambda:a-b, '求和':lambda:a+b,
                 '平均':lambda:(a+b)/2}[op]() * scale
            if math.isfinite(v):
                row[name] = v
        return row

    def wave_math(self):
        from advanced_plot import data_window
        win = tk.Toplevel(self)
        win.title('波形测量与计算通道')
        self._center_window(win, 660, 420)
        body = ttk.Frame(win,padding=16)
        body.pack(fill='both',expand=True)
        choices = [n.expression for n in self.watch]
        ttk.Label(body,text='当前时间窗',style='Section.TLabel').pack(anchor='w')
        columns = ('通道','最小值','最大值','均值','峰峰值','RMS')
        grid = ttk.Treeview(body,columns=columns,show='headings',height=7)
        for key in columns:
            grid.heading(key,text=key)
            grid.column(key,width=172 if key=='通道' else 84,anchor='w')
        grid.pack(fill='both',expand=True,pady=8)
        def measure():
            _,_,points = data_window(self)
            grid.delete(*grid.get_children())
            for name in self.wave_colors:
                vals = [v for _,row in points if (v:=row.get(name)) is not None and math.isfinite(v)]
                if vals:
                    lo,hi = min(vals),max(vals)
                    stats = (lo,hi,sum(vals)/len(vals),hi-lo,math.sqrt(sum(v*v for v in vals)/len(vals)))
                    grid.insert('','end',values=(name,*(f'{v:.5g}' for v in stats)))
        measure()
        ttk.Button(body,text='刷新测量',command=measure).pack(anchor='e')
        ttk.Label(body,text='计算通道   (A 运算 B) × 倍率，从下一帧开始',style='Muted.TLabel').pack(anchor='w',pady=8)
        line = ttk.Frame(body)
        line.pack(fill='x')
        def combo(items,idx,width):
            box = ttk.Combobox(line,values=items,state='readonly',width=width)
            if items:
                box.current(min(idx,len(items)-1))
            box.pack(side='left',padx=2,expand=True,fill='x')
            return box
        a = combo(choices,0,17)
        op = combo(['差值','求和','平均','倍率'],0,6)
        b = combo(choices,1,17)
        factor = ttk.Entry(line,width=7)
        factor.insert(0,'1')
        factor.pack(side='left',padx=2)
        note = ttk.Label(body,style='Muted.TLabel')
        note.pack(anchor='w',pady=5)
        def add():
            try:
                k = float(factor.get())
                if not math.isfinite(k) or not a.get() or self.replay_reader or len(self.math_channels)>=8:
                    raise ValueError('请使用实时观测通道和有限倍率，最多 8 路。')
                if [n.expression for n in self.watch]!=choices:
                    raise ValueError('观测项已变化，请重新打开测量窗口。')
                name = f'计算{len(self.math_channels)+1} · {op.get()} ×{k:g}'
                self.math_channels[name] = (a.get(),op.get(),b.get(),k)
                self.wave_colors[name] = ('#f2a854','#64d3bd','#c698fa','#eb7f98')[len(self.math_channels)%4]
                self.draw_wave()
                note.configure(text=name+' 已添加')
            except ValueError as exc:
                note.configure(text=str(exc))
        def clear():
            for name in self.math_channels:
                self.wave_colors.pop(name,None)
                self.plot_hidden.discard(name)
            self.math_channels.clear()
            self.draw_wave()
        ttk.Button(body,text='添加通道',style='Accent.TButton',command=add).pack(side='left')
        ttk.Button(body,text='清除计算通道',command=clear).pack(side='left',padx=6)

    def layout_preset(self, mode):
        if mode == '编程':
            self.show_config('explorer')
            if self._active_editor_path():
                self.show_workspace('editor')
            if not self.right_sidebar_visible:
                self.toggle_right_sidebar()
            self._set_right_panel('compile')
        else:
            self.show_workspace({'辨识':'wheel_prbs','调试':'memory'}.get(mode,'monitor'))
            if mode == '调参':
                self.show_config('variables')
            else:
                self.hide_config()
            if mode == '分析':
                self.show_analysis()
            if mode == '辨识' and self.right_sidebar_visible:
                self.toggle_right_sidebar()

    def mark_wave(self):
        from advanced_plot import view_bounds
        if not (self.wave or self.replay_reader):
            self.status_var.set('暂无波形，请先采样或打开回放')
            return
        _, end = view_bounds(self)
        self.markers.append((end,self.markers[-1][1]+1 if self.markers else 1))
        self.draw_wave()

    def wave_reference(self):
        from advanced_plot import _minmax_envelope
        canvas = self.wave_canvas if self.wave_canvas is not None else self.canvas
        if self.reference:
            self.reference = {}
            self.status_var.set('参考波形已清除')
        elif self.wave_domain_var.get()=='时域' and canvas.winfo_ismapped() and getattr(canvas,'_plot_geometry',None):
            start,end = canvas._plot_geometry[4:6]
            self.reference = {name:[(t-start,y) for t,y in _minmax_envelope(points,1200,start,end)]
                              for name,points in canvas._plot_series.items() if points}
            self.status_var.set('已冻结参考波形，灰线按时间窗左端对齐' if self.reference else '暂无可用波形')
        else:
            self.status_var.set('请先打开时域波形')
        self.draw_wave()

    def save_wave_image(self):
        canvas = self.wave_canvas if self.wave_canvas is not None else self.canvas
        if (not canvas.winfo_ismapped() or self.wave_domain_var.get()!='时域'
                or not getattr(canvas,'_plot_geometry',None) or not getattr(canvas,'_plot_image',None)):
            self.status_var.set('请先显示时域波形')
            return
        image = ImageTk.getimage(canvas._plot_image)
        path = filedialog.asksaveasfilename(parent=self,defaultextension='.png',filetypes=[('波形绘图区','*.png')])
        if path:
            try:
                image.save(path,format='PNG')
                self.status_var.set('绘图区已保存到 '+path)
            except OSError as exc:
                self.status_var.set(str(exc))
