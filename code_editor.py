"""ChipView 源码编辑、查找替换与 MDK5 构建。"""

import hashlib
import keyword
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from mdk5_build import build_command

EDITOR_KEYWORDS = ('auto break case char const continue default do double else enum extern float for if int long '
                   'register return short signed sizeof static struct switch typedef union unsigned void volatile while '
                   'class namespace public private protected template typename using virtual constexpr nullptr new delete '
                   'bool true false try catch throw include define ifdef ifndef endif')
EDITOR_PATTERNS = {
    'c': re.compile(r'(?P<preprocessor>^[ \t]*#.*)|(?P<comment>//.*|/\*[\s\S]*?(?:\*/|\Z))|'
                    r'(?P<string>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')|'
                    r'(?P<number>\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[uUlLfF]*\b)|'
                    rf'(?P<keyword>\b(?:{"|".join(EDITOR_KEYWORDS.split())})\b)|'
                    r'(?P<function>\b[A-Za-z_]\w*(?=\s*\())', re.MULTILINE),
    'py': re.compile(r'(?P<comment>#.*)|(?P<string>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')|'
                     r'(?P<number>\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[jJ]?\b)|'
                     r'(?P<keyword>\b(?:and|as|assert|async|await|break|class|continue|def|del|elif|else|except|'
                     r'False|finally|for|from|global|if|import|in|is|lambda|None|nonlocal|not|or|pass|raise|'
                     r'return|True|try|while|with|yield)\b)|(?P<function>\b[A-Za-z_]\w*(?=\s*\())')}


class CodeEditor:
    def _build_editor(self, body):
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        self.editor_font_size = 11
        self._editor_icons = {}
        self._find_after = None
        self._editor_tools = tools = ttk.Frame(body, padding=(8, 3))
        tools.grid(row=0, column=0, sticky='ew')
        tools.columnconfigure(0, weight=1)
        self.editor_path_var = tk.StringVar()
        path_label = ttk.Label(tools, textvariable=self.editor_path_var, style='Muted.TLabel',
                               width=1, anchor='w', cursor='hand2', compound='left')
        path_label.grid(row=0, column=0, sticky='ew')
        path_label.bind('<Button-1>', lambda _: self.quick_open())
        self._bind_sidebar_tooltip(path_label, '快速打开  Ctrl+P')
        self._editor_icons[path_label] = ('editor', 16, 'accent')
        for i, (icon, hint, action) in enumerate((
                ('explorer', '打开源文件  Ctrl+O', self.open_editor_file),
                ('save', '保存  Ctrl+S', self.save_editor_file),
                ('search', '查找  Ctrl+F  /  替换  Ctrl+H', self.focus_editor_find)), 1):
            self._editor_button(tools, icon, hint, action).grid(row=0, column=i)
        build = self._editor_button(tools, 'build', '构建  Ctrl+Shift+B', self.build_mdk5, ' 构建')
        build.grid(row=0, column=4, padx=(6, 0))
        self._build_editor_find(body)
        self.editor_tabs = ttk.Notebook(body, style='Source.TNotebook', width=1, height=1)
        self.editor_tabs.grid(row=2, column=0, sticky='nsew')
        self.editor_tabs.bind('<<NotebookTabChanged>>', self._editor_tab_changed)
        self.editor_tabs.bind('<Button-1>', self._editor_tab_click)
        self.editor_tabs.bind('<Button-2>', self._editor_tab_click)
        self._editor_empty = empty = ttk.Frame(body)
        empty.grid(row=0, column=0, rowspan=3, sticky='nsew')
        actions = ttk.Frame(empty)
        actions.place(relx=0.5, rely=0.45, anchor='center')
        title = ttk.Label(actions, text='  源码编辑器', compound='left',
                          font=('Microsoft YaHei UI', 16, 'bold'))
        title.grid(row=0, column=0, columnspan=2, pady=(0, 18))
        self._editor_icons[title] = ('editor', 32, 'accent')
        for i, (label, shortcut, action) in enumerate((
                ('打开源文件', 'Ctrl+O', self.open_editor_file),
                ('快速打开', 'Ctrl+P', self.quick_open),
                ('命令面板', 'Ctrl+Shift+P', self.command_palette)), 1):
            ttk.Button(actions, text=label, style='Tool.TButton', command=action).grid(
                row=i, column=0, sticky='w', pady=4)
            key = ttk.Label(actions, text=shortcut, style='Muted.TLabel', cursor='hand2')
            key.grid(row=i, column=1, sticky='e', padx=(50, 6))
            key.bind('<Button-1>', lambda _, fn=action: fn())
        self._build_editor_output(body)
        self._apply_editor_theme()
        self.bind('<Control-o>', lambda _: self.open_editor_file(), add='+')
        commands = {
            '<Control-s>': self.save_editor_file, '<Control-Shift-S>': self.save_all_editor_files,
            '<Control-f>': self.focus_editor_find, '<Control-h>': lambda: self.focus_editor_find(replace=True),
            '<Control-w>': self.close_active_editor, '<Control-g>': self.go_to_editor_line,
            '<Control-Shift-B>': self.build_mdk5, '<Control-j>': self.toggle_build_output,
            '<F3>': self.find_editor_text, '<Shift-F3>': lambda: self.find_editor_text(reverse=True),
            '<Control-Tab>': lambda: self.cycle_editor_tab(1),
            '<Control-Shift-Tab>': lambda: self.cycle_editor_tab(-1),
        }
        for chord, action in commands.items():
            self.bind(chord, lambda event, fn=action: self._editor_command(event, fn), add='+')

    def _editor_command(self, event, action):
        if self.workspace_name == 'editor':
            action()
            return 'break'

    def _editor_button(self, parent, icon, hint, action, label=''):
        button = ttk.Button(parent, text=label, compound='left', command=action, style='Tool.TButton')
        self._editor_icons[button] = (icon, 16, 'text')
        self._bind_sidebar_tooltip(button, hint)
        return button

    def _build_editor_find(self, body):
        self._editor_find = bar = ttk.Frame(body, padding=(8, 2, 8, 6))
        bar.columnconfigure(1, weight=1)
        self.editor_find_var = tk.StringVar()
        self.editor_replace_var = tk.StringVar()
        self.editor_match_case = tk.BooleanVar()
        self.editor_find_status = tk.StringVar()
        self._find_toggle = self._editor_button(bar, 'chevron-down', '显示或隐藏替换  Ctrl+H',
                                                  self._toggle_editor_replace)
        self._find_toggle.grid(row=0, column=0)
        self.editor_find_entry = entry = ttk.Entry(bar, textvariable=self.editor_find_var, width=12)
        entry.grid(row=0, column=1, sticky='ew', padx=4)
        entry.bind('<Return>', lambda _: self.find_editor_text())
        entry.bind('<Shift-Return>', lambda _: self.find_editor_text(reverse=True))
        entry.bind('<Escape>', self.close_editor_find)
        ttk.Label(bar, textvariable=self.editor_find_status, style='Muted.TLabel', width=11,
                  anchor='center').grid(row=0, column=2)
        ttk.Checkbutton(bar, text='区分大小写', variable=self.editor_match_case).grid(row=0, column=3, padx=4)
        for i, (icon, hint, action) in enumerate((
                ('chevron-up', '上一个  Shift+F3', lambda: self.find_editor_text(reverse=True)),
                ('chevron-down', '下一个  F3', self.find_editor_text),
                ('close', '关闭查找  Esc', self.close_editor_find)), 4):
            self._editor_button(bar, icon, hint, action).grid(row=0, column=i)
        self.editor_replace_entry = replace = ttk.Entry(bar, textvariable=self.editor_replace_var, width=12)
        replace.grid(row=1, column=1, sticky='ew', padx=4, pady=(4, 0))
        replace.bind('<Return>', lambda _: self.replace_editor_text())
        replace.bind('<Escape>', self.close_editor_find)
        ttk.Button(bar, text='替换', command=self.replace_editor_text).grid(row=1, column=2, pady=(4, 0))
        ttk.Button(bar, text='全部替换', command=lambda: self.replace_editor_text(all_matches=True)).grid(
            row=1, column=3, pady=(4, 0))
        self.editor_find_var.trace_add('write', self._schedule_editor_find)
        self.editor_match_case.trace_add('write', self._schedule_editor_find)

    def _build_editor_output(self, body):
        ttk.Separator(body).grid(row=3, column=0, sticky='ew')
        footer = ttk.Frame(body, padding=(8, 2))
        footer.grid(row=4, column=0, sticky='ew')
        self._output_toggle = self._editor_button(
            footer, 'chevron-up', '切换构建输出  Ctrl+J', self.toggle_build_output, ' 构建输出')
        self._output_toggle.pack(side='left')
        self.editor_status_var = tk.StringVar()
        ttk.Label(footer, textvariable=self.editor_status_var, style='Muted.TLabel', anchor='e').pack(
            side='right', fill='x', expand=True)
        self._editor_output = tray = ttk.Frame(body, padding=(8, 3, 8, 5))
        tray.columnconfigure(1, weight=1)
        ttk.Label(tray, text='UV4.exe', style='Muted.TLabel').grid(row=0, column=0, padx=(4, 8))
        ttk.Entry(tray, textvariable=self.uv4_var).grid(row=0, column=1, sticky='ew')
        ttk.Button(tray, text='选择', command=self.choose_uv4).grid(row=0, column=2, padx=(6, 0))
        self.build_output = tk.Text(tray, height=7, width=1, wrap='none', state='disabled',
                                    font=('Consolas', 10), relief='flat', padx=8, pady=5)
        self.build_output.grid(row=1, column=0, columnspan=3, sticky='nsew', pady=(5, 0))
        ybar = ttk.Scrollbar(tray, orient='vertical', command=self.build_output.yview)
        ybar.grid(row=1, column=3, sticky='ns')
        xbar = ttk.Scrollbar(tray, orient='horizontal', command=self.build_output.xview)
        xbar.grid(row=2, column=0, columnspan=3, sticky='ew')
        self.build_output.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)

    def toggle_build_output(self, visible=None):
        if visible is None:
            visible = not self._editor_output.winfo_manager()
        if visible:
            self._editor_output.grid(row=5, column=0, sticky='ew')
        else:
            self._editor_output.grid_remove()
        self._set_editor_chevron(self._output_toggle, 'down' if visible else 'up')

    def _set_editor_chevron(self, widget, direction):
        self._editor_icons[widget] = ('chevron-' + direction, 16, 'text')
        widget.configure(image=self.icon(*self._editor_icons[widget]))

    def choose_uv4(self):
        path = filedialog.askopenfilename(parent=self, title='选择 Keil UV4.exe',
                                          filetypes=[('UV4.exe', 'UV4.exe'), ('可执行文件', '*.exe')])
        if path:
            self.uv4_var.set(path)

    def open_editor_file(self):
        path = filedialog.askopenfilename(parent=self, title='打开源码文件',
                                          filetypes=[('源码', '*.c *.h *.cpp *.hpp *.s *.asm *.py *.txt'), ('所有文件', '*.*')])
        if path:
            self._open_editor_path(Path(path))

    def _open_editor_path(self, path):
        path = Path(path).resolve()
        if path in self._editor_documents:
            self.editor_tabs.select(self._editor_documents[path]['frame'])
            self.show_config('editor')
            self._editor_documents[path]['text'].focus_set()
            return
        try:
            raw = path.read_bytes()
            if b'\x00' in raw:
                self.status_var.set(f'文件包含二进制数据，无法作为源码打开 · {path.name}')
                return
            encoding = 'utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'
            newline = '\r\n' if b'\r\n' in raw else '\n'
            try:
                content = raw.decode(encoding)
            except UnicodeDecodeError:
                encoding = 'gb18030'
                content = raw.decode(encoding)
        except (OSError, UnicodeError) as exc:
            self.status_var.set(f'无法读取源码：{exc}')
            return
        frame = ttk.Frame(self.editor_tabs)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        gutter = tk.Canvas(frame, width=48, background=self.palette['panel'], highlightthickness=0)
        gutter.grid(row=0, column=0, sticky='ns')
        editor = tk.Text(frame, wrap='none', undo=True, width=1, height=1, exportselection=False,
                         font=('Consolas', self.editor_font_size), relief='flat', highlightthickness=0,
                         borderwidth=0, padx=8, pady=6, spacing1=2, spacing3=1)
        editor.grid(row=0, column=1, sticky='nsew')
        ybar = ttk.Scrollbar(frame, orient='vertical', command=editor.yview)
        ybar.grid(row=0, column=2, sticky='ns')
        xbar = ttk.Scrollbar(frame, orient='horizontal', command=editor.xview)
        xbar.grid(row=1, column=1, sticky='ew')
        editor.configure(yscrollcommand=lambda *args, p=path: self._editor_scroll(p, *args), xscrollcommand=xbar.set)
        editor.insert('1.0', content.replace('\r\n', '\n'))
        editor.mark_set('insert', '1.0')
        editor.edit_reset()
        editor.edit_modified(False)
        self._editor_empty.grid_remove()
        self.editor_tabs.add(frame, text=path.name + '  ')
        self._editor_documents[path] = {'frame': frame, 'text': editor, 'gutter': gutter, 'ybar': ybar,
                                        'encoding': encoding, 'newline': newline, 'dirty': False,
                                        'digest': hashlib.sha256(raw).digest(), 'refresh_after': None}
        editor.bind('<<Modified>>', lambda event, p=path: self._editor_modified(p))
        editor.bind('<KeyRelease>', lambda event, p=path: self._schedule_editor_refresh(p), add='+')
        editor.bind('<ButtonRelease-1>', lambda event, p=path: self._schedule_editor_refresh(p), add='+')
        editor.bind('<Configure>', lambda event, p=path: self._schedule_editor_refresh(p), add='+')
        editor.bind('<Return>', lambda event, p=path: self._editor_newline(p))
        editor.bind('<Tab>', lambda event, p=path: self._editor_indent(p))
        editor.bind('<Shift-Tab>', lambda event, p=path: self._editor_indent(p, reverse=True))
        editor.bind('<Control-MouseWheel>', lambda event, p=path: self._zoom_editor(p, event))
        editor.bind('<Control-space>', lambda event, p=path: self.show_editor_completions(p))
        editor.bind('<Control-slash>', lambda _: self._comment_editor_lines(path))
        editor.bind('<Control-h>', lambda _: self.focus_editor_find(replace=True))
        editor.bind('<Escape>', self.close_editor_find)
        for key, direction in (('Up', -1), ('Down', 1)):
            editor.bind(f'<Alt-{key}>', lambda _, d=direction: self._move_editor_lines(path, d))
            editor.bind(f'<Alt-Shift-{key}>', lambda _, d=direction: self._move_editor_lines(path, d, copy=True))
        gutter.bind('<Button-1>', lambda event, p=path: self._editor_gutter_click(p, event))
        self.editor_tabs.select(frame)
        self.show_config('editor')
        self._style_editor_document(self._editor_documents[path])
        editor.focus_set()
        self._schedule_editor_refresh(path)

    def _apply_editor_theme(self):
        if not hasattr(self, '_editor_icons'):
            return
        for widget, icon in self._editor_icons.items():
            widget.configure(image=self.icon(*icon))
        # 使用独立元素让标签关闭区域和文件名各自响应鼠标事件。
        style = ttk.Style(self)
        if 'Source.close' not in style.element_names():
            self._tab_close_icon = self.icon('close', 13, 'muted').copy()
            style.element_create('Source.close', 'image', self._tab_close_icon)
        else:
            image = self.icon('close', 13, 'muted')
            self.tk.call(str(self._tab_close_icon), 'copy', str(image), '-compositingrule', 'set')
        style.layout('Source.TNotebook.Tab', [
            ('Notebook.tab', {'sticky': 'nsew', 'children': [
                ('Notebook.padding', {'sticky': 'nsew', 'children': [
                    ('Notebook.label', {'side': 'left', 'sticky': 'w'}),
                    ('Source.close', {'side': 'right', 'sticky': 'e'})]})]})])
        for document in self._editor_documents.values():
            self._style_editor_document(document)
        self.build_output.configure(background=self.palette['editor'], foreground=self.palette['text'],
                                    selectbackground=self.palette['selection'], selectforeground=self.palette['text'])

    def _style_editor_document(self, document):
        colors = {'keyword': '#c5a5ff', 'preprocessor': '#f294b7', 'string': '#ffc38e',
                  'comment': '#8497a5', 'number': '#75d9c0', 'function': '#8fc8ff'}
        if self.theme_var.get() == '浅色':
            colors.update(keyword='#7d37ac', preprocessor='#a02d61', string='#9c460d',
                          comment='#536f62', number='#007460', function='#0b61aa')
        editor = document['text']
        editor.configure(background=self.palette['editor'], foreground=self.palette['text'],
                         insertbackground=self.palette['accent'], selectforeground=self.palette['text'],
                         selectbackground=self.palette['selection'], inactiveselectbackground=self.palette['selection'])
        document['gutter'].configure(background=self.palette['editor'])
        for name, color in colors.items():
            editor.tag_configure(f'syntax_{name}', foreground=color)
        editor.tag_configure('current_line', background=self.palette['panel'])
        editor.tag_lower('current_line')
        editor.tag_configure('search_result', underline=True, underlinefg=self.palette['accent'])
        editor.tag_raise('sel')
        self._draw_editor_gutter(document)

    def _editor_scroll(self, path, *args):
        document = self._editor_documents.get(path)
        if not document:
            return
        document['ybar'].set(*args)
        self._draw_editor_gutter(document)
        self._schedule_editor_refresh(path)

    def _draw_editor_gutter(self, document):
        editor, gutter = document['text'], document['gutter']
        last_line = int(editor.index('end-1c').split('.')[0])
        digits = len(str(max(1, last_line)))
        width = max(42, int(self.tk.call('font', 'measure', ('Consolas', 9), '9' * digits)) + 16)
        if int(gutter.cget('width')) != width:
            gutter.configure(width=width)
        gutter.delete('all')
        index = editor.index('@0,0')
        current_line = int(editor.index('insert').split('.')[0])
        while True:
            line = int(index.split('.')[0])
            info = editor.dlineinfo(index)
            if info is None or line > last_line:
                break
            color = self.palette['accent'] if line == current_line else self.palette['muted']
            gutter.create_text(width - 8, info[1] + info[3] / 2, text=str(line), anchor='e',
                               fill=color, font=('Consolas', 9))
            next_index = editor.index(f'{line}.0 +1line')
            if editor.compare(next_index, '>=', 'end'):
                break
            index = next_index

    def _schedule_editor_refresh(self, path):
        document = self._editor_documents.get(path)
        if document and document['refresh_after'] is None:
            document['refresh_after'] = self.after(20, lambda: self._refresh_editor_view(path))

    def _refresh_editor_view(self, path):
        document = self._editor_documents.get(path)
        if not document:
            return
        document['refresh_after'] = None
        if self._active_editor_path() != path:
            return
        editor = document['text']
        suffix = path.suffix.lower()
        language = {'.c': 'C', '.h': 'C', '.cpp': 'C++', '.hpp': 'C++', '.cc': 'C++', '.hh': 'C++',
                    '.py': 'Python', '.s': 'Assembly', '.asm': 'Assembly'}.get(suffix, 'Text')
        pattern = EDITOR_PATTERNS.get({'C': 'c', 'C++': 'c', 'Python': 'py'}.get(language))
        top = int(editor.index('@0,0').split('.')[0])
        bottom = int(editor.index(f'@0,{editor.winfo_height()}').split('.')[0])
        start, end = document.get('highlighted', (0, 0))
        if top < start or bottom > end:
            start, end = max(1, top - 40), bottom + 20
            document['highlighted'] = (start, end)
            first, last = f'{start}.0', f'{end}.end'
            text = editor.get(first, last)
            # 按标记合并调用，移动光标时复用当前可见区的高亮。
            if pattern:
                groups = {tag: [] for tag in pattern.groupindex}
                for match in pattern.finditer(text):
                    groups[match.lastgroup].extend((f'{first}+{match.start()}c', f'{first}+{match.end()}c'))
                for tag, indexes in groups.items():
                    name = 'syntax_' + tag
                    editor.tag_remove(name, first, last)
                    if indexes:
                        editor.tag_add(name, *indexes)
            editor.tag_remove('search_result', '1.0', 'end')
            if self._editor_find.winfo_manager() and self.editor_find_var.get():
                hits = [f'{first}+{pos}c' for m in self._find_pattern().finditer(text) for pos in m.span()]
                if hits:
                    editor.tag_add('search_result', *hits)
        line, column = map(int, editor.index('insert').split('.'))
        editor.tag_remove('current_line', '1.0', 'end')
        editor.tag_add('current_line', f'{line}.0', f'{line}.end+1c')
        newline = 'CRLF' if document['newline'] == '\r\n' else 'LF'
        self.editor_status_var.set(f'Ln {line}, Col {column + 1}     空格 4     {document["encoding"].upper()}'
                                   f'     {newline}     {language}')
        self._draw_editor_gutter(document)

    def _editor_tab_changed(self, event=None):
        self._close_editor_completion()
        path = self._active_editor_path()
        if path:
            display = path
            if self.project_root and path.is_relative_to(self.project_root):
                display = path.relative_to(self.project_root)
            self.editor_path_var.set('  ' + '   ›   '.join(display.parts[-4:]))
            self._editor_documents[path]['text'].focus_set()
            self._schedule_editor_refresh(path)
            self._schedule_editor_find()

    def _editor_tab_click(self, event):
        element = self.editor_tabs.identify(event.x, event.y)
        if element == 'Source.close' or (element and event.num == 2):
            self.editor_tabs.select(f'@{event.x},{event.y}')
            return self.close_active_editor()

    @staticmethod
    def _editor_line_range(editor):
        selected = editor.tag_ranges('sel')
        first, last = selected or (editor.index('insert'),) * 2
        start = int(str(first).split('.')[0])
        end = int(str(last).split('.')[0])
        if end > start and str(last).endswith('.0'):
            end -= 1
        return start, end

    @staticmethod
    def _select_editor_lines(editor, start, end):
        editor.tag_remove('sel', '1.0', 'end')
        editor.tag_add('sel', f'{start}.0', f'{end}.end')
        editor.mark_set('insert', f'{end}.end')
        editor.see('insert')

    def _comment_editor_lines(self, path):
        editor = self._editor_documents[path]['text']
        first, last = self._editor_line_range(editor)
        marker = {'.py': '#', '.s': ';', '.asm': ';'}.get(path.suffix.lower(), '//')
        lines = editor.get(f'{first}.0', f'{last}.end').split('\n')
        width = min((len(s) - len(s.lstrip()) for s in lines if s.strip()), default=0)
        uncomment = all(s.lstrip().startswith(marker) for s in lines if s.strip()) and any(s.strip() for s in lines)
        for i, line in enumerate(lines):
            if not line.strip() and first != last:
                continue
            if uncomment:
                lines[i] = re.sub(r'^(\s*)' + marker + ' ?', r'\1', line)
            else:
                lines[i] = line[:width] + marker + ' ' + line[width:]
        editor.replace(f'{first}.0', f'{last}.end', '\n'.join(lines))
        self._select_editor_lines(editor, first, last)
        return 'break'

    def _move_editor_lines(self, path, direction, copy=False):
        editor = self._editor_documents[path]['text']
        first, last = self._editor_line_range(editor)
        block = editor.get(f'{first}.0', f'{last}.end')
        if copy:
            editor.insert(f'{last}.end', '\n' + block)
            shift = last - first + 1 if direction > 0 else 0
        elif direction < 0 and first > 1:
            prefix = editor.get(f'{first-1}.0', f'{first-1}.end')
            editor.replace(f'{first-1}.0', f'{last}.end', block + '\n' + prefix)
            shift = -1
        elif direction > 0 and editor.compare(f'{last+1}.0', '<', 'end'):
            suffix = editor.get(f'{last+1}.0', f'{last+1}.end')
            editor.replace(f'{first}.0', f'{last+1}.end', suffix + '\n' + block)
            shift = 1
        else:
            return 'break'
        self._select_editor_lines(editor, first + shift, last + shift)
        return 'break'

    def _editor_newline(self, path):
        document = self._editor_documents.get(path)
        if not document:
            return
        editor = document['text']
        line = editor.get('insert linestart', 'insert')
        indent = re.match(r'[ \t]*', line).group(0)
        extra = '    ' if line.rstrip().endswith('{') or (path.suffix.lower() == '.py' and line.rstrip().endswith(':')) else ''
        editor.edit_separator()
        if editor.tag_ranges('sel'):
            editor.delete('sel.first', 'sel.last')
        editor.insert('insert', '\n' + indent + extra)
        editor.see('insert')
        self._schedule_editor_refresh(path)
        return 'break'

    def _editor_indent(self, path, reverse=False):
        document = self._editor_documents.get(path)
        if not document:
            return 'break'
        editor = document['text']
        if not editor.tag_ranges('sel'):
            if not reverse:
                editor.insert('insert', '    ')
            return 'break'
        first, last = editor.index('sel.first'), editor.index('sel.last')
        first_line, last_line = int(first.split('.')[0]), int(last.split('.')[0])
        if last.endswith('.0') and last_line > first_line:
            last_line -= 1
        editor.edit_separator()
        for line in range(last_line, first_line - 1, -1):
            start = f'{line}.0'
            if reverse:
                prefix = editor.get(start, f'{line}.0 +4c')
                remove = len(prefix) - len(prefix.lstrip(' '))
                if prefix.startswith('\t'):
                    remove = 1
                if remove:
                    editor.delete(start, f'{start} +{remove}c')
            else:
                editor.insert(start, '    ')
        editor.tag_remove('sel', '1.0', 'end')
        end = f'{last_line}.end'
        editor.tag_add('sel', f'{first_line}.0', end)
        editor.mark_set('insert', end)
        self._schedule_editor_refresh(path)
        return 'break'

    def _editor_gutter_click(self, path, event):
        document = self._editor_documents.get(path)
        if not document:
            return 'break'
        editor = document['text']
        line = int(editor.index(f'@0,{event.y}').split('.')[0])
        editor.tag_remove('sel', '1.0', 'end')
        editor.tag_add('sel', f'{line}.0', f'{line}.end +1c')
        editor.mark_set('insert', f'{line}.end')
        editor.focus_set()
        return 'break'

    def _zoom_editor(self, path, event):
        self.editor_font_size = max(8, min(24, self.editor_font_size + (1 if event.delta > 0 else -1)))
        for document in self._editor_documents.values():
            document['text'].configure(font=('Consolas', self.editor_font_size))
        return 'break'

    def focus_editor_find(self, event=None):
        if not self._editor_documents:
            return 'break'
        self.show_config('editor')
        self.editor_find_entry.focus_set()
        self.editor_find_entry.selection_range(0, 'end')
        return 'break'

    def find_editor_text(self, reverse=False):
        path = self._active_editor_path()
        if not path or not self.editor_find_var.get():
            return 'break'
        editor = self._editor_documents[path]['text']
        term = self.editor_find_var.get()
        if reverse:
            start = editor.index('sel.first') if editor.tag_ranges('sel') else editor.index('insert')
            found = editor.search(term, start, stopindex='1.0', backwards=True, nocase=True)
            if not found:
                found = editor.search(term, 'end-1c', stopindex='1.0', backwards=True, nocase=True)
        else:
            start = editor.index('sel.last') if editor.tag_ranges('sel') else editor.index('insert')
            found = editor.search(term, start, stopindex='end', nocase=True)
            if not found:
                found = editor.search(term, '1.0', stopindex=start, nocase=True)
        if found:
            end = f'{found}+{len(term)}c'
            editor.tag_remove('sel', '1.0', 'end')
            editor.tag_add('sel', found, end)
            editor.mark_set('insert', found if reverse else end)
            editor.see(found)
            editor.focus_set()
        else:
            self.status_var.set(f'未找到：{term}')
        return 'break'

    def go_to_editor_line(self, event=None):
        path = self._active_editor_path()
        if not path:
            return 'break'
        editor = self._editor_documents[path]['text']
        last_line = int(editor.index('end-1c').split('.')[0])
        line = simpledialog.askinteger('转到行', f'行号（1～{last_line}）', parent=self,
                                       minvalue=1, maxvalue=last_line)
        if line:
            editor.mark_set('insert', f'{line}.0')
            editor.see('insert')
            editor.focus_set()
            self._schedule_editor_refresh(path)
        return 'break'

    def cycle_editor_tab(self, direction):
        tabs = self.editor_tabs.tabs()
        if tabs:
            index = tabs.index(self.editor_tabs.select())
            self.editor_tabs.select(tabs[(index + direction) % len(tabs)])
        return 'break'

    def close_active_editor(self, event=None):
        self._close_editor_completion()
        path = self._active_editor_path()
        if path:
            document = self._editor_documents[path]
            if document['dirty']:
                answer = messagebox.askyesnocancel('关闭文件', f'保存对 {path.name} 的更改？', parent=self)
                if answer is None:
                    return 'break'
                if answer and not self.save_editor_file(path):
                    return 'break'
            self.editor_tabs.forget(document['frame'])
            callback = document.get('refresh_after')
            if callback:
                self.after_cancel(callback)
            del self._editor_documents[path]
            next_path = self._active_editor_path()
            if next_path:
                self._schedule_editor_refresh(next_path)
            else:
                self.editor_status_var.set('Ln 1, Col 1')
        return 'break'

    def show_editor_completions(self, path):
        document = self._editor_documents.get(path)
        if not document:
            return 'break'
        editor = document['text']
        prefix_match = re.search(r'[A-Za-z_]\w*$', editor.get('insert linestart', 'insert'))
        if not prefix_match:
            return 'break'
        prefix = prefix_match.group(0)
        words = set(EDITOR_KEYWORDS.split())
        words.update(keyword.kwlist)
        words.update(re.findall(r'\b[A-Za-z_]\w*\b', editor.get('1.0', 'end-1c')))
        for opened in self._editor_documents.values():
            other = opened['text']
            if other is not editor:
                words.update(re.findall(r'\b[A-Za-z_]\w*\b', other.get('1.0', 'end-1c')))
        if self.symbols:
            words.update(name.split('::')[-1].split('@')[0] for name in self.symbols.variables)
        choices = [word for word in sorted(words, key=str.lower)
                   if word.lower().startswith(prefix.lower()) and word.lower() != prefix.lower()][:20]
        if not choices:
            return 'break'
        self._close_editor_completion()
        box = editor.bbox('insert')
        if box is None:
            return 'break'
        popup = tk.Toplevel(self)
        popup.wm_overrideredirect(True)
        popup.configure(background=self.palette['border'])
        x = editor.winfo_rootx() + box[0]
        y = editor.winfo_rooty() + box[1] + box[3]
        listing = tk.Listbox(popup, height=min(9, len(choices)), width=28, exportselection=False,
                             background=self.palette['panel'], foreground=self.palette['text'],
                             selectbackground=self.palette['selection'], selectforeground=self.palette['text'],
                             highlightthickness=0, borderwidth=0, font=('Consolas', 10))
        listing.pack(padx=1, pady=1)
        for choice in choices:
            listing.insert('end', choice)
        popup.update_idletasks()
        x = min(x, popup.winfo_screenwidth() - popup.winfo_reqwidth())
        if y + popup.winfo_reqheight() > popup.winfo_screenheight():
            y = max(0, editor.winfo_rooty() + box[1] - popup.winfo_reqheight())
        popup.geometry(f'+{max(0, x)}+{max(0, y)}')
        listing.selection_set(0)
        listing.activate(0)
        self._editor_completion = (popup, listing, editor, prefix)
        listing.bind('<Return>', self.accept_editor_completion)
        listing.bind('<Tab>', self.accept_editor_completion)
        listing.bind('<Double-Button-1>', self.accept_editor_completion)
        listing.bind('<Escape>', self.close_editor_completion)
        listing.bind('<FocusOut>', lambda _: self.after_idle(self._dismiss_editor_completion))
        listing.focus_set()
        return 'break'

    def accept_editor_completion(self, event=None):
        state = getattr(self, '_editor_completion', None)
        if not state:
            return 'break'
        popup, listing, editor, prefix = state
        selected = listing.curselection()
        if selected:
            word = listing.get(selected[0])
            editor.delete(f'insert-{len(prefix)}c', 'insert')
            editor.insert('insert', word)
            editor.focus_set()
            path = self._active_editor_path()
            if path:
                self._schedule_editor_refresh(path)
        self._close_editor_completion()
        return 'break'

    def close_editor_completion(self, event=None):
        self._close_editor_completion()
        path = self._active_editor_path()
        if path:
            self._editor_documents[path]['text'].focus_set()
        return 'break'

    def _close_editor_completion(self):
        state = getattr(self, '_editor_completion', None)
        self._editor_completion = None
        if state and state[0].winfo_exists():
            state[0].destroy()

    def _dismiss_editor_completion(self):
        state = getattr(self, '_editor_completion', None)
        if state and self.focus_get() not in (state[0], state[1]):
            self._close_editor_completion()

    def _editor_modified(self, path):
        document = self._editor_documents.get(path)
        if not document:
            return
        editor = document['text']
        if editor.edit_modified():
            document['dirty'] = True
            index = self.editor_tabs.index(document['frame'])
            self.editor_tabs.tab(index, text=path.name + ' *')
            editor.edit_modified(False)

    def _active_editor_path(self):
        selected = self.editor_tabs.select()
        return next((path for path, doc in self._editor_documents.items()
                     if str(doc['frame']) == selected), None)

    def save_editor_file(self, path=None):
        path = Path(path) if path else self._active_editor_path()
        document = self._editor_documents.get(path.resolve()) if path else None
        if not document:
            return False
        editor = document['text']
        try:
            path.write_text(editor.get('1.0', 'end-1c'), encoding=document['encoding'], newline=document['newline'])
        except (OSError, UnicodeError) as exc:
            self.status_var.set(f'保存失败：{exc}')
            return False
        editor.edit_modified(False)
        document['dirty'] = False
        self.editor_tabs.tab(document['frame'], text=path.name)
        return True

    def save_all_editor_files(self):
        return all(not doc['dirty'] or self.save_editor_file(path)
                   for path, doc in list(self._editor_documents.items()))

    def build_mdk5(self):
        target = self._project_target()
        uv4 = Path(self.uv4_var.get().strip()) if self.uv4_var.get().strip() else None
        if self._build_running:
            self.status_var.set('正在构建')
            return
        if self.sampling or self.flashing or self.replay_reader:
            self.status_var.set('请先停止采样、退出回放并等待烧录完成')
            return
        if not target or not target.source or target.source.suffix.lower() not in ('.uvprojx', '.uvproj'):
            self.status_var.set('请先打开 MDK5 工程并选择目标')
            return
        if not uv4 or not uv4.is_file():
            self.status_var.set('找不到 UV4.exe，请指定 Keil MDK5 安装中的 UV4.exe')
            return
        if not self.save_all_editor_files():
            return
        log_file = self.project_root / '.chipview-build.log'
        try:
            log_file.unlink()
        except FileNotFoundError:
            pass
        command = build_command(uv4, target.source, target.build_target, log_file)
        self._build_running = True
        self._set_build_output(f"构建：{target.name}\n{' '.join(command)}\n\n")
        self.status_var.set(f'正在构建 {target.name}')
        def run_build():
            try:
                result = subprocess.run(command, cwd=str(target.source.parent), capture_output=True,
                                        text=True, errors='replace',
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                output = ''
                try:
                    output = log_file.read_text(encoding='utf-8', errors='replace')
                except OSError:
                    pass
                output += result.stdout or ''
                output += result.stderr or ''
                self.events.put(('mdk_build_done', (result.returncode, output, target.name)))
            except Exception as exc:
                self.events.put(('mdk_build_done', (-1, str(exc), target.name)))
        threading.Thread(target=run_build, daemon=True).start()

    def _set_build_output(self, text):
        self.build_output.configure(state='normal')
        self.build_output.delete('1.0', 'end')
        self.build_output.insert('1.0', text)
        self.build_output.see('end')
        self.build_output.configure(state='disabled')

