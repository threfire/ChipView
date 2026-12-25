"""Dedicated live window for the wheel PRBS identification state."""
import csv
import math
from collections import deque
from itertools import islice
import time
from debug_tools import verify_symbols
from runtime_services import TargetMemory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


STATUS = {0: '空闲', 1: '运行中', 2: '已完成', 3: '手动停止', 4: '电机反馈故障', 5: '参数无效'}
FIELDS = ('compiled_enabled', 'start_request', 'stop_request', 'wheel_select', 'status',
          'amplitude_current', 'max_current', 'chip_period_ms', 'ramp_ms', 'duration_ms',
          'elapsed_ms', 'sample_count', 'prbs_sign', 'commanded_current',
          'left_feedback_current', 'right_feedback_current', 'left_speed_rpm', 'right_speed_rpm',
          'left_angle_rad', 'right_angle_rad')


PARAMS = ('wheel_select', 'amplitude_current', 'max_current', 'chip_period_ms', 'ramp_ms', 'duration_ms')


def validate(values):
    w, a, m, p, r, d = (values[k] for k in PARAMS)
    if (w not in (0, 1) or not 0 < a <= m <= 16384 or not 2 <= p <= 65535
            or not 0 <= r <= 65535 or not 2*r < d <= 0xffffffff):
        raise ValueError('参数无效，请检查轮选择、幅值、上限、周期和持续时间。')


class PrbsStream:
    """由探针线程独立读取，不替换监视页的采样列表。"""
    def __init__(self, table):
        self.table = table
        root = table.variables.get('wheel_prbs_id') if table else None
        if root is None:
            raise ValueError('未找到 wheel_prbs_id，请加载对应的 AXF/ELF。')
        self.nodes = {n.expression.rsplit('.', 1)[-1]: n for n in table.scalar_leaves(root, limit=64)}
        missing = set(FIELDS) - self.nodes.keys()
        if missing:
            raise ValueError('结构体缺少 ' + ', '.join(sorted(missing)))
        self.base = root.address
        self.size = root.type.size
        if not 0 < self.size <= 256 or any(
                n.bit_size or not self.base <= n.address < n.address+n.type.size <= self.base+self.size
                for n in self.nodes.values()):
            raise ValueError('无法确认辨识结构体布局')
        self.next_read = self.last_publish = 0
        self.batch = []
        self.session = None
        self.busy = False
        self.motor_status = '六路反馈标志不可用'
        self.motor_flags = []
        self.next_motor = 0
        if 'error_list' in table.variables:
            try:
                flags = [table.resolve(f'error_list[{i}].error_exist') for i in range(1,7)]
                if flags[-1].address-flags[0].address in range(1,512) and all(n.scalar for n in flags):
                    self.motor_flags = flags
            except (ValueError, KeyError, IndexError):
                pass

    def check(self, worker):
        if not worker.session or worker.symbol_table is not self.table:
            raise ValueError('连接或符号已变更')
        if self.session is not None and self.session is not worker.session:
            raise ValueError('探针会话已变更')
        verify_symbols(worker)
        self.session = worker.session

    def read(self, cycle=None):
        data = (cycle or TargetMemory(self.session.target)).read(self.base, self.size)
        row = {}
        for key in FIELDS:
            n = self.nodes[key]
            offset = n.address - self.base
            row[key] = n.decode(data[offset:offset+n.type.size])
        return row

    def poll(self, worker, cycle=None):
        now = time.perf_counter()
        try:
            self.check(worker)
            row = self.read(cycle)
        except Exception as exc:
            self.batch.clear()
            worker.emit('prbs', (self, [], str(exc)))
            self.next_read = now + 1
            return
        if getattr(worker,'demo',False):
            self.motor_status = '模拟反馈故障' if worker.session.target.fault else '模拟设备 · 反馈正常'
        elif self.motor_flags and now >= self.next_motor:
            self.next_motor = now + .5
            try:
                base = self.motor_flags[0].address
                end = self.motor_flags[-1]
                raw = TargetMemory(self.session.target).read(base,end.address+end.type.size-base)
                flags = [n.decode(raw[n.address-base:n.address-base+n.type.size]) for n in self.motor_flags]
                self.motor_status = '电机故障标志 ' + ' '.join(str(i+1) for i,v in enumerate(flags) if v) if any(flags) else '六路故障标志均为 0'
            except Exception:
                self.motor_status = '电机故障标志读取失败'
        self.batch.append((now, row))
        busy = row['status'] == 1 or row['start_request'] or row['stop_request']
        self.busy = bool(busy)
        self.next_read = now + (0.001 if busy else 0.25)
        if not busy or now - self.last_publish >= 0.04:
            worker.emit('prbs', (self, self.batch, None))
            self.batch = []
            self.last_publish = now

    def command(self, worker, action, values):
        self.check(worker)
        target = self.session.target
        request = {'start': 'start_request', 'stop': 'stop_request'}[action]
        writes = {}
        if action == 'start':
            validate(values)
            self.check_idle()
            writes = {key: values[key] for key in PARAMS}
        writes[request] = 1
        encoded = []
        for key, value in writes.items():
            node = self.nodes[key]
            size = node.type.size
            end = node.address + size
            ram = any(getattr(r, 'is_ram', False) and r.start <= node.address and end <= r.end+1
                      for r in target.memory_map)
            axi = worker.target_name.startswith('stm32h723') and 0x24000000 <= node.address and end <= 0x24050000
            if not (ram or axi) or node.type.kind not in ('int', 'bool', 'enum') or (key == request and size != 1):
                raise ValueError(f'{key} 地址或类型不支持运行中写入')
            encoded.append((node.address, value.to_bytes(size, 'little', signed=node.type.signed)))
        memory = TargetMemory(target)
        for address, data in encoded[:-1]:
            memory.write(address, data)
        if action == 'start':
            row = self.check_idle()
            for key in PARAMS:
                if row[key] != values[key]:
                    raise ValueError(f'{key} 读回为 {row[key]}，与设定值 {values[key]} 不符，已取消启动')
        # 请求位由固件消费后立即清零，实际结果依据 status 判断。
        self.batch.clear()
        self.busy = True
        memory.write(*encoded[-1])
        self.next_read = self.last_publish = 0

    def check_idle(self):
        row = self.read()
        if (row['compiled_enabled'] != 1 or row['status'] not in (0, 2, 3, 4, 5)
                or row['start_request'] or row['stop_request']):
            raise ValueError('固件未就绪或已有请求，取消本次启动')
        return row


class WheelPrbsWindow(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=10)
        self.app = app
        self.stream = None
        self.ready = False
        self.pending = None
        self.initialized = False
        self.error = None
        self.records = deque(maxlen=200000)
        self.overwritten = 0
        self.recording = False
        self.active = False
        self.vars = {name: tk.StringVar() for name in FIELDS}
        self.hz = tk.StringVar(value='采样频率 -- Hz')
        self._build()
        self.start_btn.config(state='disabled')
        self._refresh()

    def activate(self):
        self.sync()

    def reset(self):
        if self.stream:
            self.app.worker.submit('prbs_command', self.stream, 'detach')
        self.stream = None
        self.ready = self.active = self.initialized = self.recording = False
        self.pending = self.error = None
        self.start_btn.config(state='disabled')
        self.stop_btn.config(state='disabled')
        for var in self.vars.values():
            var.set('')
        self.hz.set('采样频率 -- Hz')
        self.wheel_box.set('')
        self.progress.configure(value=0)
        self.elapsed.configure(text='等待辨识')
        self.motor_note.configure(text='电机反馈待核验')
        for var in self.metrics:
            var.set('—')
        self.notice.config(text='等待连接和匹配的固件符号')
        self._draw()

    def sync(self):
        app = self.app
        visible = app.active_workspace == 'wheel_prbs'
        available = app.connected and not app.flashing and not app.replay_reader
        if self.stream and (self.stream.table is not app.symbols or not available
                            or not (visible or self.active or self.pending)):
            self.reset()
        if not visible or self.stream:
            return
        if not available:
            self.notice.config(text='请连接探针，等待烧录结束并退出回放。')
            return
        if app.symbols_match is False:
            self.notice.config(text='符号与芯片固件不匹配，请重新加载。')
            return
        try:
            self.stream = PrbsStream(app.symbols)
        except ValueError as exc:
            self.notice.config(text=str(exc))
            return
        self.notice.config(text='等待固件核对和首次读取…')
        app.worker.submit('prbs_command', self.stream, 'attach')

    def _refresh(self):
        self.sync()
        self.after(200, self._refresh)

    def _build(self):
        header = ttk.Frame(self)
        header.pack(fill='x',pady=(0,6))
        ttk.Label(header,text='轮式底盘 PRBS 辨识',font=('Microsoft YaHei UI',14,'bold')).pack(side='left')
        ttk.Label(header,textvariable=self.hz,style='Muted.TLabel').pack(side='right')
        self.notice = ttk.Label(self,text='等待固件核验',wraplength=640)
        self.notice.pack(fill='x',pady=(0,10))
        self.bind('<Configure>',lambda e:self.notice.configure(wraplength=max(230,e.width-25)))
        body = ttk.Frame(self)
        body.pack(fill='both',expand=True)
        params = ttk.Frame(body, padding=(0,0,14,0))
        params.pack(side='left',fill='y')
        self.inputs = {}
        self.wheel_box = ttk.Combobox(params,values=('左轮','右轮'),state='readonly',width=9)
        self.wheel_box.bind('<<ComboboxSelected>>',lambda _:self.vars['wheel_select'].set(str(self.wheel_box.current())))
        for i,(key,label) in enumerate(zip(PARAMS,('选择电机','激励幅值','电流上限','码元 / ms','斜坡 / ms','时长 / ms'))):
            ttk.Label(params,text=label).grid(row=i,column=0,sticky='w',padx=(0,8),pady=5)
            box = self.wheel_box if not i else ttk.Entry(params,textvariable=self.vars[key],width=10)
            box.grid(row=i,column=1,sticky='ew',pady=4)
            self.inputs[key] = box
        ttk.Label(params,text='电流单位为 CAN 指令值\n幅值 ≤ 上限 ≤ 16384',style='Muted.TLabel').grid(
            row=6,column=0,columnspan=2,pady=8,sticky='w')
        self.start_btn = ttk.Button(params,text='确认并启动',style='Accent.TButton',command=self.start)
        self.stop_btn = ttk.Button(params,text='停止辨识',style='Stop.TButton',command=self.stop,state='disabled')
        self.export_btn = ttk.Button(params,text='导出采样 CSV',command=self.export)
        for i,button in enumerate((self.start_btn,self.stop_btn,self.export_btn),7):
            button.grid(row=i,column=0,columnspan=2,sticky='ew',pady=3)
        self.motor_note = ttk.Label(params,text='电机反馈待核验',style='Muted.TLabel',wraplength=170)
        self.motor_note.grid(row=10,column=0,columnspan=2,pady=8,sticky='w')
        signals = ttk.Frame(body)
        signals.pack(side='right',fill='both',expand=True)
        metrics = ttk.Frame(signals)
        metrics.pack(fill='x',pady=(0,8))
        self.metrics = []
        for i,label in enumerate(('指令电流','反馈电流','转速 / RPM','角度 / rad')):
            metrics.columnconfigure(i,weight=1,uniform='metrics')
            ttk.Label(metrics,text=label,style='Muted.TLabel').grid(row=0,column=i,sticky='w')
            var = tk.StringVar(value='—')
            self.metrics.append(var)
            ttk.Label(metrics,textvariable=var,font=('Consolas',13,'bold'),width=1).grid(row=1,column=i,sticky='ew')
        self.progress = ttk.Progressbar(signals,maximum=100)
        self.progress.pack(side='bottom',fill='x',pady=6)
        self.elapsed = ttk.Label(signals,text='等待辨识',style='Muted.TLabel')
        self.elapsed.pack(side='bottom',fill='x')
        self.canvas = tk.Canvas(signals,highlightthickness=0,height=240,width=230)
        self.canvas.pack(fill='both',expand=True,pady=(0,8))
        self.canvas.bind('<Configure>',lambda _:self._draw())

    def update_metrics(self, row):
        side = 'right' if row['wheel_select'] else 'left'
        for var,key in zip(self.metrics,('commanded_current',side+'_feedback_current',side+'_speed_rpm',side+'_angle_rad')):
            var.set(f'{row[key]:.5g}')
        ms = row['elapsed_ms']
        duration = row['duration_ms']
        self.progress.configure(value=min(100,100*ms/max(1,duration)))
        summary = f"{STATUS.get(row['status'],'未知')}   {ms/1000:.2f} / {duration/1000:g} s    {row['sample_count']} 次"
        if self.overwritten:
            summary += f'   已覆盖 {self.overwritten} 帧'
        self.elapsed.configure(text=summary)
        self.motor_note.configure(text=self.stream.motor_status)
        for key,box in self.inputs.items():
            state = 'disabled' if self.active or self.pending else 'readonly' if key=='wheel_select' else 'normal'
            box.configure(state=state)
        self.export_btn.configure(state='disabled' if self.active or self.pending else 'normal')

    def receive(self, stream, batch, error):
        if stream is not self.stream:
            return
        if error:
            self.ready = False
            self.start_btn.config(state='disabled')
            if self.pending:
                self.error = error
                self.pending = None
            self.notice.config(text=f'辨识操作异常：{error}')
            return
        now, row = batch[-1]
        if self.pending and now < self.sent:
            return
        for key, value in row.items():
            if key not in PARAMS or not self.initialized:
                self.vars[key].set(str(value))
        if not self.initialized and row['wheel_select'] in (0,1):
            self.wheel_box.current(row['wheel_select'])
        self.initialized = True
        status = row['status']
        self.vars['status'].set(STATUS.get(status, f'未知 ({status})'))
        busy = bool(row['start_request'] or row['stop_request'])
        self.active = status == 1 or busy
        if self.active or self.pending or any(r['status'] == 1 for _, r in batch) or self.recording:
            if not self.records:
                self.origin = batch[0][0]
            self.overwritten += max(0,len(self.records)+len(batch)-self.records.maxlen)
            self.records.extend((t-self.origin, r) for t, r in batch)
            self.recording = self.active
            times = list(islice(reversed(self.records),200))[::-1]
            span = times[-1][0] - times[0][0]
            if span > 0:
                self.hz.set(f'ChipView 实测 {(len(times)-1)/span:.1f} Hz')
            self._draw()
        if self.pending and not busy and (status != 0 if self.pending == 'start' else status != 1):
            self.pending = None
        if self.pending and now-self.sent > 1:
            self.error = '启动未获确认，请检查底盘任务' if self.pending == 'start' else '停止未获确认，请检查设备'
            self.pending = None
        self.update_metrics(row)
        enabled = row['compiled_enabled']
        self.ready = enabled == 1 and not self.pending and not busy and status in (0, 2, 3, 4, 5)
        self.start_btn.config(state='normal' if self.ready else 'disabled')
        self.stop_btn.config(state='normal' if self.active or self.pending else 'disabled')
        detail = STATUS.get(status, '未知状态')
        if enabled == 0:
            detail = '固件未编译启用辨识'
        elif enabled != 1:
            detail = '编译标志异常'
        elif self.error:
            detail = self.error
        elif self.pending:
            detail = '等待固件确认启动' if self.pending == 'start' else '等待固件确认停止'
        elif status == 4:
            detail = '电机反馈故障，请检查六路电机的 toe_is_error 标志'
        elif status == 1 and not row['commanded_current']:
            detail = '运行中，当前指令电流为 0'
        self.notice.config(text=f"{detail}  ·  compiled_enabled={enabled}  status={status}  "
                                f"start_request={row['start_request']}  stop_request={row['stop_request']}")

    def start(self):
        try:
            stream = self.stream
            if not self.ready:
                return
            values = {k: int(self.vars[k].get(), 0) for k in PARAMS}
            validate(values)
            w, a, m, p, r, d = (values[k] for k in PARAMS)
        except ValueError as exc:
            messagebox.showerror('参数无效', str(exc), parent=self); return
        wheel = '左轮' if w == 0 else '右轮'
        prompt = f'即将启动 {wheel} PRBS 辨识\n幅值 {a}，上限 {m}\n码元周期 {p} ms，起停斜坡 {r} ms，持续时间 {d} ms\n运行期间另一轮和四个腿关节输出零。确认启动？'
        if not messagebox.askyesno('启动前确认', prompt, parent=self, default='no'): return
        if stream is not self.stream or not self.ready:
            return
        self.records.clear()
        self.overwritten = 0
        self._request('start', values)

    def _request(self, action, values=None):
        self.pending = action
        self.error = None
        self.sent = time.perf_counter()
        self.ready = False
        self.start_btn.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.app.worker.submit('prbs_command', self.stream, action, values)

    def stop(self):
        if self.stream:
            self._request('stop')

    def _draw(self):
        c = self.canvas
        p = getattr(self.app,'palette',dict(editor='#181818',border='#333333',muted='#aaaaaa',text='#eeeeee'))
        c.configure(background=p['editor'])
        c.delete('all')
        w,h = c.winfo_width(),c.winfo_height()
        if w < 180 or h < 130:
            return
        rows = list(islice(reversed(self.records),1600))[::-1] if self.initialized else []
        side = 'right' if rows and rows[-1][1]['wheel_select'] else 'left'
        for lane,channels in enumerate(((('commanded_current','指令','#e69738'),(side+'_feedback_current','反馈','#22b893')),
                                         ((side+'_speed_rpm','转速 / RPM','#459bed'),))):
            top,bottom = h*lane/2+28,h*(lane+1)/2-19
            x0,x1 = 62,w-14
            values = [r[k] for _,r in rows for k,_,_ in channels]
            limit = max(1,max(map(abs,values),default=1))
            for n in range(5):
                y = top+(bottom-top)*n/4
                x = x0+(x1-x0)*n/4
                c.create_line(x0,y,x1,y,fill=p['border'])
                c.create_line(x,top,x,bottom,fill=p['border'])
                if n%2==0:
                    c.create_text(x0-6,y,text=f'{limit*(1-n/2):.4g}',fill=p['muted'],anchor='e')
                if rows and lane and n%2==0:
                    t = rows[0][0]+(rows[-1][0]-rows[0][0])*n/4
                    c.create_text(x,bottom+9,text=f'{t:.2f}s',anchor='e' if n==4 else 'center',fill=p['muted'])
            for i,(key,label,color) in enumerate(channels):
                c.create_text(x0+i*78,top-15,text='━ '+label,fill=color,anchor='w')
                if len(rows)<2:
                    continue
                t0 = rows[0][0]
                span = max(1e-8,rows[-1][0]-t0)
                coords = []
                for t,row in rows:
                    coords.extend((x0+(x1-x0)*(t-t0)/span,(top+bottom)/2-row[key]*(bottom-top)/(2*limit)))
                c.create_line(*coords,fill=color,width=1.5)
            if not rows:
                c.create_text((x0+x1)/2,(top+bottom)/2,text='等待采样',fill=p['muted'])

    def export(self):
        if not self.records: messagebox.showinfo('导出采样', '暂无采样记录。', parent=self); return
        path=filedialog.asksaveasfilename(parent=self, defaultextension='.csv', filetypes=[('CSV','*.csv')], initialfile='wheel_prbs_samples.csv')
        if not path:return
        fields=['elapsed_time_s',*FIELDS]
        with open(path,'w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader()
            for t,row in self.records: writer.writerow({'elapsed_time_s':f'{t:.6f}',**row})
        messagebox.showinfo('导出采样', f'已导出 {len(self.records)} 条记录。', parent=self)

