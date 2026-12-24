"""Dedicated live window for the wheel PRBS identification state."""
import csv
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


STATUS = {0: '空闲', 1: '运行中', 2: '已完成', 3: '手动停止', 4: '电机反馈故障', 5: '参数无效'}
FIELDS = ('compiled_enabled', 'start_request', 'stop_request', 'wheel_select', 'status',
          'amplitude_current', 'max_current', 'chip_period_ms', 'ramp_ms', 'duration_ms',
          'elapsed_ms', 'sample_count', 'prbs_sign', 'commanded_current',
          'left_feedback_current', 'right_feedback_current', 'left_speed_rpm', 'right_speed_rpm',
          'left_angle_rad', 'right_angle_rad')


class WheelPrbsWindow(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=10)
        self.app = app
        self.nodes = {}
        self.records = []
        self.last_sample_index = len(app.samples)
        self.active = False
        self.vars = {name: tk.StringVar() for name in FIELDS}
        self.hz = tk.StringVar(value='采样频率 -- Hz')
        self._build()
        self.after(50, self._refresh)
        self._load_fields()

    def activate(self):
        if self.app.symbols and not self.nodes:
            self._load_fields()

    def _build(self):
        body = ttk.Frame(self)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='轮式底盘 PRBS 辨识', font=('', 15, 'bold')).pack(anchor='w')
        self.notice = ttk.Label(body, text='正在识别 wheel_prbs_id 结构体…')
        self.notice.pack(anchor='w', pady=(3, 8))
        params = ttk.LabelFrame(body, text='辨识参数', padding=8)
        params.pack(fill='x')
        self._entry(params, 'wheel_select', '选择轮 (0 左 / 1 右)', 0, 0)
        self._entry(params, 'amplitude_current', 'PRBS 幅值', 0, 2)
        self._entry(params, 'max_current', '电流上限 (≤16384)', 1, 0)
        self._entry(params, 'chip_period_ms', '码元周期 (ms)', 1, 2)
        self._entry(params, 'ramp_ms', '起停斜坡 (ms)', 2, 0)
        self._entry(params, 'duration_ms', '持续时间 (ms)', 2, 2)
        actions = ttk.Frame(body); actions.pack(fill='x', pady=7)
        self.start_btn = ttk.Button(actions, text='明确确认并启动', command=self.start); self.start_btn.pack(side='left')
        self.stop_btn = ttk.Button(actions, text='停止辨识', command=self.stop, state='disabled'); self.stop_btn.pack(side='left', padx=6)
        ttk.Button(actions, text='导出采样 CSV', command=self.export).pack(side='left', padx=6)
        ttk.Label(actions, textvariable=self.hz).pack(side='right')
        status = ttk.LabelFrame(body, text='状态与实时量', padding=6); status.pack(fill='x')
        show = ('status', 'elapsed_ms', 'sample_count', 'prbs_sign', 'commanded_current',
                'left_feedback_current', 'right_feedback_current', 'left_speed_rpm', 'right_speed_rpm',
                'left_angle_rad', 'right_angle_rad')
        for i, key in enumerate(show):
            ttk.Label(status, text=key).grid(row=i//4, column=(i%4)*2, sticky='w', padx=4)
            ttk.Label(status, textvariable=self.vars[key], width=15).grid(row=i//4, column=(i%4)*2+1, sticky='w')
        chart = ttk.LabelFrame(body, text='输入与所选轮反馈曲线', padding=5); chart.pack(fill='both', expand=True, pady=(8, 0))
        self.canvas = tk.Canvas(chart, background='#101923', highlightthickness=0, height=280)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda _e: self._draw())

    def _entry(self, parent, key, label, row, col):
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky='w', padx=(3, 6), pady=3)
        ttk.Entry(parent, textvariable=self.vars[key], width=14).grid(row=row, column=col+1, sticky='w', padx=(0, 16))

    def _load_fields(self):
        table = self.app.symbols
        root = table.variables.get('wheel_prbs_id') if table else None
        if root is None:
            self.notice.config(text='未找到 wheel_prbs_id 符号。请加载与当前固件匹配的 AXF/ELF。')
            self.start_btn.config(state='disabled'); return
        self.nodes = {node.expression.rsplit('.', 1)[-1]: node for node in table.scalar_leaves(root, limit=64)}
        missing = [key for key in FIELDS if key not in self.nodes]
        if missing:
            self.notice.config(text='结构体字段不完整，缺少 ' + ', '.join(missing))
            self.start_btn.config(state='disabled'); return
        self.app.worker.submit('set_watch', list(self.nodes.values()))
        if self.app.connected:
            self.app.worker.submit('read_once')
        self.notice.config(text='已识别 wheel_prbs_id。启动前会再次核验参数，且只在点击确认后写入启动请求。')

    def _refresh(self):
        if not self.winfo_exists(): return
        samples = list(self.app.samples)
        if self.nodes and samples:
            # App samples contain elapsed-from-origin time and decoded symbol expressions.
            for timestamp, values in samples[max(0, self.last_sample_index):]:
                row = {field: values.get(self.nodes[field].expression) for field in FIELDS if field in self.nodes}
                if row.get('compiled_enabled') is not None:
                    self.records.append((timestamp, row))
            self.last_sample_index = len(samples)
            latest = samples[-1][1]
            for key, node in self.nodes.items():
                if node.expression in latest: self.vars[key].set(str(latest[node.expression]))
            status = latest.get(self.nodes['status'].expression)
            if status is not None:
                self.vars['status'].set(STATUS.get(int(status), f'未知 ({status})'))
                if int(status) in (2, 3, 4, 5):
                    self.active = False
                    self.stop_btn.config(state='disabled')
            if len(samples) > 1:
                times = [s[0] for s in samples[-200:]]
                span = times[-1] - times[0]
                self.hz.set(f'ChipView 实测 {((len(times)-1)/span if span > 0 else 0):.1f} Hz')
            self._draw()
        try:
            enabled = int(float(self.vars['compiled_enabled'].get() or 0))
            self.start_btn.config(state='normal' if enabled == 1 and not self.active else 'disabled')
            if enabled == 0: self.notice.config(text='功能未编译启用 (compiled_enabled=0)，启动控件已禁用。')
        except ValueError: pass
        self.after(50, self._refresh)

    def _write(self, key, value):
        self.app.worker.submit('debug_action', 'write_live', self.nodes[key], str(value))

    def start(self):
        try:
            values = {k: int(self.vars[k].get(), 0) for k in ('wheel_select','amplitude_current','max_current','chip_period_ms','ramp_ms','duration_ms')}
            w, a, m, p, r, d = (values[k] for k in ('wheel_select','amplitude_current','max_current','chip_period_ms','ramp_ms','duration_ms'))
            if int(float(self.vars['compiled_enabled'].get())) != 1: raise ValueError('辨識功能未編譯啟用。')
            if w not in (0,1) or not 0 < a <= m <= 16384 or p < 2 or r < 0 or d <= 2*r: raise ValueError('参数无效，请检查轮选择、幅值、上限、周期和持续时间。')
        except ValueError as exc:
            messagebox.showerror('参数无效', str(exc), parent=self); return
        wheel = '左轮' if w == 0 else '右轮'
        prompt = f'即将启动 {wheel} PRBS 辨识\n幅值 {a}，上限 {m}\n码元周期 {p} ms，起停斜坡 {r} ms，持续时间 {d} ms\n运行期间另一轮和四个腿关节输出零。确认启动？'
        if not messagebox.askyesno('启动前确认', prompt, parent=self, default='no'): return
        for key, value in values.items(): self._write(key, value)
        self._write('start_request', 1)
        self.active = True; self.start_btn.config(state='disabled'); self.stop_btn.config(state='normal')
        self.app.worker.submit('start_sampling', 1000.0)

    def stop(self):
        if self.nodes: self._write('stop_request', 1)
        self.stop_btn.config(state='disabled')

    def _draw(self):
        if not hasattr(self, 'canvas') or not self.nodes: return
        c=self.canvas; c.delete('all'); w=max(100,c.winfo_width()); h=max(100,c.winfo_height()); pad=30
        c.create_line(pad,pad,pad,h-pad,fill='#536575'); c.create_line(pad,h-pad,w-pad,h-pad,fill='#536575')
        rows=self.records[-500:]
        if len(rows)<2: return
        wheel=int(float(self.vars['wheel_select'].get() or 0)); speed='left_speed_rpm' if wheel==0 else 'right_speed_rpm'; angle='left_angle_rad' if wheel==0 else 'right_angle_rad'
        for key,color in [('commanded_current','#ffb454'),(speed,'#4dd0e1'),(angle,'#a78bfa')]:
            vals=[(t,row.get(key)) for t,row in rows if isinstance(row.get(key),(int,float))]
            if len(vals)<2: continue
            lo=min(v for _,v in vals); hi=max(v for _,v in vals); span=max(1e-9,hi-lo); t0=vals[0][0]; dt=max(1e-9, vals[-1][0]-t0)
            pts=[]
            for t,v in vals: pts.extend((pad+(w-2*pad)*(t-t0)/dt, h-pad-(h-2*pad)*(v-lo)/span))
            c.create_line(*pts, fill=color, width=1.5)
            c.create_text(w-100, 12+18*[ 'commanded_current','left_speed_rpm','right_speed_rpm','left_angle_rad','right_angle_rad'].index(key), text=key, fill=color, anchor='w')

    def export(self):
        if not self.records: messagebox.showinfo('导出采样', '暂无采样记录。', parent=self); return
        path=filedialog.asksaveasfilename(parent=self, defaultextension='.csv', filetypes=[('CSV','*.csv')], initialfile='wheel_prbs_samples.csv')
        if not path:return
        fields=['elapsed_time_s',*FIELDS]
        with open(path,'w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader()
            for t,row in self.records: writer.writerow({'elapsed_time_s':f'{t:.6f}',**row})
        messagebox.showinfo('导出采样', f'已导出 {len(self.records)} 条记录。', parent=self)

