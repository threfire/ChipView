"""主工作区内存检查器。所有目标操作均在 DebugWorker 上串行执行。"""
import math
from pathlib import Path
import struct
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from symbols import SCALAR_FORMATS, manual_variable


def encode_value(kind, text):
    _, fmt = SCALAR_FORMATS[kind]
    try:
        if kind in ('float', 'double'):
            value = float(text)
            if not math.isfinite(value):
                raise ValueError
        else:
            value = int(text.strip(), 0)
        return struct.pack(fmt, value)
    except (ValueError, OverflowError, struct.error):
        raise ValueError(f'请输入 {kind} 范围内的有效数值') from None


def row_text(address, data):
    octets = '  '.join(data[i:i+4].hex(' ').upper() for i in range(0, len(data), 4))
    chars = ''.join(chr(b) if 32 <= b < 127 else '·' for b in data)
    return f'0x{address:08X}   {octets:50}   {chars}'


def cell_range(offset):
    row, col = divmod(offset, 16)
    x = 13 + col * 3 + col // 4
    return f'{row + 1}.{x}', f'{row + 1}.{x + 2}'


class MemoryView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.timer = None
        self.icons = {}
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.address = tk.StringVar(self)
        self.length = tk.StringVar(self, '256')
        self.interval = tk.StringVar(self)
        self.freeze = tk.BooleanVar(self)
        self.kind = tk.StringVar(self, 'uint8')
        self.status = tk.StringVar(self)
        self.device_state = tk.StringVar(self)
        self.selection = tk.StringVar(self)
        self.value = tk.StringVar(self)
        self._toolbar()
        self._grid()
        self._inspector()
        self.apply_theme()
        self.reset()
        self.bind('<Map>', self._activate)
        self.bind('<Unmap>', self._cancel)
        self.bind('<Destroy>', self._cancel)
        connection = getattr(app, 'connection_var', None)
        if connection is not None:
            connection.trace_add('write', self._connection_changed)

    def _connection_changed(self, *_):
        connected = bool(self.app.connected)
        self.device_state.set(self.app.connection_var.get() if connected else '未连接')
        color = '#22c55e' if connected else self.app.palette['muted']
        self.connection_dot.configure(foreground=color)

    def _icon_button(self, parent, name, tip, command):
        button = ttk.Button(parent, style='Tool.TButton', command=command, width=0)
        self.icons[button] = name
        self.app._bind_sidebar_tooltip(button, tip)
        return button

    def _toolbar(self):
        heading = ttk.Frame(self)
        heading.grid(row=0, column=0, columnspan=2, sticky='ew', padx=14, pady=(12, 5))
        heading.columnconfigure(1, weight=1)
        ttk.Label(heading, text='内存', style='Section.TLabel', font=('Microsoft YaHei UI', 13, 'bold')).grid(
            row=0, column=0, sticky='w')
        ttk.Label(heading, text='HEX  ·  小端序', style='Muted.TLabel').grid(row=0, column=1, sticky='w', padx=12)
        state = ttk.Frame(heading)
        state.grid(row=0, column=2, sticky='e')
        self.connection_dot = ttk.Label(state, text='●', style='Muted.TLabel')
        self.connection_dot.pack(side='left', padx=(0, 6))
        ttk.Label(state, textvariable=self.device_state, style='Muted.TLabel').pack(side='left')

        top = ttk.Frame(self)
        top.grid(row=1, column=0, columnspan=2, sticky='ew', padx=14, pady=(3, 4))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text='地址 / 符号').grid(row=0, column=0, padx=(0, 8))
        self.entry = ttk.Combobox(top, textvariable=self.address, font=('Consolas', 11), width=14)
        self.entry.grid(row=0, column=1, sticky='ew')
        self.entry.bind('<Return>', lambda e: self.read())
        self.entry.bind('<<ComboboxSelected>>', lambda e: self.read())
        ttk.Combobox(top, textvariable=self.length, values=(64, 128, 256, 512, 1024, 2048, 4096),
                     width=5, state='readonly').grid(row=0, column=2, padx=(8, 2))
        ttk.Label(top, text='B', style='Muted.TLabel').grid(row=0, column=3, padx=(0, 8))
        ttk.Button(top, text='读取', style='Accent.TButton', width=5, command=self.read).grid(row=0, column=4)
        self._icon_button(top, 'left', '上一页', lambda: self.read(-1)).grid(row=0, column=5, padx=(8, 0))
        self._icon_button(top, 'right', '下一页', lambda: self.read(1)).grid(row=0, column=6)
        self._icon_button(top, 'variables', '定位观测表所选变量', self.app.read_selected_watch_memory).grid(row=0, column=7)
        self._icon_button(top, 'save', '保存当前页为 BIN 文件', self.save).grid(row=0, column=8)

        bar = ttk.Frame(self)
        bar.grid(row=2, column=0, columnspan=2, sticky='ew', padx=14, pady=(2, 9))
        bar.columnconfigure(0, weight=1)
        self.region = ttk.Combobox(bar, state='readonly', width=10)
        self.region.grid(row=0, column=0, sticky='ew')
        self.region.bind('<<ComboboxSelected>>', lambda e: self.jump(self.regions[self.region.current()]['start']))
        self._icon_button(bar, 'refresh', '刷新内存区域', self._regions).grid(row=0, column=1, padx=(2, 8))
        ttk.Label(bar, text='间隔').grid(row=0, column=2, padx=(0, 5))
        speed = ttk.Combobox(bar, textvariable=self.interval, state='readonly', width=8,
                             values=('手动', '50 ms', '100 ms', '250 ms', '500 ms', '1000 ms'))
        speed.grid(row=0, column=3)
        speed.bind('<<ComboboxSelected>>', self._schedule)
        ttk.Checkbutton(bar, text='锁定基线', variable=self.freeze, command=self._baseline).grid(row=0, column=4, padx=10)
        ttk.Button(bar, text='下个变化', width=8, command=self._next_change).grid(row=0, column=5)

    def _grid(self):
        grid = ttk.Frame(self)
        grid.grid(row=3, column=0, sticky='nsew', padx=(14, 0))
        grid.columnconfigure(0, weight=1)
        grid.rowconfigure(1, weight=1)
        options = dict(font=('Consolas', -15), wrap='none', width=1, height=1, borderwidth=0,
                       padx=12, pady=6, spacing1=3, spacing3=3, highlightthickness=0)
        self.header = tk.Text(grid, **options, takefocus=False)
        self.header.grid(row=0, column=0, sticky='ew')
        headings = '  '.join(' '.join(f'{j:02X}' for j in range(i, i+4)) for i in range(0, 16, 4))
        self.header.insert('1.0', f'ADDRESS      {headings}   ASCII')
        self.header.configure(state='disabled')
        self.table = tk.Text(grid, **options, cursor='arrow', state='disabled', takefocus=True)
        self.table.grid(row=1, column=0, sticky='nsew')
        ybar = ttk.Scrollbar(grid, orient='vertical', command=self.table.yview)
        ybar.grid(row=1, column=1, sticky='ns')
        self.xbar = ttk.Scrollbar(grid, orient='horizontal', command=self.table.xview)
        self.xbar.grid(row=2, column=0, sticky='ew')
        self.table.configure(yscrollcommand=ybar.set, xscrollcommand=self._scroll)
        self.table.bind('<Button-1>', self._click)
        self.table.bind('<Double-1>', self._click)
        self.table.bind('<Control-c>', self.copy)
        self.table.bind('<Return>', self.edit)
        for key, step in (('Left', -1), ('Right', 1), ('Up', -16), ('Down', 16)):
            self.table.bind(f'<{key}>', lambda e, s=step: self._select(self.offset + s))

    def _scroll(self, first, last):
        self.xbar.set(first, last)
        self.header.xview_moveto(first)
        if float(first) == 0 and float(last) == 1:
            self.xbar.grid_remove()
        else:
            self.xbar.grid()

    def _inspector(self):
        panel = ttk.Frame(self, padding=(14, 10), style='Memory.Inspector.TFrame')
        panel.grid(row=3, column=1, sticky='nsew', padx=(10, 14), pady=2)
        self.panel = panel
        self.bind('<Configure>', self._resize)
        ttk.Label(panel, text='数值解析', style='Memory.InspectorTitle.TLabel').grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(2, 8))
        ttk.Label(panel, text='当前地址', style='Muted.TLabel').grid(row=1, column=0, sticky='w', pady=(0, 5))
        ttk.Label(panel, textvariable=self.selection, style='Memory.Address.TLabel').grid(
            row=1, column=1, sticky='e', pady=(0, 5))
        ttk.Separator(panel).grid(row=2, column=0, columnspan=2, sticky='ew', pady=(2, 6))
        self.decoded = {}
        for i, name in enumerate(SCALAR_FORMATS, 3):
            ttk.Label(panel, text=name, style='Muted.TLabel').grid(row=i, column=0, sticky='w', pady=5)
            label = ttk.Label(panel, anchor='e', font=('Consolas', -13), width=18,
                              style='Memory.Value.TLabel')
            label.grid(row=i, column=1, sticky='e')
            self.decoded[name] = label
        bar = ttk.Frame(self)
        bar.grid(row=4, column=0, columnspan=2, sticky='ew', padx=14, pady=(8, 4))
        bar.columnconfigure(2, weight=1)
        selector = ttk.Combobox(bar, values=tuple(SCALAR_FORMATS), textvariable=self.kind, state='readonly', width=7)
        selector.grid(row=0, column=0, padx=(0, 8))
        selector.bind('<<ComboboxSelected>>', lambda e: self._inspect())
        ttk.Label(bar, textvariable=self.value, font=('Consolas', -14), width=1).grid(row=0, column=1, sticky='ew')
        ttk.Button(bar, text='加入观测', command=self._watch, width=9).grid(row=0, column=2, padx=6)
        ttk.Button(bar, text='写入…', command=self.edit, width=7).grid(row=0, column=3)
        ttk.Label(self, textvariable=self.status, style='Muted.TLabel', width=1).grid(
            row=5, column=0, columnspan=2, sticky='ew', padx=14, pady=(3, 10))

    def _resize(self, event):
        if event.width >= 900:
            self.panel.grid()
        else:
            self.panel.grid_remove()

    def apply_theme(self):
        p = self.app.palette
        style = ttk.Style(self)
        style.configure('Memory.Inspector.TFrame', background=p['panel'])
        style.configure('Memory.InspectorTitle.TLabel', background=p['panel'], foreground=p['text'],
                        font=('Microsoft YaHei UI', 10, 'bold'))
        style.configure('Memory.Address.TLabel', background=p['panel'], foreground=p['accent'],
                        font=('Consolas', 10, 'bold'))
        style.configure('Memory.Value.TLabel', background=p['panel'], foreground=p['text'])
        for button, name in self.icons.items():
            button.image = self.app.icon(name)
            button.configure(image=button.image)
        self.header.configure(background=p['panel'], foreground=p['muted'])
        self.table.configure(background=p['editor'], foreground=p['text'])
        self.table.tag_configure('address', foreground=p['accent'])
        self.table.tag_configure('ascii', foreground=p['muted'])
        self.table.tag_configure('changed', foreground='#ffbc62' if self.app.theme_var.get() == '深色' else '#9c4e03',
                                 background=p['hover'])
        self.table.tag_configure('selected', foreground=p['text'], background=p['selection'], underline=True)
        self._connection_changed()

    def reset(self):
        self._cancel()
        self.interval.set('手动')
        self.address.set('0x20000000')
        self.entry['values'] = ()
        self.region.set('内存区域')
        self.region['values'] = ()
        self.regions = []
        self.pending = False
        self.queued = None
        self.start = self.offset = 0
        self.data = self.reference = b''
        self.changed = []
        self.freeze.set(False)
        self._render(b'')
        self.status.set('连接目标芯片后可读取内存')
        self._connection_changed()
        self._activate()

    def _activate(self, event=None):
        if self.app.connected and self.winfo_ismapped() and not self.pending:
            if self.regions:
                self._schedule()
            else:
                self._regions()

    def _cancel(self, event=None):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

    def _schedule(self, event=None):
        self._cancel()
        if self.interval.get() == '手动' or self.pending or not self.winfo_ismapped():
            return
        if not self.app.connected:
            self.interval.set('手动')
            return
        ms = int(self.interval.get().split()[0])
        elapsed = int(1000 * (time.perf_counter() - self.sent)) if self.data else 0
        self.timer = self.after(max(1, ms - elapsed), self._tick)

    def _tick(self):
        self.timer = None
        if not self.winfo_ismapped() or not self.app.connected:
            return
        if self.app.flashing:
            self.timer = self.after(250, self._tick)
        elif self.data:
            self._submit('memory_read', self.start, len(self.data), True)
        else:
            self.read()

    def _submit(self, action, *args):
        self._cancel()
        self.pending = True
        self.sent = time.perf_counter()
        self.app.worker.submit('debug_action', action, *args)

    def _regions(self):
        if self.app.connected and not self.pending:
            self.status.set('正在读取内存区域…')
            self._submit('memory_regions')

    def jump(self, address):
        self.address.set(f'0x{address:08X}')
        self.read()

    def read(self, direction=0):
        if not self.app.connected:
            self.status.set('请先连接目标芯片')
            return
        text = self.address.get().strip()
        try:
            try:
                address = int(text, 0)
            except ValueError:
                if not self.app.symbols:
                    raise ValueError('请输入地址，或加载符号后输入变量名') from None
                address = self.app.symbols.resolve(text).address
            length = int(self.length.get())
            address += direction * length
            if not 0 <= address <= 0xFFFFFFFF or not 1 <= length <= 4096:
                raise ValueError('请输入有效地址和 1～4096 字节的长度')
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.address.set(f'0x{address:08X}')
        if self.pending or not self.regions:
            self.queued = address
            self._regions()
            return
        for index, item in enumerate(self.regions):
            if item['start'] <= address <= item['end']:
                self.region.current(index)
                length = min(length, item['end'] - address + 1)
                break
        self.status.set('正在读取内存…')
        self._submit('memory_read', address, length, True)

    def result(self, action, result):
        self.pending = False
        if not self.app.connected:
            return
        if 'error' in result:
            self.queued = None
            self.interval.set('手动')
            self.status.set(result['error'])
            self._connection_changed()
            return
        if action == 'memory_regions':
            self.regions = result['regions']
            self.region['values'] = [f"{item['kind']}   0x{item['start']:08X} – 0x{item['end']:08X}   {item['name']}"
                                     for item in self.regions]
            if not self.regions:
                self.status.set('目标未提供内存映射')
                self.queued = None
                self.interval.set('手动')
                return
            if self.queued is None:
                ram = next((item for item in self.regions if item['kind'] == 'RAM'), self.regions[0])
                self.queued = self.start if self.data else ram['start']
        if action == 'memory_write':
            self.app.status_var.set(f"已写入并校验 0x{result['address']:08X} · {result['bytes_written']} 字节")
            if self.queued is None:
                self.queued = self.start
        if self.queued is not None:
            address, self.queued = self.queued, None
            self.jump(address)
            return
        data, address = result['data'], result['address']
        page_changed = address != self.start or len(data) != len(self.data)
        previous = self.data
        if page_changed:
            self.start, self.offset = address, 0
            self.reference = data
            text = f'0x{address:08X}'
            self.entry['values'] = [text] + [v for v in self.entry['values'] if v != text][:11]
        elif not self.freeze.get():
            self.reference = previous
        self.data = data
        self.writable = result['region']['writable']
        self._render(b'' if page_changed else previous)
        latency = (time.perf_counter() - self.sent) * 1000
        access = '可写 RAM' if self.writable else '只读区域'
        refresh = '手动' if self.interval.get() == '手动' else f"每 {self.interval.get()}"
        self.device_state.set(self.app.connection_var.get() if hasattr(self.app, 'connection_var') else '已连接')
        self.status.set(f"{result['region']['kind']} · {access} · CPU {result['state']} · {len(data)} B"
                        f" · {len(self.changed)} 字节变化 · {refresh} · 读取 {latency:.1f} ms · Ctrl+C 复制行")
        self._schedule()

    def _render(self, previous):
        table = self.table
        data = self.data
        if not previous or data != previous:
            table.configure(state='normal')
            if not previous:
                table.delete('1.0', 'end')
                if data:
                    table.insert('1.0', '\n'.join(row_text(self.start + i, data[i:i+16]) for i in range(0, len(data), 16)))
            addresses, chars = [], []
            for i in range(0, len(data), 16):
                if data[i:i+16] == previous[i:i+16]:
                    continue
                line = i // 16 + 1
                if previous:
                    table.replace(f'{line}.0', f'{line}.end', row_text(self.start + i, data[i:i+16]))
                addresses.extend((f'{line}.0', f'{line}.10'))
                chars.extend((f'{line}.66', f'{line}.end'))
            if addresses:
                table.tag_add('address', *addresses)
                table.tag_add('ascii', *chars)
            table.configure(state='disabled')
        if self.changed or data != self.reference:
            table.tag_remove('changed', '1.0', 'end')
            self.changed = [i for i, (a, b) in enumerate(zip(data, self.reference)) if a != b]
            if self.changed:
                indices = [idx for i in self.changed for idx in cell_range(i)]
                table.tag_add('changed', *indices)
        if not previous or data != previous:
            self._inspect()

    def _baseline(self):
        self.reference = self.data
        self.changed = []
        self.table.tag_remove('changed', '1.0', 'end')
        self.status.set('已锁定本页当前值，翻页将建立新基线' if self.freeze.get() else '已恢复与上一次读取值比较')

    def _next_change(self):
        if self.changed:
            self._select(next((i for i in self.changed if i > self.offset), self.changed[0]))
        else:
            self.status.set('本页变化 0 字节')

    def _click(self, event):
        self.table.focus_set()
        row, col = map(int, self.table.index(f'@{event.x},{event.y}').split('.'))
        byte = col - 66 if col >= 66 else max(0, col - 13)
        if col < 66:
            byte = byte // 13 * 4 + min(3, byte % 13 // 3)
        return self._select((row - 1) * 16 + min(15, byte))

    def _select(self, offset):
        if 0 <= offset < len(self.data):
            self.offset = offset
            self.table.see(cell_range(offset)[0])
            self._inspect()
        return 'break'

    def _inspect(self):
        self.table.tag_remove('selected', '1.0', 'end')
        self.selection.set(f'0x{self.start + self.offset:08X}' if self.data else '0x--------')
        for name, (size, fmt) in SCALAR_FORMATS.items():
            value = '—'
            if self.offset + size <= len(self.data):
                number = struct.unpack_from(fmt, self.data, self.offset)[0]
                value = f'{number:.9g}' if name == 'float' else str(number)
            self.decoded[name].configure(text=value)
            if name == self.kind.get():
                self.value.set(value)
                for i in range(self.offset, min(len(self.data), self.offset + size)):
                    self.table.tag_add('selected', *cell_range(i))
                    index = f'{i // 16 + 1}.{66 + i % 16}'
                    self.table.tag_add('selected', index)

    def _watch(self):
        if self.value.get() == '—':
            self.status.set('请在当前页选择完整数值')
            return
        self.app._add_watch([manual_variable(self.start + self.offset, self.kind.get())])

    def edit(self, event=None):
        if not self.data or self.value.get() == '—' or not self.writable:
            self.status.set('请选择 RAM 中的完整数值')
            return
        self.interval.set('手动')
        self._cancel()
        if self.pending:
            self.status.set('已停止自动刷新，请在读取完成后写入')
            return
        address, name = self.start + self.offset, self.kind.get()
        size = SCALAR_FORMATS[name][0]
        original = self.data[self.offset:self.offset+size]
        text = simpledialog.askstring('编辑内存', f'0x{address:08X}  ·  {name}  ·  小端序\n写入要求 CPU 暂停',
                                      initialvalue=self.value.get(), parent=self.app)
        if text is None:
            return
        try:
            new = encode_value(name, text)
        except ValueError as exc:
            self.status.set(str(exc))
            return
        if new == original:
            self.status.set('数值未变化')
            return
        prompt = f'将 {new.hex(" ").upper()} 写入 RAM 0x{address:08X}？\n原始字节  {original.hex(" ").upper()}'
        if messagebox.askokcancel('确认写入内存', prompt, parent=self.app, default='cancel') and self.app.connected and self.data:
            self.status.set('正在写入并校验…')
            self._submit('memory_write', address, new.hex(), original)

    def copy(self, event=None):
        if self.data:
            row = self.offset // 16 * 16
            self.clipboard_clear()
            self.clipboard_append(row_text(self.start + row, self.data[row:row+16]))
            self.status.set('已复制选中行')
        return 'break'

    def save(self):
        data = self.data
        if not data:
            self.status.set('请先读取内存')
            return
        path = filedialog.asksaveasfilename(parent=self.app, defaultextension='.bin',
                                             initialfile=f'0x{self.start:08X}.bin', filetypes=[('二进制内存转储', '*.bin')])
        if path:
            try:
                Path(path).write_bytes(data)
                self.status.set(f'已保存 {len(data)} 字节至 {path}')
            except OSError as exc:
                self.status.set(str(exc))
