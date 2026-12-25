"""统一的主题、底栏和 Agent 面板。"""
import json
import time
import tkinter as tk
from tkinter import ttk, filedialog
from sidebar_icons import make_icon

THEME = {'background': '#1e1e1e', 'panel': '#252526', 'editor': '#1e1e1e',
         'border': '#333333', 'text': '#cccccc', 'muted': '#a0a0a0',
         'accent': '#0078d4', 'hover': '#2a2d2e', 'selection': '#264f78'}
LIGHT_THEME = {'background': '#fafbfc', 'panel': '#fafbfc', 'editor': '#fafbfc',
               'border': '#e5e5e5', 'text': '#3b3b3b', 'muted': '#616161',
               'accent': '#0078d4', 'hover': '#e8e8e8', 'selection': '#add6ff'}
ACCENTS = {'蓝色': '#0078d4', '青色': '#008272', '紫色': '#7b61a8'}
DARK_ACCENTS = {'蓝色': '#3794ff', '青色': '#4ec9b0', '紫色': '#b180d7'}


class ShellComponents:
    def _apply_theme(self):
        self.palette = dict(LIGHT_THEME if self.theme_var.get() == '浅色' else THEME)
        self.palette.update(success='#258455' if self.theme_var.get()=='浅色' else '#49cc88',
                            danger='#b82734' if self.theme_var.get()=='浅色' else '#ff8078',
                            warning='#ae6500' if self.theme_var.get()=='浅色' else '#e5b35c')
        self._display_state = None
        self.pane_outline = '#cbd1d8' if self.theme_var.get() == '浅色' else '#41464d'
        accent_set = DARK_ACCENTS if self.theme_var.get() != '浅色' else ACCENTS
        self.palette['accent'] = accent_set.get(self.accent_var.get(), accent_set['蓝色'])
        self.configure(background=self.palette['background'])
        self.option_add('*Font', ('Microsoft YaHei UI', 9))
        self.option_add('*Menu.background', self.palette['panel'])
        self.option_add('*Menu.foreground', self.palette['text'])
        self.option_add('*Menu.activeBackground', self.palette['selection'])
        self.option_add('*Menu.activeForeground', self.palette['text'])
        self.option_add('*Menu.borderWidth', 0)
        self.option_add('*Menu.relief', 'flat')
        self.option_add('*TCombobox*Listbox.background', self.palette['panel'])
        self.option_add('*TCombobox*Listbox.foreground', self.palette['text'])
        self.option_add('*TCombobox*Listbox.selectBackground', self.palette['selection'])
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('.', background=self.palette['background'], foreground=self.palette['text'],
                        bordercolor=self.palette['border'], lightcolor=self.palette['border'],
                        darkcolor=self.palette['border'], troughcolor=self.palette['editor'],
                        font=('Microsoft YaHei UI', 9))
        style.configure('TFrame', background=self.palette['panel'])
        style.configure('Welcome.TLabel', background=self.palette['panel'], foreground=self.palette['text'])
        style.configure('WelcomeMuted.TLabel', background=self.palette['panel'], foreground=self.palette['muted'])
        style.configure('TButton', background=self.palette['panel'], foreground=self.palette['text'], borderwidth=0,
                        padding=(12, 6), focusthickness=1, focuscolor=self.palette['accent'])
        style.map('TButton', background=[('active', self.palette['hover']), ('pressed', self.palette['selection'])],
                  foreground=[('disabled', self.palette['muted']), ('pressed', self.palette['text'])])
        button_text = '#ffffff' if self.theme_var.get() == '浅色' else '#101820'
        style.configure('Accent.TButton', background=self.palette['accent'], foreground=button_text)
        style.map('Accent.TButton', background=[('disabled',self.palette['hover']),('active',self.palette['accent'])],
                  foreground=[('disabled',self.palette['muted']),('active',button_text)])
        style.configure('Stop.TButton',background='#b32939',foreground='#ffffff')
        style.map('Stop.TButton',background=[('disabled',self.palette['hover']),('active','#d33f4b')],
                  foreground=[('disabled',self.palette['muted'])])
        style.configure('Wave.TButton', padding=(8, 4))
        style.configure('Wave.Live.TButton', foreground=self.palette['accent'], padding=(8, 4))
        style.configure('Wave.TCombobox', padding=(4, 2))
        style.configure('TEntry', fieldbackground=self.palette['editor'], foreground=self.palette['text'],
                        insertcolor=self.palette['text'],
                        padding=5, borderwidth=1)
        style.map('TEntry', bordercolor=[('focus', self.palette['accent'])],
                  fieldbackground=[('disabled', self.palette['background'])])
        style.configure('TCombobox', fieldbackground=self.palette['editor'], background=self.palette['panel'],
                        foreground=self.palette['text'],
                        arrowcolor=self.palette['text'], padding=4, borderwidth=1)
        style.map('TCombobox', fieldbackground=[('readonly', self.palette['editor']),
                                                 ('disabled', self.palette['background'])],
                  foreground=[('readonly', self.palette['text'])], bordercolor=[('focus', self.palette['accent'])])
        style.configure('Treeview', rowheight=30, background=self.palette['editor'],
                        fieldbackground=self.palette['editor'], borderwidth=0,
                        font=('Consolas', 10))
        style.map('Treeview', background=[('selected', self.palette['selection'])],
                  foreground=[('selected', self.palette['text'])])
        style.configure('Memory.Treeview', rowheight=22, background=self.palette['editor'],
                        fieldbackground=self.palette['editor'], foreground=self.palette['text'],
                        borderwidth=0, font=('Consolas', 9))
        style.map('Memory.Treeview', background=[('selected', self.palette['selection'])],
                  foreground=[('selected', self.palette['text'])])
        style.map('Watch.Treeview', background=[], foreground=[])
        style.configure('Treeview.Heading', background=self.palette['panel'], foreground=self.palette['muted'],
                        relief='flat', borderwidth=0, padding=(10, 8),
                        font=('Microsoft YaHei UI', 9))
        style.map('Treeview.Heading', background=[('active', self.palette['hover'])])
        style.configure('TCheckbutton', indicatorbackground=self.palette['panel'],
                        indicatorforeground=self.palette['text'], focuscolor=self.palette['accent'])
        style.map('TCheckbutton', background=[('active', self.palette['background'])],
                  indicatorbackground=[('selected', self.palette['accent'])])
        style.configure('TScrollbar', background=self.palette['panel'], troughcolor=self.palette['background'],
                        arrowcolor=self.palette['muted'],
                        borderwidth=0, arrowsize=12)
        style.map('TScrollbar', background=[('active', self.palette['hover'])])
        style.configure('TPanedwindow', background=self.palette['background'])
        style.configure('TNotebook', background=self.palette['panel'], borderwidth=0)
        style.configure('TNotebook.Tab', background=self.palette['panel'], foreground=self.palette['muted'], padding=(8, 6))
        style.map('TNotebook.Tab', background=[('selected', self.palette['editor']), ('active', self.palette['hover'])],
                  foreground=[('selected', self.palette['text'])])
        style.configure('Sash', background=self.palette['background'], bordercolor=self.palette['background'],
                        sashthickness=4, gripcount=0)
        style.configure('TLabelframe', borderwidth=1, relief='solid')
        style.configure('TLabelframe.Label', foreground=self.palette['muted'])
        style.configure('Muted.TLabel', foreground=self.palette['muted'])
        style.configure('ConnectionDot.TLabel', foreground='#22c55e' if self.theme_var.get() != '浅色' else '#16803c')
        style.configure('Section.TLabel', foreground=self.palette['text'], font=('Microsoft YaHei UI', 10, 'bold'))
        style.configure('Sidebar.TFrame', background=self.palette['panel'])
        style.configure('BottomBar.TFrame', background=self.palette['background'])
        style.configure('BottomBar.TLabel', background=self.palette['background'], foreground=self.palette['muted'])
        style.configure('Workspace.TButton', background=self.palette['background'], foreground=self.palette['muted'],
                        padding=(12, 8), focusthickness=1, focuscolor=self.palette['accent'])
        style.map('Workspace.TButton', background=[('active', self.palette['hover'])],
                  foreground=[('active', self.palette['text'])])
        style.configure('Workspace.Active.TButton', background=self.palette['panel'], foreground=self.palette['accent'],
                        padding=(12, 8), focusthickness=1, focuscolor=self.palette['accent'])
        style.configure('Horizontal.TProgressbar', background=self.palette['accent'], borderwidth=0, thickness=3)

    def _draw_bottom_bar(self, event=None):
        canvas = getattr(self, 'info_row', None)
        if canvas is None or not canvas.winfo_exists():
            return
        self._schedule_bottom_bar_layout()

    def _schedule_bottom_bar_layout(self):
        canvas = getattr(self, 'info_row', None)
        if canvas is None or not canvas.winfo_exists() or self._bottom_layout_after is not None:
            return
        self._bottom_layout_after = canvas.after_idle(self._layout_bottom_bar)

    def _layout_bottom_bar(self):
        self._bottom_layout_after = None
        canvas = getattr(self, 'info_row', None)
        windows = getattr(self, '_bottom_windows', None)
        if canvas is None or not windows or not canvas.winfo_exists():
            return
        if not all(name in windows for name in ('quick_connect', 'status', 'connection', 'context')):
            return
        if not hasattr(self, 'context_info_frame') or not hasattr(self, 'connection_frame'):
            return
        width, height = canvas.winfo_width(), canvas.winfo_height()
        center_y = height // 2
        context_width = self.context_info_frame.winfo_reqwidth()
        connection_width = self.connection_frame.winfo_reqwidth()
        compact = width < context_width + connection_width + 200
        canvas.itemconfigure(windows['context'], state='hidden' if compact else 'normal')
        if compact:
            context_width = 0
        right_edge = width - 18
        context_left = right_edge - context_width
        connection_right = context_left - 14
        connection_left = connection_right - connection_width
        status_left = 98
        status_width = max(60, connection_left - status_left - 10)
        items = getattr(self, '_bottom_items', {})
        if 'agent' in items:
            canvas.coords(items['agent'], 31, center_y)
        canvas.coords(windows['quick_connect'], 70, center_y)
        canvas.coords(windows['status'], status_left + status_width / 2, center_y)
        canvas.itemconfigure(windows['status'], width=status_width)
        canvas.coords(windows['connection'], connection_right, center_y)
        canvas.coords(windows['context'], right_edge, center_y)
        for window in windows.values():
            canvas.tag_raise(window)

    def _update_agent_indicator(self):
        broker = getattr(self, 'agent_broker', None)
        current, entries, clients = broker.snapshot() if broker and hasattr(broker,'snapshot') else ('',(),0)
        paused = getattr(broker,'paused',False)
        connected = bool(broker and not paused and (current or clients or
                         (broker.last_client_activity and time.monotonic()-broker.last_client_activity < 30)))
        icon_state = (connected, self.palette['muted'])
        if icon_state != self._agent_icon_state:
            name = 'agent-active' if connected else 'agent'
            self._agent_activity_icon = make_icon(self, name, self.palette['muted'])
            self.info_row.itemconfigure(self._bottom_items['agent'], image=self._agent_activity_icon)
            self._agent_icon_state = icon_state
        state = '接入已暂停' if paused else 'Agent 已连接' if connected else '等待 Agent 接入'
        if current:
            state = '执行中 · '+current
        elif clients and not paused:
            state += f' · {clients} 个会话'
        if hasattr(self,'agent_log') and getattr(self,'_agent_log_cache',None) != entries:
            self._agent_log_cache = entries
            self.agent_log.delete(0,'end')
            for entry in entries:
                self.agent_log.insert('end',entry)
        if hasattr(self, 'agent_status_var'):
            port = f' \u00b7 \u672c\u673a\u7aef\u53e3 {broker.endpoint["port"]}' if broker else ''
            if self.agent_status_var.get() != state + port:
                self.agent_status_var.set(state + port)
        if hasattr(self, 'right_agent_var') and self.right_agent_var.get() != state:
            self.right_agent_var.set(state)

    def show_agent(self):
        if 'agent' not in self.config_panels:
            body = self._create_config_panel('agent', 'Agent')
            ttk.Label(body, text='MCP \u63a5\u5165\u4e0e\u672c\u673a\u8c03\u8bd5\u4f1a\u8bdd\u72b6\u6001',
                      style='Muted.TLabel', wraplength=260).pack(anchor='w', pady=(0, 12))
            self.agent_status_var = tk.StringVar()
            broker = self.agent_broker
            if broker:
                for field,label in [('read_only','仅允许读取'),('paused','暂停新请求')]:
                    flag = tk.BooleanVar(value=getattr(broker,field))
                    toggle = ttk.Checkbutton(body,text=label,variable=flag,
                        command=lambda f=field,v=flag:setattr(broker,f,v.get()))
                    toggle.flag = flag
                    toggle.pack(anchor='w',pady=3)
                ttk.Button(body,text='取消当前和排队的采集',command=self.worker.cancel_capture).pack(fill='x',pady=4)
                ttk.Label(body,text='最近操作',style='Muted.TLabel').pack(anchor='w',pady=6)
                self.agent_log = tk.Listbox(body,height=8,width=16,relief='flat',borderwidth=0,
                    bg=self.palette['editor'], fg=self.palette['text'],font=('Consolas',9))
                self.agent_log.pack(fill='x',pady=(0,8))
            ttk.Label(body, textvariable=self.agent_status_var, wraplength=260).pack(anchor='w', pady=(0, 12))
            ttk.Button(body, text='\u590d\u5236 MCP \u914d\u7f6e', command=self.copy_agent_config).pack(fill='x', pady=4)
            ttk.Button(body, text='\u5bfc\u51fa\u914d\u7f6e\u4e0e Skill', command=self.export_agent_config).pack(fill='x', pady=4)
        self._update_agent_indicator()
        self.show_config('agent')

    def copy_agent_config(self):
        from agent_transport import client_configs
        self.clipboard_clear()
        self.clipboard_append(json.dumps(client_configs()['mcp.json'], ensure_ascii=False, indent=2))
        self.status_var.set('MCP 配置已复制')

    def export_agent_config(self):
        from agent_transport import export_configs
        folder = filedialog.askdirectory(title='导出 Agent 接入配置')
        if folder:
            try:
                self.status_var.set('已导出：' + export_configs(folder))
            except OSError as exc:
                self.status_var.set(f'导出失败：{exc}')
