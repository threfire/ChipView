"""ChipView：基于pyOCD的独立SWD变量观测和固件下载工具。"""

import csv
import colorsys
import ctypes
import difflib
from hashlib import sha256
import json
import keyword
import logging
import math
import os
from pathlib import Path
import queue
import re
import stat
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import filedialog, messagebox, simpledialog, ttk

from backend import COMMON_TARGETS, DebugWorker, find_pack, list_probes
from symbols import SCALAR_FORMATS, SymbolTable, filter_variables, manual_variable
from project import cmake_artifacts, scan_project
from sidebar_icons import (make_bell_icon, make_file_icon, make_icon, make_icon_opacity,
                           make_tree_chevron_icon, make_tree_file_icon)
from workbench import Workbench
from analysis_tools import MAX_WATCH
from mdk5_build import build_command, build_status, find_uv4, run_build as run_mdk_build
from cmake_build import (build_command as cmake_build_command, configure_command as cmake_configure_command,
                         find_cmake, run_build as run_cmake_build)
from memory_view import MemoryView
from wheel_prbs_window import WheelPrbsWindow
from github_updater import (GitHubUpdateError, check_latest_release, download_release,
                            is_newer, launch_update_helper)

APP_DIR = Path(__file__).resolve().parent
APP_VERSION = '2.2.41'
DEFAULT_SWD_FREQUENCY_KHZ = 1000
SWD_FREQUENCY_OPTIONS_KHZ = ('100', '500', '1000', '2000', '4000', '5000', '10000', '20000')
EDITOR_DISK_CHECK_MS = 1000
EDITOR_SOURCE_SUFFIXES = frozenset({
    '.c', '.h', '.cc', '.hh', '.cpp', '.hpp', '.cxx', '.hxx', '.c++', '.h++', '.ino', '.m', '.mm',
    '.s', '.asm', '.py', '.pyi', '.pyw', '.rs', '.go', '.java', '.kt', '.kts',
    '.cs', '.fs', '.fsx', '.vb', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx',
    '.php', '.rb', '.swift', '.groovy',
    '.dart', '.scala', '.lua', '.r', '.pl', '.pm', '.sql', '.html', '.htm', '.css',
    '.scss', '.sass', '.less', '.vue', '.svelte', '.json', '.jsonc', '.json5', '.ipynb',
    '.yaml', '.yml', '.toml', '.xml', '.xsd', '.xsl', '.xslt', '.ini', '.cfg',
    '.conf', '.properties', '.env', '.sh', '.bash', '.zsh', '.fish', '.ps1',
    '.psm1', '.psd1', '.bat', '.cmd', '.cmake', '.mk', '.make', '.gradle', '.ninja',
    '.ld', '.icf', '.sct', '.v', '.sv', '.vh', '.svh', '.vhd', '.vhdl', '.md', '.rst', '.txt', '.csv',
})
EDITOR_SOURCE_FILENAMES = frozenset({
    'makefile', 'gnumakefile', 'dockerfile', 'containerfile', 'meson.build',
    'build', 'workspace', 'jenkinsfile', 'justfile', '.gitignore', '.gitattributes', '.editorconfig',
    '.clang-format', '.clang-tidy', '.dockerignore',
})
EDITOR_OPEN_FILETYPES = (
    ('常见代码和配置文件', ' '.join(f'*{suffix}' for suffix in sorted(EDITOR_SOURCE_SUFFIXES))),
    ('无扩展名构建文件', ' '.join(sorted(EDITOR_SOURCE_FILENAMES))),
    ('所有文件', '*.*'),
)
EDITOR_LANGUAGES = {
    '.c': 'C', '.h': 'C', '.cc': 'C++', '.hh': 'C++', '.cpp': 'C++', '.hpp': 'C++',
    '.cxx': 'C++', '.hxx': 'C++', '.c++': 'C++', '.h++': 'C++', '.ino': 'Arduino',
    '.m': 'Objective-C', '.mm': 'Objective-C++',
    '.s': 'Assembly', '.asm': 'Assembly', '.py': 'Python', '.pyi': 'Python', '.pyw': 'Python',
    '.rs': 'Rust', '.go': 'Go', '.java': 'Java', '.kt': 'Kotlin', '.kts': 'Kotlin',
    '.cs': 'C#', '.fs': 'F#', '.fsx': 'F#', '.vb': 'Visual Basic', '.js': 'JavaScript',
    '.jsx': 'JavaScript React', '.mjs': 'JavaScript',
    '.cjs': 'JavaScript', '.ts': 'TypeScript', '.tsx': 'TypeScript React', '.php': 'PHP',
    '.rb': 'Ruby', '.swift': 'Swift', '.groovy': 'Groovy', '.dart': 'Dart', '.scala': 'Scala', '.lua': 'Lua',
    '.r': 'R', '.pl': 'Perl', '.pm': 'Perl', '.sql': 'SQL', '.html': 'HTML', '.htm': 'HTML',
    '.css': 'CSS', '.scss': 'SCSS', '.sass': 'Sass', '.less': 'Less', '.vue': 'Vue',
    '.svelte': 'Svelte', '.json': 'JSON', '.jsonc': 'JSON with Comments', '.json5': 'JSON5', '.ipynb': 'Jupyter Notebook',
    '.yaml': 'YAML', '.yml': 'YAML', '.toml': 'TOML', '.xml': 'XML', '.xsd': 'XML Schema',
    '.xsl': 'XSLT', '.xslt': 'XSLT', '.ini': 'INI', '.cfg': 'Configuration', '.conf': 'Configuration',
    '.properties': 'Properties', '.env': 'Environment', '.sh': 'Shell', '.bash': 'Bash',
    '.zsh': 'Zsh', '.fish': 'Fish', '.ps1': 'PowerShell', '.psm1': 'PowerShell',
    '.psd1': 'PowerShell Data', '.bat': 'Batch', '.cmd': 'Batch', '.cmake': 'CMake',
    '.mk': 'Makefile', '.make': 'Makefile', '.gradle': 'Gradle', '.ninja': 'Ninja', '.ld': 'Linker Script',
    '.icf': 'Linker Configuration', '.sct': 'Scatter File', '.v': 'Verilog', '.sv': 'SystemVerilog',
    '.vh': 'Verilog Header', '.svh': 'SystemVerilog Header', '.vhd': 'VHDL', '.vhdl': 'VHDL', '.md': 'Markdown',
    '.rst': 'reStructuredText', '.txt': 'Text', '.csv': 'CSV',
}
EDITOR_DISK_WARNINGS = {
    'changed': '文件已在外部修改，当前编辑仍保留。',
    'missing': '磁盘文件已移走或删除，当前内容仍保留。',
    'unreadable': '暂时无法读取磁盘版本，当前内容仍保留。',
}
COLORS = ['#36d9b6', '#72b8ff', '#f7cc67', '#f08ac6', '#ad9cff', '#ff9975', '#a8dd70', '#89dfe0']
APP_ID = 'ChipView.BlueWave.3'
THEME = {'background': '#1e1e1e', 'panel': '#252526', 'editor': '#1e1e1e',
         'border': '#333333', 'text': '#cccccc', 'muted': '#858585',
         'accent': '#0078d4', 'hover': '#2a2d2e', 'selection': '#264f78'}
LIGHT_THEME = {'background': '#fafbfc', 'panel': '#fafbfc', 'editor': '#fafbfc',
               'border': '#e5e5e5', 'text': '#3b3b3b', 'muted': '#616161',
               'accent': '#0078d4', 'hover': '#e8e8e8', 'selection': '#add6ff'}
ACCENTS = {'蓝色': '#0078d4', '青色': '#008272', '紫色': '#7b61a8'}
DARK_ACCENTS = {'蓝色': '#3794ff', '青色': '#4ec9b0', '紫色': '#b180d7'}
APPEARANCE_PATH = Path.home() / 'AppData/Local/ChipView/appearance.json'
EDITOR_KEYWORDS = ('auto break case char const continue default do double else enum extern float for if int long '
                   'register return short signed sizeof static struct switch typedef union unsigned void volatile while '
                   'class namespace public private protected template typename using virtual constexpr nullptr new delete '
                   'bool true false try catch throw goto inline restrict _Bool _Complex _Imaginary alignas alignof '
                   'atomic_cancel atomic_commit atomic_noexcept constexpr consteval constinit decltype friend '
                   'mutable operator explicit export module requires static_assert thread_local '
                   'include define ifdef ifndef elif else endif error line pragma undef')
C_TYPES = ('void char short int long float double signed unsigned bool _Bool size_t ptrdiff_t '
           'int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t '
           'int_fast8_t int_fast16_t int_fast32_t int_fast64_t uint_fast8_t uint_fast16_t '
           'uint_fast32_t uint_fast64_t int_least8_t int_least16_t int_least32_t int_least64_t '
           'uint_least8_t uint_least16_t uint_least32_t uint_least64_t uintptr_t intptr_t '
           'fp32 fp64')
EDITOR_PATTERNS = {
    'c': re.compile(r'(?P<preprocessor>^[ \t]*#[ \t]*[A-Za-z_]\w*)|'
                    r'(?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z))|'
                    r'(?P<string>"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')|'
                    r'(?P<number>\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[uUlLfF]*\b)|'
                    rf'(?P<type>\b(?:{C_TYPES}|[A-Za-z_]\w*_t)\b)|'
                    rf'(?P<keyword>\b(?:{EDITOR_KEYWORDS})\b)|'
                    r'(?P<constant>\b[A-Z_][A-Z0-9_]{2,}\b)|'
                    r'(?P<function>\b[A-Za-z_]\w*(?=[ \t]*\())', re.MULTILINE | re.DOTALL),
    'py': re.compile(r'(?P<comment>#[^\n]*)|'
                     r'(?P<string>"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|'
                     r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')|'
                     r'(?P<number>\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[jJ]?\b)|'
                     r'(?P<keyword>\b(?:and|as|assert|async|await|break|class|continue|def|del|elif|else|except|'
                     r'False|finally|for|from|global|if|import|in|is|lambda|None|nonlocal|not|or|pass|raise|'
                      r'return|True|try|while|with|yield)\b)|'
                      r'(?P<constant>\b[A-Z_][A-Z0-9_]{2,}\b)|'
                       r'(?P<function>\b[A-Za-z_]\w*(?=[ \t]*\())', re.DOTALL)}


def is_editor_source_path(path):
    """Return whether a file is a common source, script, or text configuration file."""
    path = Path(path)
    return path.suffix.lower() in EDITOR_SOURCE_SUFFIXES or path.name.casefold() in EDITOR_SOURCE_FILENAMES


def editor_language(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if path.name.casefold() == 'cmakelists.txt':
        return 'CMake'
    if suffix in EDITOR_LANGUAGES:
        return EDITOR_LANGUAGES[suffix]
    if path.name.casefold() in EDITOR_SOURCE_FILENAMES:
        return {'makefile': 'Makefile', 'gnumakefile': 'Makefile', 'dockerfile': 'Dockerfile',
                'containerfile': 'Dockerfile', 'meson.build': 'Meson', 'jenkinsfile': 'Jenkins',
                'justfile': 'Just'}.get(path.name.casefold(), 'Configuration')
    return 'Text'


EDITOR_C_FAMILY_SUFFIXES = frozenset({
    '.c', '.h', '.cc', '.hh', '.cpp', '.hpp', '.cxx', '.hxx', '.c++', '.h++', '.ino',
    '.m', '.mm', '.rs', '.go', '.java', '.kt', '.kts', '.cs', '.fs', '.fsx', '.vb',
    '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.php', '.swift', '.groovy', '.dart',
    '.scala', '.v', '.sv', '.vh', '.svh',
})
EDITOR_C_FAMILY_KEYWORDS = (EDITOR_KEYWORDS + ' fn let mut impl trait pub use mod crate super self match '
                            'where async await move ref dyn loop in out do if for range defer go select '
                            'package func var const map chan interface struct type fallthrough nil '
                            'extends implements throws final abstract synchronized strictfp transient native '
                            'package import this super static enum interface record sealed permits var '
                            'fun val object companion data open override internal lateinit by lazy '
                            'delegate as is typeof operator get set init this base new try catch finally '
                            'namespace using readonly ref out params foreach async await yield throw throws '
                            'export default function return class constructor extends import from let const '
                            'undefined null true false void public private protected static async await '
                            'interface type declare keyof infer satisfies namespace require module '
                            'echo define include require include_once require_once public protected private '
                            'function fn func')
EDITOR_PATTERNS.update({
    'curly': re.compile(
        r'(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|'
        r'(?P<string>`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')|'
        r'(?P<number>\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[uUlLfF]*\b)|'
        rf'(?P<keyword>\b(?:{EDITOR_C_FAMILY_KEYWORDS.replace(" ", "|")})\b)|'
        r'(?P<constant>\b[A-Z_][A-Z0-9_]{2,}\b)|'
        r'(?P<function>\b[A-Za-z_]\w*(?=[ \t]*\())', re.MULTILINE),
    'script': re.compile(
        r'(?P<comment>#[^\n]*)|(?P<string>"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')|'
        r'(?P<number>\b\d+(?:\.\d+)?\b)|'
        r'(?P<keyword>\b(?:if|then|else|elif|fi|for|while|until|do|done|case|esac|function|return|'
        r'break|continue|in|select|try|catch|finally|throw|param|begin|process|end|class|switch|'
        r'foreach|where|using|namespace|filter|workflow|parallel|sequence)\b)|'
        r'(?P<function>\b[A-Za-z_]\w*(?=[ \t]*\())', re.IGNORECASE),
    'data': re.compile(
        r'(?P<comment>#[^\n]*|//[^\n]*)|'
        r'(?P<string>"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')|'
        r'(?P<number>\b-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|'
        r'(?P<keyword>\b(?:true|false|null|yes|no|on|off|inf|nan)\b)|'
        r'(?P<type>^[ \t]*[A-Za-z_][\w.-]*(?=\s*[:=]))', re.IGNORECASE | re.MULTILINE),
    'json': re.compile(
        r'(?P<string>"(?:\\.|[^"\\\n])*")|'
        r'(?P<number>\b-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|'
        r'(?P<keyword>\b(?:true|false|null)\b)'),
    'sql': re.compile(
        r'(?P<comment>--[^\n]*|/\*[\s\S]*?\*/)|'
        r'(?P<string>\'(?:\'\'|[^\'])*\'|"(?:""|[^"])*")|'
        r'(?P<number>\b\d+(?:\.\d+)?\b)|'
        r'(?P<keyword>\b(?:select|from|where|insert|into|values|update|set|delete|create|alter|drop|'
        r'table|index|view|join|left|right|inner|outer|on|as|and|or|not|null|is|in|like|between|'
        r'group|by|order|having|limit|offset|primary|foreign|key|references|constraint|unique|'
        r'default|case|when|then|else|end|begin|commit|rollback|transaction|count|sum|avg|min|max)\b)',
        re.IGNORECASE),
    'markup': re.compile(
        r'(?P<comment><!--[\s\S]*?-->)|'
        r'(?P<string>"[^"\n]*"|\'[^\'\n]*\')|'
        r'(?P<preprocessor></?[A-Za-z][\w:.-]*|/?>)|'
        r'(?P<type>\b[A-Za-z_:][\w:.-]*(?=\s*=))|'
        r'(?P<keyword>\b(?:DOCTYPE|ENTITY|PUBLIC|SYSTEM)\b)', re.IGNORECASE),
    'css': re.compile(
        r'(?P<comment>/\*[\s\S]*?\*/)|(?P<string>"[^"\n]*"|\'[^\'\n]*\')|'
        r'(?P<number>#[\da-fA-F]{3,8}\b|\b\d+(?:\.\d+)?(?:px|em|rem|vh|vw|%)?\b)|'
        r'(?P<keyword>\b(?:important|inherit|initial|unset|revert|auto|none|block|flex|grid|absolute|'
        r'relative|fixed|sticky|solid|transparent)\b)', re.IGNORECASE),
    'markdown': re.compile(
        r'(?P<preprocessor>^#{1,6}[^\n]*|^```[^\n]*)|'
        r'(?P<string>`[^`]*`|\[[^\]]+\]\([^)]*\))|'
        r'(?P<keyword>\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_)', re.MULTILINE),
    'assembly': re.compile(
        r'(?P<comment>;[^\n]*|^[ \t]*@[^\n]*)|'
        r'(?P<string>"[^"\n]*"|\'[^\'\n]*\')|'
        r'(?P<number>\b(?:0x[\da-fA-F]+|\d+)\b)|'
        r'(?P<keyword>\b(?:adc|add|adr|and|asr|b|bic|bl|bx|cbnz|cbz|cmp|cmn|eor|ldr|ldm|lsl|lsr|mov|'
        r'mrs|msr|mul|mvn|neg|orr|pop|push|ror|rsb|sbc|str|stm|sub|svc|tst|wfe|wfi|yield|section|'
        r'global|extern|equ|align|include|end|proc|endp|movs|adds|subs|blx|nop|dmb|dsb|isb)\b)',
        re.IGNORECASE | re.MULTILINE),
    'vhdl': re.compile(
        r'(?P<comment>--[^\n]*)|(?P<string>"[^"\n]*")|(?P<number>\b\d+(?:\.\d+)?\b)|'
        r'(?P<keyword>\b(?:architecture|begin|case|component|constant|downto|else|elsif|end|entity|'
        r'for|function|generate|generic|if|in|inout|is|library|loop|map|of|out|package|port|process|'
        r' signal|then|to|type|use|variable|when|while|with|unsigned|signed|std_logic|std_logic_vector)\b)',
        re.IGNORECASE),
})


def editor_pattern_for(path):
    path = Path(path)
    filename = path.name.casefold()
    if filename == 'cmakelists.txt' or filename in ('makefile', 'gnumakefile', 'dockerfile', 'containerfile'):
        return EDITOR_PATTERNS['data']
    suffix = path.suffix.lower()
    if suffix in ('.py', '.pyi', '.pyw'):
        return EDITOR_PATTERNS['py']
    if suffix in EDITOR_C_FAMILY_SUFFIXES:
        return EDITOR_PATTERNS['c'] if suffix in ('.c', '.h', '.cc', '.hh', '.cpp', '.hpp') else EDITOR_PATTERNS['curly']
    if suffix in ('.sh', '.bash', '.zsh', '.fish', '.ps1', '.psm1', '.psd1', '.bat', '.cmd', '.rb', '.pl', '.pm', '.r', '.lua'):
        return EDITOR_PATTERNS['script']
    if suffix in ('.json', '.json5', '.jsonc'):
        return EDITOR_PATTERNS['data'] if suffix != '.json' else EDITOR_PATTERNS['json']
    if suffix in ('.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.properties', '.env', '.cmake', '.mk', '.make'):
        return EDITOR_PATTERNS['data']
    if suffix == '.sql':
        return EDITOR_PATTERNS['sql']
    if suffix in ('.html', '.htm', '.xml', '.xsd', '.xsl', '.xslt', '.vue', '.svelte'):
        return EDITOR_PATTERNS['markup']
    if suffix in ('.css', '.scss', '.sass', '.less'):
        return EDITOR_PATTERNS['css']
    if suffix in ('.md', '.rst'):
        return EDITOR_PATTERNS['markdown']
    if suffix in ('.s', '.asm'):
        return EDITOR_PATTERNS['assembly']
    if suffix in ('.vhd', '.vhdl'):
        return EDITOR_PATTERNS['vhdl']
    if suffix == '.ipynb':
        return EDITOR_PATTERNS['json']
    return None


class DocumentStack(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.pages = []
        self.labels = {}
        self.current = None

    def add(self, page, text=''):
        self.pages.append(page)
        self.labels[page] = text
        page.grid(row=0, column=0, sticky='nsew')
        page.grid_remove()

    def select(self, target=None):
        if target is None:
            return str(self.current) if self.current else ''
        if isinstance(target, int):
            page = self.pages[target]
        else:
            page = next((item for item in self.pages if item is target or str(item) == str(target)), None)
        if page is None:
            return ''
        if page is self.current:
            return str(page)
        if self.current is not None:
            self.current.grid_remove()
        self.current = page
        page.grid()
        page.tkraise()
        self.event_generate('<<NotebookTabChanged>>')
        return str(page)

    def tabs(self):
        return [str(page) for page in self.pages]

    def index(self, target):
        if isinstance(target, int):
            return target
        return next(i for i, page in enumerate(self.pages) if page is target or str(page) == str(target))

    def tab(self, target, **kwargs):
        page = self.pages[self.index(target)]
        if 'text' in kwargs:
            self.labels[page] = kwargs['text']
        return {'text': self.labels.get(page, '')}

    def forget(self, target):
        index = self.index(target)
        page = self.pages.pop(index)
        self.labels.pop(page, None)
        was_current = page is self.current
        page.destroy()
        if was_current:
            self.current = None
            if self.pages:
                self.select(self.pages[min(index, len(self.pages) - 1)])
            else:
                self.event_generate('<<NotebookTabChanged>>')


class ChipView(Workbench, tk.Tk):
    def __init__(self, enable_agent=True):
        if sys.platform == 'win32':
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        super().__init__()
        try:
            appearance = json.loads(APPEARANCE_PATH.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            appearance = {}
        if not isinstance(appearance, dict):
            appearance = {}
        try:
            self.editor_default_font_size = max(8, min(24, int(appearance.get('editor_font_size', 10))))
        except (TypeError, ValueError):
            self.editor_default_font_size = 10
        self.editor_font_size = self.editor_default_font_size
        try:
            self.swd_default_frequency_khz = max(
                10, min(20000, int(appearance.get('swd_frequency_khz', DEFAULT_SWD_FREQUENCY_KHZ))))
        except (TypeError, ValueError):
            self.swd_default_frequency_khz = DEFAULT_SWD_FREQUENCY_KHZ
        self.editor_font_size_var = tk.StringVar(value=str(self.editor_default_font_size))
        self.swd_frequency_var = tk.StringVar(value=str(self.swd_default_frequency_khz))
        self.update_checking = False
        self.theme_var = tk.StringVar(value=appearance.get('theme', '深色'))
        self.accent_var = tk.StringVar(value=appearance.get('accent', '蓝色'))
        self.release_notes_seen = str(appearance.get('release_notes_seen', ''))
        self.release_notes_unread = self.release_notes_seen != APP_VERSION
        self.palette = dict(THEME)
        self.title('ChipView · SWD调试工具')
        self.geometry('1280x820')
        self.minsize(1040, 700)
        self._center_window(self, 1280, 820)
        icon = APP_DIR / 'assets/chipview.png'
        if icon.exists():
            self._icon = tk.PhotoImage(file=str(icon))
            self.iconphoto(True, self._icon)
        if sys.platform == 'win32' and (APP_DIR / 'assets/chipview.ico').exists():
            self.iconbitmap(default=str(APP_DIR / 'assets/chipview.ico'))
            self.iconbitmap(str(APP_DIR / 'assets/chipview.ico'))
        self.events = queue.SimpleQueue()
        self.worker = DebugWorker(self.events)
        self.worker.start()
        self.symbols = None
        self.nodes = {}
        self.watch = []
        self.watch_roots = []
        self.watch_nodes = {}
        self.wave_colors = {}
        self.probes = {}
        self.connected = False
        self.connected_target = ''
        self.sampling = False
        self.flashing = False
        self.samples = deque(maxlen=200000)
        self.wave = deque(maxlen=100000)
        self.origin = None
        self.last_values = {}
        self.stats = deque()
        self.total_sample_frames = 0
        self._closing = False
        self._bottom_layout_after = None
        self._quick_connect_after_probe_refresh = False
        self._quick_disconnect_pending = False
        self._custom_maximized = False
        self._restore_window_rect = None
        self.symbols_match = None
        self.wave_window = None
        self.wave_canvas = None
        self.init_workbench()
        self.probe_var = tk.StringVar()
        self.target_var = tk.StringVar(value='stm32g484cetx')
        self.clock_var = tk.StringVar(value=str(self.swd_default_frequency_khz))
        self.pack_var = tk.StringVar(value=find_pack())
        self.elf_var = tk.StringVar()
        self.filter_var = tk.StringVar()
        self.expr_var = tk.StringVar()
        self.hz_var = tk.StringVar(value='100')
        self.watch_format_var = tk.StringVar(value='十进制')
        self.seconds_var = tk.StringVar(value='10')
        self.address_var = tk.StringVar(value='0x20000000')
        self.type_var = tk.StringVar(value='float')
        self.firmware_var = tk.StringVar()
        self.base_var = tk.StringVar(value='0x08000000')
        self.full_erase_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value='选择探针和目标，加载与设备固件一致的AXF/ELF')
        self.rate_var = tk.StringVar(value='实测 -- Hz · 有效读取 -- KB/s · 单次 -- ms')
        self.flash_progress = tk.DoubleVar()
        self.connection_var = tk.StringVar(value='未连接')
        self.project_root = None
        self.project_targets = []
        self._active_project_target_index = -1
        self._probe_connect_pending = False
        self._flash_symbol_note = ''
        self.project_target_var = tk.StringVar()
        self.project_summary_var = tk.StringVar(value='打开工程目录，自动识别芯片与编译产物')
        self.project_symbols_var = tk.StringVar()
        self.project_firmware_var = tk.StringVar()
        self._project_scan_id = 0
        self._project_loading = False
        self._editor_documents = {}
        self._build_running = False
        self.uv4_var = tk.StringVar(value=find_uv4())
        self.cmake_preset_var = tk.StringVar(value='')
        self._build_ui()
        self.agent_broker = None
        if enable_agent:
            from agent_api import AgentAPI
            from agent_transport import AgentBroker
            try:
                self.agent_broker = AgentBroker(AgentAPI(self.worker))
            except OSError as exc:
                self.status_var.set(f'Agent服务启动失败：{exc}')
        self._queue_taskbar_icon(self)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.after(100, self.refresh_probes)
        self.after(40, self._poll)
        self.after(EDITOR_DISK_CHECK_MS, self._poll_editor_disk_changes)

    def _center_window(self, window, width, height):
        window.geometry(f'{width}x{height}')
        window.update_idletasks()
        width = window.winfo_width()
        height = window.winfo_height()
        screen_width = window.winfo_screenwidth()
        screen_height = window.winfo_screenheight()
        frame_x = window.winfo_rootx() - window.winfo_x()
        frame_y = window.winfo_rooty() - window.winfo_y()
        if window is self:
            x = (screen_width - width) // 2 - frame_x
            y = (screen_height - height) // 2 - frame_y
        else:
            self.update_idletasks()
            x = self.winfo_rootx() + (self.winfo_width() - width) // 2 - frame_x
            y = self.winfo_rooty() + (self.winfo_height() - height) // 2 - frame_y
        x = max(0, min(x, screen_width - width))
        y = max(0, min(y, screen_height - height))
        window.geometry(f'+{x}+{y}')

    def _queue_taskbar_icon(self, window):
        callback = window.after_idle(lambda: self._set_taskbar_icon(window))
        window.bind('<Destroy>', lambda event: window.after_cancel(callback)
                    if event.widget is window else None, add='+')

    def _set_taskbar_icon(self, window):
        """为Windows顶层窗口明确设置大小图标，覆盖任务栏沿用的旧图标。"""
        icon = APP_DIR / 'assets/chipview.ico'
        if sys.platform != 'win32' or not icon.exists() or not window.winfo_exists():
            return
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        hwnd = user32.GetAncestor(window.winfo_id(), 2)
        if not hwnd:
            return
        # Windows标题栏使用系统深色外观，保留原生窗口操作。
        try:
            dark = ctypes.c_int(self.theme_var.get() != '浅色')
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20,
                                                       ctypes.byref(dark), ctypes.sizeof(dark))
        except OSError:
            pass
        handles = []
        for kind, size in ((1, 32), (0, 16)):
            handle = user32.LoadImageW(None, str(icon), 1, size, size, 0x10)
            if handle:
                user32.SendMessageW(hwnd, 0x80, kind, handle)  # WM_SETICON
                handles.append((kind, handle))
        window._native_icon_window = hwnd
        window._native_icons = handles

        def release_icons(event):
            if event.widget is window:
                for _, handle in handles:
                    user32.DestroyIcon(handle)
        window.bind('<Destroy>', release_icons, add='+')
        if window is self:
            self._hide_native_caption(hwnd)

    def _hide_native_caption(self, hwnd):
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        style = user32.GetWindowLongW(hwnd, -16)
        user32.SetWindowLongW(hwnd, -16, style & ~0x00C00000)
        try:
            red, green, blue = (int(self.palette['panel'][i:i + 2], 16) for i in (1, 3, 5))
            color = ctypes.c_uint32(red | green << 8 | blue << 16)
            for attribute in (34, 35):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attribute,
                                                           ctypes.byref(color), ctypes.sizeof(color))
        except OSError:
            pass
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x37)

    def _move_window(self, event):
        # Windows使用真实外框坐标，保持移动前后的客户区尺寸不变。
        wx, wy = self.winfo_x(), self.winfo_y()
        if sys.platform == 'win32':
            from ctypes import wintypes
            rect = wintypes.RECT()
            get_rect = ctypes.windll.user32.GetWindowRect
            get_rect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            get_rect(ctypes.windll.user32.GetAncestor(self.winfo_id(), 2), ctypes.byref(rect))
            wx, wy = rect.left, rect.top
        self._drag_origin = (event.x_root, event.y_root, wx, wy)
        self._drag_started = False
        return 'break'

    def _drag_window(self, event):
        origin = getattr(self, '_drag_origin', None)
        if origin is None:
            return 'break'
        px, py, wx, wy = origin
        if not self._drag_started and abs(event.x_root - px) + abs(event.y_root - py) < 3:
            return 'break'
        if self._custom_maximized or self.state() == 'zoomed':
            fraction = (px - wx) / max(1, self.winfo_width())
            self._toggle_maximize()
            self.update_idletasks()
            wx = int(px - self.winfo_width() * max(0, min(1, fraction)))
            wy = py - 18
            self._drag_origin = (px, py, wx, wy)
        self._drag_started = True
        x, y = wx + event.x_root - px, wy + event.y_root - py
        if sys.platform == 'win32':
            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(self.winfo_id(), 2)
            # 仅移动外框，让 Windows 保留客户区像素。
            user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x15)
        else:
            self.geometry(f'{x:+d}{y:+d}')
        return 'break'

    def _redraw_window(self, hwnd, *, immediate=True):
        redraw = ctypes.windll.user32.RedrawWindow
        redraw.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        # 常规布局只提交失效区域。立即调整外框时仍可同步重绘。
        redraw(hwnd, None, None, 0x185 if immediate else 0x81)

    def _end_window_drag(self, event=None):
        moved = getattr(self, '_drag_started', False)
        self._drag_origin = None
        self._drag_started = False
        if moved and sys.platform == 'win32' and hasattr(self, '_native_icon_window'):
            self._redraw_window(self._native_icon_window, immediate=False)
        return 'break'

    def _toggle_maximize(self, event=None):
        self._end_window_drag()
        if sys.platform == 'win32':
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                            ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]

            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(self.winfo_id(), 2)
            user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            user32.GetWindowRect.restype = wintypes.BOOL
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = ctypes.c_void_p
            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MonitorInfo)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            rect = wintypes.RECT()
            if not self._custom_maximized:
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                self._restore_window_rect = (rect.left, rect.top, rect.right, rect.bottom)
                monitor = user32.MonitorFromWindow(hwnd, 2)
                info = MonitorInfo()
                info.cbSize = ctypes.sizeof(info)
                if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                    work = info.rcWork
                    user32.SetWindowPos(hwnd, None, work.left, work.top,
                                        work.right - work.left, work.bottom - work.top,
                                        0x0040 | 0x0010)
                    self._custom_maximized = True
            else:
                saved = self._restore_window_rect
                if saved is not None:
                    left, top, right, bottom = saved
                    user32.SetWindowPos(hwnd, None, left, top, right - left, bottom - top,
                                        0x0040 | 0x0010)
                self._custom_maximized = False
            self._redraw_window(hwnd)
        else:
            self.state('normal' if self.state() == 'zoomed' else 'zoomed')
        return 'break'

    def _minimize(self):
        if sys.platform == 'win32':
            ctypes.windll.user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            ctypes.windll.user32.ShowWindow(ctypes.windll.user32.GetAncestor(self.winfo_id(), 2), 6)
        else:
            self.iconify()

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

    def _round_panel(self, widget):
        if sys.platform != 'win32':
            return
        widget.bind('<Configure>', lambda event, panel=widget: self._queue_panel_region(panel), add='+')
        self._queue_panel_region(widget)

    def _queue_panel_region(self, widget):
        if sys.platform != 'win32' or getattr(widget, '_round_region_pending', False):
            return
        widget._round_region_pending = True

        def apply():
            widget._round_region_pending = False
            self._set_panel_region(widget)

        self.after_idle(apply)

    def _set_panel_region(self, widget):
        if not widget.winfo_exists():
            return
        width, height = widget.winfo_width(), widget.winfo_height()
        if width < 3 or height < 3:
            return
        radius = getattr(widget, '_round_radius', 16)
        radius = min(max(0, int(radius)), width, height)
        rounded_edges = tuple(getattr(widget, '_round_edges',
                                      ('top-left', 'top-right', 'bottom-left', 'bottom-right')))
        size = (width, height, radius, rounded_edges)
        regions = getattr(self, '_panel_regions', {})
        if regions.get(widget) == size:
            return
        gdi32 = ctypes.windll.gdi32
        gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
        gdi32.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        gdi32.CreateRectRgn.restype = ctypes.c_void_p
        gdi32.CombineRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        gdi32.CombineRgn.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        user32 = ctypes.windll.user32
        user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        user32.SetWindowRgn.restype = ctypes.c_int
        region = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        if region:
            corner_rectangles = {
                'top-left': (0, 0, radius + 1, radius + 1),
                'top-right': (width - radius, 0, width + 1, radius + 1),
                'bottom-left': (0, height - radius, radius + 1, height + 1),
                'bottom-right': (width - radius, height - radius, width + 1, height + 1),
            }
            for corner, rectangle in corner_rectangles.items():
                if corner in rounded_edges:
                    continue
                square = gdi32.CreateRectRgn(*rectangle)
                if square:
                    gdi32.CombineRgn(region, region, square, 2)
                    gdi32.DeleteObject(square)
        if region and user32.SetWindowRgn(ctypes.c_void_p(widget.winfo_id()), region, True):
            regions[widget] = size
            self._panel_regions = regions
        elif region:
            gdi32.DeleteObject(ctypes.c_void_p(region))

    def _set_left_sidebar_joined(self, joined):
        if not hasattr(self, 'sidebar_shell') or not hasattr(self, 'content_split'):
            return
        all_corners = ('top-left', 'top-right', 'bottom-left', 'bottom-right')
        left_corners = ('top-left', 'bottom-left')
        right_corners = ('top-right', 'bottom-right')
        self.sidebar_shell.pack_configure(padx=(4, 0) if joined else (4, 2))
        self.content_split.pack_configure(padx=(0, 3) if joined else (3, 3))
        self.sidebar.pack_configure(padx=(1, 0) if joined else 1)
        self.sidebar_shell._round_edges = left_corners if joined else all_corners
        self.sidebar._round_edges = left_corners if joined else all_corners
        self.dock_shell._round_edges = right_corners if joined else all_corners
        self.dock._round_edges = right_corners if joined else all_corners
        for panel in (self.sidebar_shell, self.sidebar, self.dock_shell, self.dock):
            self._queue_panel_region(panel)

    def _apply_theme(self):
        self.palette = dict(LIGHT_THEME if self.theme_var.get() == '浅色' else THEME)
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
        style.configure('TButton', background=self.palette['panel'], foreground=self.palette['text'], borderwidth=0,
                        padding=(12, 6), focusthickness=1, focuscolor=self.palette['accent'])
        style.map('TButton', background=[('active', self.palette['hover']), ('pressed', self.palette['selection'])],
                  foreground=[('disabled', self.palette['muted']), ('pressed', self.palette['text'])])
        button_text = '#ffffff'
        style.configure('Accent.TButton', background=self.palette['accent'], foreground=button_text)
        style.map('Accent.TButton', background=[('active', self.palette['accent']), ('pressed', self.palette['accent'])])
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

    def _apply_memory_theme(self):
        if hasattr(self, 'memory_tree') and self.memory_tree.winfo_exists():
            color = '#51482a' if self.theme_var.get() != '浅色' else '#fff1bf'
            self.memory_tree.tag_configure('changed', background=color, foreground=self.palette['text'])

    def icon(self, name, size=18, color='text'):
        return make_icon(self, name, self.palette.get(color, color), size)

    def _build_workspace_switcher(self):
        self.workspace_tabs = tk.Frame(self.workspace_area, background=self.palette['editor'], height=30,
                                       borderwidth=0, highlightthickness=0)
        self.workspace_tabs.grid(row=0, column=0, sticky='ew')
        self.workspace_tabs.grid_propagate(False)
        self.workspace_tabs.grid_remove()
        self.workspace_tab_buttons = {}
        self.workspace_tab_order = []
        self.active_workspace_tab = None
        self.workspace_names = {'editor': '\u4ee3\u7801', 'monitor': '\u76d1\u89c6', 'memory': '\u5185\u5b58',
                                'wheel_prbs': '\u8f6e\u5f0f PRBS'}

    def show_workspace(self, name):
        if name not in getattr(self, 'workspace_pages', {}):
            return
        path = self._active_editor_path() if name == 'editor' else None
        key = ('editor', str(path)) if path else name
        if name == 'editor' and path is None:
            return
        if key not in self.open_workspaces:
            self.open_workspaces.add(key)
            self.workspace_tab_order.append(key)
        mode = {'monitor': 'monitor', 'memory': 'debug'}.get(name)
        if mode is not None:
            self._set_right_panel(mode)
        if name != 'editor' and not self.right_sidebar_visible:
            self.toggle_right_sidebar()
        self.active_workspace_tab = key
        self._show_workspace_page(name)
        if name == 'wheel_prbs':
            self.wheel_prbs_page.activate()
        self._refresh_workspace_tabs()
        self._highlight_sidebar()

    def _select_workspace_tab(self, key):
        if isinstance(key, tuple):
            path = Path(key[1])
            document = self._editor_documents.get(path)
            if document is None:
                return
            self.editor_tabs.select(document['frame'])
            name = 'editor'
        else:
            name = key
            self._set_right_panel({'monitor': 'monitor', 'memory': 'debug'}.get(name, 'debug'))
        self.active_workspace_tab = key
        self._show_workspace_page(name)
        self._refresh_workspace_tabs()
        self._highlight_sidebar()

    def _show_workspace_page(self, name):
        self._display_workspace_page(self.workspace_pages[name])
        self.active_workspace = name
        self._update_info_context()

    def _display_workspace_page(self, page):
        if page is self._visible_workspace_page:
            return
        if self._visible_workspace_page is not None:
            self._visible_workspace_page.pack_forget()
        page.pack(fill='both', expand=True)
        self._visible_workspace_page = page

    def _update_info_context(self):
        editor = self.active_workspace == 'editor' and self._active_editor_path() is not None
        self.rate_label.pack_forget()
        self.editor_info_label.pack_forget()
        if editor:
            self.editor_info_label.pack(side='right')
        elif self.active_workspace == 'monitor':
            self.rate_label.pack(side='right')
        self._schedule_bottom_bar_layout()

    def close_workspace_tab(self, key):
        if isinstance(key, tuple):
            self._close_editor_path(Path(key[1]))
            return
        self.open_workspaces.discard(key)
        if key in self.workspace_tab_order:
            self.workspace_tab_order.remove(key)
        if self.active_workspace_tab == key:
            self._activate_remaining_workspace()
        else:
            self._refresh_workspace_tabs()

    def _activate_remaining_workspace(self):
        if self.workspace_tab_order:
            self._select_workspace_tab(self.workspace_tab_order[-1])
        else:
            self.show_welcome()

    def show_welcome(self):
        self.active_workspace = None
        self.active_workspace_tab = None
        self._update_info_context()
        self._refresh_workspace_tabs()
        self._display_workspace_page(self.welcome_page)
        self._set_right_panel('debug')
        self._highlight_sidebar()
        self._schedule_split_redraw(force=True)

    def _highlight_workspace(self):
        self._refresh_workspace_tabs()

    def _refresh_workspace_tabs(self):
        for holder in self.workspace_tab_buttons.values():
            holder.destroy()
        self.workspace_tab_buttons.clear()
        if not self.workspace_tab_order:
            self.workspace_tabs.grid_remove()
            return
        self.workspace_tabs.grid()
        for key in self.workspace_tab_order:
            selected = key == self.active_workspace_tab
            background = self.palette['panel'] if selected else self.palette['editor']
            title = self.workspace_names[key] if isinstance(key, str) else Path(key[1]).name
            if isinstance(key, tuple):
                document = self._editor_documents.get(Path(key[1]))
                if document and document['dirty']:
                    title += ' *'
                if document and document['disk_conflict']:
                    title += ' !'
            holder = tk.Frame(self.workspace_tabs, background=background, padx=0, pady=2,
                              borderwidth=0, highlightthickness=0)
            holder.pack(side='left', padx=(0, 1), fill='y')
            label = tk.Label(holder, text=title, background=background,
                             foreground=self.palette['text'] if selected else self.palette['muted'],
                             font=('Microsoft YaHei UI', 9))
            label.pack(side='left', padx=(8, 4))
            close = tk.Label(holder, text='\u00d7', background=background, foreground=self.palette['muted'],
                             font=('Segoe UI', 11), padx=3, cursor='hand2')
            close.pack(side='left')
            holder.bind('<Button-1>', lambda _, item=key: self._select_workspace_tab(item))
            label.bind('<Button-1>', lambda _, item=key: self._select_workspace_tab(item))
            close.bind('<Button-1>', lambda _, item=key: self.close_workspace_tab(item))
            self.workspace_tab_buttons[key] = holder

    def _build_right_sidebar(self):
        self.right_dock_shell = tk.Frame(self.content_split, background=self.pane_outline,
                                         borderwidth=0, highlightthickness=0, width=202)
        self.right_dock_shell._round_radius = 18
        self._pane_shells.add(self.right_dock_shell)
        self.right_dock = ttk.Frame(self.right_dock_shell, width=200)
        self.right_dock.pack(fill='both', expand=True, padx=1, pady=1)
        self.right_dock._round_radius = 16
        self.right_dock.grid_propagate(False)
        self._round_panel(self.right_dock)
        self._round_panel(self.right_dock_shell)
        self.right_sidebar_visible = False
        self.right_dock.columnconfigure(0, weight=1)
        self.right_dock.rowconfigure(2, weight=1)
        self.right_mode = tk.StringVar(value='monitor')
        self.right_agent_var = tk.StringVar(value='\u7b49\u5f85 Agent \u63a5\u5165')
        self.right_header = ttk.Frame(self.right_dock, padding=(5, 4))
        self.right_header.grid(row=0, column=0, sticky='ew')
        self.right_mode_buttons = {}
        for index, (mode, label) in enumerate((
            ('monitor', '\u89c2\u6d4b'), ('compile', '\u7f16\u8bd1'),
            ('download', '\u4e0b\u8f7d'), ('debug', '\u8c03\u8bd5')
        )):
            button = tk.Button(self.right_header, text=label, relief='flat', borderwidth=0,
                               padx=4, pady=3, background=self.palette['panel'],
                               foreground=self.palette['muted'], activebackground=self.palette['hover'],
                               command=lambda value=mode: self._set_right_panel(value))
            button.grid(row=0, column=index, sticky='ew', padx=1)
            self.right_header.columnconfigure(index, weight=1)
            self.right_mode_buttons[mode] = button
        ttk.Separator(self.right_dock).grid(row=1, column=0, sticky='ew')
        self.right_content = ttk.Frame(self.right_dock)
        self.right_content.grid(row=2, column=0, sticky='nsew')
        self.right_content.columnconfigure(0, weight=1)
        self.right_content.rowconfigure(0, weight=1)

        self.monitor_panel = ttk.Frame(self.right_content, padding=8)
        self.compile_panel = ttk.Frame(self.right_content, padding=8)
        self.download_panel = ttk.Frame(self.right_content, padding=8)
        self.debug_panel = ttk.Frame(self.right_content, padding=10)
        for panel in (self.monitor_panel, self.compile_panel, self.download_panel, self.debug_panel):
            panel.grid(row=0, column=0, sticky='nsew')
        self.monitor_panel.columnconfigure(0, weight=1)
        self.monitor_panel.rowconfigure(3, weight=1)
        sample = ttk.Frame(self.monitor_panel)
        sample.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        self.sample_rate_label = ttk.Label(sample, text='\u91c7\u6837 Hz')
        self.sample_rate_box = ttk.Combobox(
            sample, textvariable=self.hz_var,
            values=('10', '50', '100', '200', '500', '1000', '2000'), width=7)
        self.display_label = ttk.Label(sample, text='\u663e\u793a')
        format_box = ttk.Combobox(sample, textvariable=self.watch_format_var,
                                  values=('\u5341\u8fdb\u5236', '\u5341\u516d\u8fdb\u5236', '\u679a\u4e3e'), width=8, state='readonly')
        self.display_format_box = format_box
        format_box.bind('<<ComboboxSelected>>', lambda _: self._refresh_values())
        sample.bind('<Configure>', self._layout_monitor_controls, add='+')
        self._layout_monitor_controls()
        actions = ttk.Frame(self.monitor_panel)
        actions.grid(row=1, column=0, sticky='ew', pady=(0, 6))
        for index, (text, command, style) in enumerate((
            ('\u5f00\u59cb', self.start_samples, 'Accent.TButton'),
            ('\u505c\u6b62', lambda: self.worker.submit('stop_sampling'), 'TButton'),
            ('\u5355\u6b21\u8bfb\u53d6', self.read_once, 'TButton'),
            ('\u5bfc\u51fa CSV', self.export_csv, 'TButton'),
        )):
            ttk.Button(actions, text=text, command=command, style=style).grid(
                row=index // 2, column=index % 2, sticky='ew', padx=2, pady=2)
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        ttk.Label(self.monitor_panel, text='\u89c2\u6d4b\u53d8\u91cf', style='Section.TLabel').grid(
            row=2, column=0, sticky='w', pady=(2, 5))
        self.watch_tree = ttk.Treeview(self.monitor_panel, columns=('address', 'type', 'value'),
                                       show='tree headings', selectmode='extended', style='Watch.Treeview')
        for column, text, width in [('#0', '\u89c2\u6d4b\u8868\u8fbe\u5f0f', 80),
                                    ('address', '\u5730\u5740', 42), ('type', '\u7c7b\u578b', 36),
                                    ('value', '\u5f53\u524d\u503c', 52)]:
            self.watch_tree.heading(column, text=text)
            self.watch_tree.column(column, width=width, stretch=True)
        self.watch_tree.bind('<Configure>', self._resize_watch_columns, add='+')
        self.watch_tree.grid(row=3, column=0, sticky='nsew')
        watch_scroll = ttk.Scrollbar(self.monitor_panel, orient='vertical', command=self.watch_tree.yview)
        watch_scroll.grid(row=3, column=1, sticky='ns')
        self.watch_tree.configure(yscrollcommand=watch_scroll.set)
        self.watch_tree.bind('<Double-1>', self._toggle_wave)
        self.watch_tree.bind('<Configure>', lambda _: self._position_inline_edit())
        self.watch_tree.bind('<MouseWheel>', lambda _: self.after_idle(self._position_inline_edit))
        self.watch_tree.bind('<ButtonRelease-1>', lambda _: self.after_idle(self._position_inline_edit))
        self.watch_tree.bind('<<TreeviewSelect>>', lambda _: self._style_watch_rows())
        self.watch_tree.bind('<Button-3>', self._watch_context_menu)
        self.watch_menu = tk.Menu(self, tearoff=False)
        self.watch_menu.add_command(label='\u52a0\u5165\u6ce2\u5f62\u663e\u793a', command=lambda: self._set_wave_visible(True))
        self.watch_menu.add_command(label='\u79fb\u9664\u6ce2\u5f62\u663e\u793a', command=lambda: self._set_wave_visible(False))
        self.watch_menu.add_separator()
        self.watch_menu.add_command(label='\u79fb\u9664\u89c2\u6d4b', command=self.remove_selected)
        self.watch_menu.add_separator()
        self.watch_menu.add_command(label='\u4fee\u6539\u53d8\u91cf\u503c', command=self.edit_watch_value)

        self.compile_panel.columnconfigure(0, weight=1)
        self.compile_panel.rowconfigure(4, weight=1)
        actions = ttk.Frame(self.compile_panel)
        actions.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        ttk.Button(actions, text='\u7f16\u8bd1', style='Accent.TButton',
                   command=self.build_mdk5).grid(row=0, column=0, sticky='ew', padx=(0, 3))
        self.compile_target_combo = ttk.Combobox(actions, textvariable=self.project_target_var,
                                                 state='disabled', width=1)
        self.compile_target_combo.grid(row=1, column=0, sticky='ew', pady=(5, 0))
        self.compile_target_combo.bind('<<ComboboxSelected>>', self._select_project_target)
        actions.columnconfigure(0, weight=1)
        uv4_row = ttk.Frame(self.compile_panel)
        uv4_row.grid(row=1, column=0, sticky='ew', pady=(0, 3))
        self.build_tool_label = ttk.Label(uv4_row, text='UV4.exe')
        self.build_tool_label.pack(side='left')
        self.choose_build_tool_button = ttk.Button(uv4_row, text='\u9009\u62e9', command=self.choose_uv4)
        self.choose_build_tool_button.pack(side='right')
        self.uv4_entry = ttk.Entry(self.compile_panel, textvariable=self.uv4_var)
        self.uv4_entry.grid(
            row=2, column=0, sticky='ew', pady=(0, 8))
        self.cmake_entry = ttk.Entry(self.compile_panel, textvariable=self.cmake_preset_var, state='readonly')
        ttk.Label(self.compile_panel, text='\u7f16\u8bd1\u8f93\u51fa', style='Section.TLabel').grid(
            row=3, column=0, sticky='w', pady=(0, 4))
        output_frame = ttk.Frame(self.compile_panel)
        output_frame.grid(row=4, column=0, sticky='nsew')
        output_frame.rowconfigure(0, weight=1)
        output_frame.columnconfigure(0, weight=1)
        self.build_output = tk.Text(output_frame, wrap='none', state='disabled',
                                    background=self.palette['editor'], foreground=self.palette['text'],
                                    insertbackground=self.palette['text'], font=('Consolas', 9), relief='flat')
        self.build_output.grid(row=0, column=0, sticky='nsew')
        output_ybar = ttk.Scrollbar(output_frame, orient='vertical', command=self.build_output.yview)
        output_ybar.grid(row=0, column=1, sticky='ns')
        output_xbar = ttk.Scrollbar(output_frame, orient='horizontal', command=self.build_output.xview)
        output_xbar.grid(row=1, column=0, sticky='ew')
        self.build_output.configure(yscrollcommand=output_ybar.set, xscrollcommand=output_xbar.set)

        self.download_panel.columnconfigure(0, weight=1)
        ttk.Button(self.download_panel, text='\u4e0b\u8f7d\u5e76\u6821\u9a8c', style='Accent.TButton',
                   command=self.start_flash).grid(row=0, column=0, sticky='ew', pady=(0, 8))
        firmware_row = ttk.Frame(self.download_panel)
        firmware_row.grid(row=1, column=0, sticky='ew', pady=(0, 3))
        ttk.Label(firmware_row, text='\u56fa\u4ef6\u6587\u4ef6').pack(side='left')
        ttk.Button(firmware_row, text='\u9009\u62e9', command=self.choose_firmware).pack(side='right')
        ttk.Entry(self.download_panel, textvariable=self.firmware_var).grid(
            row=2, column=0, sticky='ew', pady=(0, 8))

        ttk.Label(self.debug_panel, text='\u76ee\u6807\u8fde\u63a5', style='Section.TLabel').pack(anchor='w')
        connection_status = ttk.Label(self.debug_panel, textvariable=self.connection_var, style='Muted.TLabel')
        connection_status.pack(anchor='w', fill='x', pady=(4, 10))
        connection_status.bind('<Configure>', lambda event: connection_status.configure(
            wraplength=max(80, event.width - 4)))
        ttk.Button(self.debug_panel, text='\u8fde\u63a5\u8bbe\u7f6e',
                   command=lambda: self.show_config('connection')).pack(fill='x', pady=2)
        ttk.Separator(self.debug_panel).pack(fill='x', pady=9)
        ttk.Label(self.debug_panel, text='Agent', style='Section.TLabel').pack(anchor='w')
        ttk.Label(self.debug_panel, textvariable=self.right_agent_var, style='Muted.TLabel').pack(anchor='w', pady=4)
        ttk.Button(self.debug_panel, text='Agent \u8bbe\u7f6e', command=self.show_agent).pack(fill='x', pady=2)
        self._set_right_panel('monitor')

    def _set_right_panel(self, mode):
        panels = {'monitor': self.monitor_panel, 'compile': self.compile_panel,
                  'download': self.download_panel, 'debug': self.debug_panel}
        panel = panels.get(mode, self.debug_panel)
        for item in panels.values():
            item.grid_remove()
        panel.grid()
        self.right_mode.set(mode if mode in panels else 'debug')
        for key, button in self.right_mode_buttons.items():
            active = key == self.right_mode.get()
            button.configure(background=self.palette['hover'] if active else self.palette['panel'],
                             foreground=self.palette['text'] if active else self.palette['muted'])

    def _layout_monitor_controls(self, event=None):
        width = event.width if event is not None else self.right_content.winfo_width()
        wide = width >= 250
        if getattr(self, '_sample_controls_wide', None) == wide:
            return
        sample = self.sample_rate_label.master
        for column in range(4):
            sample.columnconfigure(column, weight=0)
        if wide:
            self.sample_rate_label.grid(row=0, column=0, sticky='w')
            self.sample_rate_box.grid(row=0, column=1, sticky='ew', padx=(5, 8))
            self.display_label.grid(row=0, column=2, sticky='w', padx=(0, 3))
            self.display_format_box.grid(row=0, column=3, sticky='ew')
            sample.columnconfigure(1, weight=1)
            sample.columnconfigure(3, weight=1)
        else:
            self.sample_rate_label.grid(row=0, column=0, sticky='w', pady=(0, 3))
            self.sample_rate_box.grid(row=0, column=1, sticky='ew', padx=(6, 0), pady=(0, 3))
            self.display_label.grid(row=1, column=0, sticky='w')
            self.display_format_box.grid(row=1, column=1, sticky='ew', padx=(6, 0))
            sample.columnconfigure(1, weight=1)
        self._sample_controls_wide = wide

    def _resize_watch_columns(self, event=None):
        width = self.watch_tree.winfo_width() - 4
        if width < 80:
            return
        address = round(width * .18)
        value = round(width * .26)
        kind = round(width * .16)
        expression = width - address - value - kind
        for column, column_width in (
            ('#0', expression), ('address', address), ('type', kind), ('value', value),
        ):
            self.watch_tree.column(column, width=column_width)

    def _resize_symbol_columns(self, event=None):
        width = self.symbol_tree.winfo_width() - 4
        if width < 80:
            return
        address = round(width * .26)
        kind = round(width * .22)
        self.symbol_tree.column('#0', width=width - address - kind)
        self.symbol_tree.column('address', width=address)
        self.symbol_tree.column('type', width=kind)

    def toggle_right_sidebar(self):
        if self.right_sidebar_visible:
            self.content_split.forget(self.right_dock_shell)
            self.right_sidebar_visible = False
        else:
            self.content_split.add(self.right_dock_shell, weight=0)
            self.right_sidebar_visible = True
        self._schedule_split_redraw()

    def _schedule_split_redraw(self, event=None, force=False):
        if sys.platform != 'win32':
            return
        pending = getattr(self, '_split_redraw_after', None)
        if pending is not None:
            if not force:
                return
            self.after_cancel(pending)
            self._split_redraw_after = None
        self._split_redraw_after = self.after(16, self._redraw_split)

    def _redraw_split(self):
        self._split_redraw_after = None
        if self.content_split.winfo_viewable():
            self._redraw_window(self.content_split.winfo_id(), immediate=False)

    def _finish_split_resize(self, event=None):
        self._schedule_split_redraw(force=True)

    def toggle_left_sidebar(self):
        if self.active_panel is not None:
            self.hide_config()
        else:
            self.show_config('explorer')

    def _build_ui(self):
        self._apply_theme()
        self.config_panels = {}
        self.active_panel = None
        self.active_workspace = None
        self.open_workspaces = set()
        self._build_menu()
        self.info_row = tk.Canvas(self, height=48, background=self.palette['background'],
                                  borderwidth=0, highlightthickness=0)
        self.info_row.pack(side='bottom', fill='x')
        self.info_row.bind('<Configure>', self._draw_bottom_bar, add='+')
        self._bottom_windows = {}
        workspace = tk.Frame(self, background=self.palette['background'], borderwidth=0,
                             highlightthickness=0)
        self.workspace_shell = workspace
        self._pane_shells = set()
        workspace.pack(fill='both', expand=True)
        self.sidebar_shell = tk.Frame(workspace, background=self.pane_outline, borderwidth=0,
                                      highlightthickness=0, width=42)
        self.sidebar_shell._round_radius = 18
        self._pane_shells.add(self.sidebar_shell)
        self.sidebar_shell.pack(side='left', fill='y', padx=(4, 2), pady=3)
        self.sidebar_shell.pack_propagate(False)
        self.sidebar = ttk.Frame(self.sidebar_shell, style='Sidebar.TFrame', width=40)
        self.sidebar.pack(fill='both', expand=True, padx=1, pady=1)
        self.sidebar.pack_propagate(False)
        self.sidebar._round_radius = 16
        self._round_panel(self.sidebar)
        self._round_panel(self.sidebar_shell)
        self.sidebar_buttons = {}
        self._sidebar_button_names = {}
        for label, name in [('\u8d44\u6e90\u7ba1\u7406\u5668', 'explorer'), ('\u8fde\u63a5\u8bbe\u7f6e', 'connection'), ('\u89c2\u6d4b\u53d8\u91cf', 'variables'), ('\u56fa\u4ef6\u70e7\u5f55', 'flash')]:
            button = tk.Button(self.sidebar, text=label,
                               background=self.palette['panel'], foreground=self.palette['muted'],
                               activebackground=self.palette['hover'], activeforeground=self.palette['text'],
                               relief='flat', borderwidth=0, highlightthickness=1,
                               highlightbackground=self.palette['panel'], highlightcolor=self.palette['accent'],
                               height=36, pady=0, takefocus=True,
                               command=lambda n=name: self.show_config(n, toggle=True))
            button.pack(side='top', fill='x', pady=4)
            self._bind_sidebar_tooltip(button, label)
            self.sidebar_buttons[label] = button
            self._sidebar_button_names[label] = name
        self._agent_activity_icon = make_icon(self, 'agent', self.palette['muted'])
        self._bottom_items = {
            'agent': self.info_row.create_image(
                31, 24, image=self._agent_activity_icon, anchor='center', tags=('agent-control',)),
        }
        self.info_row.tag_bind('agent-control', '<Button-1>', lambda _: self.show_agent())
        self._quick_connect_icon = make_icon(self, 'connection', self.palette['muted'], 18)
        self.quick_connect_button = tk.Button(
            self.info_row, image=self._quick_connect_icon, command=self.toggle_quick_connection,
            background=self.palette['background'], activebackground=self.palette['hover'],
            relief='flat', borderwidth=0, width=36, height=32, anchor='center',
            padx=0, pady=0, highlightthickness=0)
        self._bottom_windows['quick_connect'] = self.info_row.create_window(
            70, 24, window=self.quick_connect_button, width=36, height=32, anchor='center')
        self._bind_sidebar_tooltip(self.quick_connect_button, '连接或断开 ST-Link / CMSIS-DAP')
        self.settings_button = tk.Button(self.sidebar, text='个性化',
                                        background=self.palette['panel'], foreground=self.palette['muted'],
                                        activebackground=self.palette['hover'], activeforeground=self.palette['text'],
                                        borderwidth=0, highlightthickness=1,
                                        highlightbackground=self.palette['panel'], highlightcolor=self.palette['accent'],
                                        height=36, pady=0,
                                        command=lambda: self.show_appearance(toggle=True))
        self.settings_button.pack(side='bottom', fill='x', pady=6)
        self._bind_sidebar_tooltip(self.settings_button, '个性化')
        self.run_toolbar = ttk.Frame(self.sidebar, style='Sidebar.TFrame')
        self.run_toolbar.pack(side='bottom', fill='x', pady=(0, 4))
        self.run_toolbar_buttons = {}
        for name, icon_name, command, hint in (
            ('run', 'play', lambda: self.control_cpu('resume'), '运行 CPU'),
            ('reset', 'refresh', lambda: self.control_cpu('reset'), '复位运行'),
            ('pause', 'pause', lambda: self.control_cpu('halt'), '暂停 CPU'),
            ('build', 'build', self.build_mdk5, '编译'),
            ('flash', 'download', self.start_flash, '烧录'),
        ):
            image = make_icon(self, icon_name, self.palette['muted'], 18)
            button = tk.Button(self.run_toolbar, image=image, background=self.palette['panel'],
                               activebackground=self.palette['hover'], relief='flat', borderwidth=0,
                               width=36, height=28, padx=0, pady=0, highlightthickness=0,
                               command=command)
            button.pack(fill='x', pady=1)
            button._run_icon = image
            button._run_icon_name = icon_name
            self.run_toolbar_buttons[name] = button
            self._bind_sidebar_tooltip(button, hint)
        self.content_split = ttk.Panedwindow(workspace, orient='horizontal')
        self.content_split.pack(fill='both', expand=True, padx=3, pady=3)
        self.content_split.bind('<Configure>', self._schedule_split_redraw, add='+')
        self.content_split.bind('<B1-Motion>', self._schedule_split_redraw, add='+')
        self.content_split.bind('<ButtonRelease-1>', self._finish_split_resize, add='+')
        self.dock_shell = tk.Frame(self.content_split, background=self.pane_outline,
                                   borderwidth=0, highlightthickness=0, width=202)
        self.dock_shell._round_radius = 18
        self._pane_shells.add(self.dock_shell)
        self.dock = ttk.Frame(self.dock_shell, width=200)
        self.dock.pack(fill='both', expand=True, padx=1, pady=1)
        self.dock._round_radius = 16
        self.dock.rowconfigure(0, weight=1)
        self.dock.columnconfigure(0, weight=1)
        self.dock.grid_propagate(False)
        self._round_panel(self.dock)
        self._round_panel(self.dock_shell)
        self.workspace_panel_shell = tk.Frame(self.content_split, background=self.pane_outline,
                                              borderwidth=0, highlightthickness=0)
        self.workspace_panel_shell._round_radius = 18
        self._pane_shells.add(self.workspace_panel_shell)
        self.workspace_area = ttk.Frame(self.workspace_panel_shell)
        self.workspace_area.pack(fill='both', expand=True, padx=1, pady=1)
        self.workspace_area._round_radius = 16
        self.workspace_area.columnconfigure(0, weight=1)
        self.workspace_area.rowconfigure(1, weight=1)
        self._round_panel(self.workspace_area)
        self._round_panel(self.workspace_panel_shell)
        self.content_split.add(self.workspace_panel_shell, weight=12)
        self._build_workspace_switcher()
        self.workspace_body = ttk.Frame(self.workspace_area)
        self.workspace_body.grid(row=1, column=0, sticky='nsew')
        self.workspace_pages = {}
        self._visible_workspace_page = None
        self.welcome_page = ttk.Frame(self.workspace_body)
        welcome = ttk.Frame(self.welcome_page)
        welcome.place(relx=.5, rely=.48, anchor='center')
        welcome_icon = self._icon.subsample(2, 2) if hasattr(self, '_icon') else make_icon(self, 'agent', self.palette['border'], 128)
        ttk.Label(welcome, image=welcome_icon).pack(pady=(0, 22))
        self._welcome_icon = welcome_icon
        ttk.Label(welcome, text='ChipView', style='Section.TLabel', font=('Segoe UI', 25, 'bold')).pack(pady=(0, 8))
        ttk.Label(welcome, text='\u6253\u5f00\u5de5\u7a0b\u6216\u9009\u62e9\u4e00\u4e2a\u5de5\u4f5c\u533a\u5f00\u59cb\u8c03\u8bd5', style='Muted.TLabel').pack(pady=(0, 22))
        welcome_actions = ttk.Frame(welcome)
        welcome_actions.pack()
        ttk.Button(welcome_actions, text='\u6253\u5f00\u5de5\u7a0b', style='Accent.TButton', command=self.open_project).pack(side='left', padx=5)
        ttk.Button(welcome_actions, text='\u6253\u5f00\u6e90\u6587\u4ef6', command=self.open_editor_file).pack(side='left', padx=5)
        ttk.Button(welcome_actions, text='\u5f00\u59cb\u76d1\u89c6', command=lambda: self.show_workspace('monitor')).pack(side='left', padx=5)
        self._build_right_sidebar()
        root = ttk.Frame(self.workspace_body, padding=(10, 8, 10, 6))
        self.workspace_pages['monitor'] = root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        self.editor_page = ttk.Frame(self.workspace_body, padding=(12, 10))
        self.memory_page = ttk.Frame(self.workspace_body, padding=(12, 10))
        self.workspace_pages['editor'] = self.editor_page
        self.workspace_pages['memory'] = self.memory_page
        self.wheel_prbs_page = WheelPrbsWindow(self.workspace_body, self)
        self.workspace_pages['wheel_prbs'] = self.wheel_prbs_page
        connection_body = self._create_config_panel('connection', '连接设置')
        variables_body = self._create_config_panel('variables', '观测变量')
        variables_body.rowconfigure(1, weight=1)
        flash_body = self._create_config_panel('flash', '固件烧录')
        explorer_body = self._create_config_panel('explorer', '资源管理器')
        self._build_explorer(explorer_body)
        self._build_project_options(connection_body)
        self._build_editor(self.editor_page)
        self.memory_view = MemoryView(self.memory_page, self)
        self.memory_view.pack(fill='both', expand=True)
        self._highlight_sidebar()

        connect = ttk.LabelFrame(connection_body, text='ST-Link / CMSIS-DAP', padding=10)
        connect.grid(row=0, column=0, sticky='ew')
        connect.columnconfigure(1, weight=1)
        ttk.Label(connect, text='探针').grid(row=0, column=0, columnspan=2, sticky='w')
        self.probe_combo = ttk.Combobox(connect, textvariable=self.probe_var, state='readonly', width=20)
        self.probe_combo.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(3, 8))
        ttk.Label(connect, text='目标').grid(row=2, column=0, columnspan=2, sticky='w')
        self.target_combo = ttk.Combobox(connect, textvariable=self.target_var, values=COMMON_TARGETS, width=20)
        self.target_combo.grid(row=3, column=0, columnspan=2, sticky='ew', pady=(3, 8))
        self.target_combo.bind('<<ComboboxSelected>>', self._target_changed)
        ttk.Label(connect, text='SWD kHz').grid(row=4, column=0, columnspan=2, sticky='w')
        ttk.Combobox(connect, textvariable=self.clock_var,
                     values=SWD_FREQUENCY_OPTIONS_KHZ, width=7).grid(
                         row=5, column=0, columnspan=2, sticky='ew', pady=(3, 0))
        actions = ttk.Frame(connect)
        actions.grid(row=6, column=0, columnspan=2, sticky='ew', pady=8)
        for index, (text, command, style_name) in enumerate((
            ('连接', self.connect_probe, 'Accent.TButton'),
            ('断开', self.disconnect_probe, 'TButton'),
            ('刷新', self.refresh_probes, 'TButton'),
        )):
            ttk.Button(actions, text=text, style=style_name, command=command).grid(
                row=index // 2, column=index % 2, columnspan=2 if index == 2 else 1,
                sticky='ew', padx=2, pady=2)
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        ttk.Label(connect, text='设备包').grid(row=7, column=0, columnspan=2, sticky='w')
        ttk.Entry(connect, textvariable=self.pack_var).grid(row=8, column=0, columnspan=2, sticky='ew', pady=(3, 6))
        pack_actions = ttk.Frame(connect)
        pack_actions.grid(row=9, column=0, columnspan=2, sticky='ew')
        ttk.Button(pack_actions, text='选择.pack', command=self.choose_pack).pack(fill='x', pady=2)
        ttk.Button(pack_actions, text='选择包目录',
                   command=lambda: self._choose_dir(self.pack_var)).pack(fill='x', pady=2)

        symbols = ttk.Frame(variables_body)
        symbols.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        symbols.columnconfigure(0, weight=1)
        ttk.Label(symbols, text='符号文件').grid(row=0, column=0, columnspan=2, sticky='w')
        ttk.Entry(symbols, textvariable=self.elf_var).grid(row=1, column=0, columnspan=2, sticky='ew', pady=8)
        ttk.Button(symbols, text='加载AXF/ELF', command=self.load_symbols).grid(
            row=2, column=0, columnspan=2, sticky='ew', pady=2)
        ttk.Button(symbols, text='核对芯片固件', command=self.check_symbols).grid(
            row=3, column=0, columnspan=2, sticky='ew', pady=2)

        left = ttk.Frame(variables_body)
        left.grid(row=1, column=0, sticky='nsew')
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        search = ttk.Frame(left)
        search.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        search.columnconfigure(0, weight=1)
        entry = ttk.Entry(search, textvariable=self.filter_var)
        entry.grid(row=0, column=0, sticky='ew')
        entry.bind('<Return>', lambda _: self.filter_symbols())
        ttk.Button(search, text='筛选', command=self.filter_symbols).grid(row=0, column=1, padx=5)
        self.symbol_tree = ttk.Treeview(left, columns=('address', 'type'), selectmode='extended')
        self.symbol_tree.heading('#0', text='变量')
        self.symbol_tree.heading('address', text='地址')
        self.symbol_tree.heading('type', text='类型')
        self.symbol_tree.column('#0', width=220)
        self.symbol_tree.column('address', width=95, stretch=True)
        self.symbol_tree.column('type', width=100, stretch=True)
        self.symbol_tree.bind('<Configure>', self._resize_symbol_columns, add='+')
        self.symbol_tree.grid(row=1, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(left, orient='vertical', command=self.symbol_tree.yview)
        scroll.grid(row=1, column=1, sticky='ns')
        self.symbol_tree.configure(yscrollcommand=scroll.set)
        self.symbol_tree.bind('<<TreeviewOpen>>', self._expand_symbol)
        self.symbol_tree.bind('<Double-1>', lambda _: self.add_selected())
        ttk.Button(left, text='添加选中变量 / 结构体成员', command=self.add_selected).grid(row=2, column=0, sticky='ew', pady=6)
        expr = ttk.Frame(left)
        expr.grid(row=3, column=0, sticky='ew')
        expr.columnconfigure(0, weight=1)
        ttk.Entry(expr, textvariable=self.expr_var).grid(row=0, column=0, sticky='ew', pady=(0, 3))
        ttk.Button(expr, text='按表达式添加', command=self.add_expression).grid(
            row=1, column=0, sticky='ew')
        ttk.Label(left, text='例：g_odom[0].state.distance_mm', style='Muted.TLabel').grid(row=4, column=0, sticky='w', pady=4)
        manual = ttk.LabelFrame(left, text='手动地址', padding=6)
        manual.grid(row=5, column=0, sticky='ew', pady=4)
        manual.columnconfigure(0, weight=1)
        ttk.Entry(manual, textvariable=self.address_var, width=14).grid(row=0, column=0, sticky='ew', pady=2)
        ttk.Combobox(manual, textvariable=self.type_var, values=list(SCALAR_FORMATS),
                     state='readonly', width=8).grid(row=1, column=0, sticky='ew', pady=2)
        ttk.Button(manual, text='添加', command=self.add_address).grid(
            row=2, column=0, sticky='ew', pady=2)

        self.wave_toolbar = self._new_wave_toolbar(root)
        self.wave_toolbar.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        wave = ttk.Frame(root)
        wave.grid(row=1, column=0, sticky='nsew')
        wave.columnconfigure(0, weight=1)
        wave.rowconfigure(0, weight=1)
        self.canvas = self._new_wave_canvas(wave)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.measure_label = ttk.Label(wave, textvariable=self.plot_measure_var, style='Muted.TLabel', wraplength=800)
        self.measure_label.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        self.measure_label.bind('<Configure>', lambda event: self.measure_label.configure(wraplength=max(1, event.width)))
        self.context_info_frame = ttk.Frame(self.info_row, style='BottomBar.TFrame')
        self.rate_label = ttk.Label(self.context_info_frame, textvariable=self.rate_var,
                                    style='BottomBar.TLabel')
        self.editor_info_label = ttk.Label(self.context_info_frame, textvariable=self.editor_status_var,
                                           style='BottomBar.TLabel')
        self.rate_label.pack(side='right')
        self.status_label = ttk.Label(self.info_row, textvariable=self.status_var, style='BottomBar.TLabel',
                                      anchor='center', justify='center', width=1)
        self.connection_frame = ttk.Frame(self.info_row, style='BottomBar.TFrame')
        self.connection_dot = ttk.Label(self.connection_frame, text='●', style='BottomBar.TLabel')
        self.connection_dot.pack(side='left', padx=(0, 6))
        self.connection_label = ttk.Label(self.connection_frame, textvariable=self.connection_var,
                                          style='BottomBar.TLabel')
        self.connection_label.pack(side='left')
        self._bottom_windows.update({
            'status': self.info_row.create_window(0, 24, window=self.status_label, anchor='center'),
            'connection': self.info_row.create_window(0, 24, window=self.connection_frame, anchor='e'),
            'context': self.info_row.create_window(0, 24, window=self.context_info_frame, anchor='e'),
        })
        self.context_info_frame.bind('<Configure>', lambda event: self._schedule_bottom_bar_layout(), add='+')
        self.connection_frame.bind('<Configure>', lambda event: self._schedule_bottom_bar_layout(), add='+')
        self._draw_bottom_bar()
        self.status_label.bind('<Configure>', lambda event: self.status_label.configure(wraplength=max(1, event.width)))

        flash = ttk.LabelFrame(flash_body, text='SWD固件烧录', padding=8)
        flash.grid(row=0, column=0, sticky='ew')
        flash.columnconfigure(0, weight=1)
        ttk.Entry(flash, textvariable=self.firmware_var).grid(row=0, column=0, columnspan=4, sticky='ew')
        ttk.Button(flash, text='选择固件', command=self.choose_firmware).grid(row=0, column=4, padx=5)
        options = ttk.Frame(flash)
        options.grid(row=1, column=0, columnspan=5, sticky='ew', pady=10)
        ttk.Label(options, text='BIN地址').pack(side='left')
        ttk.Entry(options, textvariable=self.base_var, width=14).pack(side='left', padx=(6, 18))
        ttk.Checkbutton(options, text='整片擦除', variable=self.full_erase_var).pack(side='left')
        self.flash_button = ttk.Button(flash, text='烧录并校验', style='Accent.TButton', command=self.start_flash)
        self.flash_button.grid(row=2, column=0, columnspan=5, sticky='ew', pady=8)
        ttk.Progressbar(flash, variable=self.flash_progress, maximum=100).grid(row=3, column=0, columnspan=5, sticky='ew', pady=(0, 8))
        self.main_flash_progress = ttk.Progressbar(self.workspace_area, variable=self.flash_progress, maximum=100)
        self.main_flash_progress.grid(row=3, column=0, sticky='ew', padx=12, pady=(0, 5))
        self.main_flash_progress.grid_remove()
        self.show_welcome()

    def _build_menu(self):
        self.menu_bar = tk.Menu(self, tearoff=False)
        file_menu = tk.Menu(self.menu_bar, tearoff=False)
        file_menu.add_command(label='打开工程目录…', command=self.open_project)
        file_menu.add_command(label='打开源文件…', command=self.open_editor_file)
        file_menu.add_command(label='保存', command=self._save_active_workspace, accelerator='Ctrl+S')
        file_menu.add_command(label='关闭标签页', command=self._close_active_workspace, accelerator='Ctrl+W')
        file_menu.add_separator()
        file_menu.add_command(label='退出', command=self.close)
        self.config_menu = file_menu
        self.menu_bar.add_cascade(label='文件', menu=file_menu)
        edit_menu = tk.Menu(self.menu_bar, tearoff=False)
        edit_menu.add_command(label='撤销', command=lambda: self._editor_menu_event('<Control-z>'), accelerator='Ctrl+Z')
        edit_menu.add_command(label='重做', command=lambda: self._editor_menu_event('<Control-y>'), accelerator='Ctrl+Y')
        edit_menu.add_separator()
        edit_menu.add_command(label='剪切', command=lambda: self._editor_menu_event('<<Cut>>'), accelerator='Ctrl+X')
        edit_menu.add_command(label='复制', command=lambda: self._editor_menu_event('<<Copy>>'), accelerator='Ctrl+C')
        edit_menu.add_command(label='粘贴', command=lambda: self._editor_menu_event('<<Paste>>'), accelerator='Ctrl+V')
        self.menu_bar.add_cascade(label='编辑', menu=edit_menu)
        select_menu = tk.Menu(self.menu_bar, tearoff=False)
        select_menu.add_command(label='全选', command=lambda: self._editor_menu_event('<<SelectAll>>'), accelerator='Ctrl+A')
        self.menu_bar.add_cascade(label='选择', menu=select_menu)
        view_menu = tk.Menu(self.menu_bar, tearoff=False)
        view_menu.add_command(label='资源管理器', command=lambda: self.show_config('explorer'))
        view_menu.add_command(label='右侧栏', command=self.toggle_right_sidebar)
        view_menu.add_command(label='监视', command=lambda: self.show_workspace('monitor'))
        view_menu.add_command(label='代码', command=lambda: self.show_workspace('editor'))
        self.menu_bar.add_cascade(label='查看', menu=view_menu)
        goto_menu = tk.Menu(self.menu_bar, tearoff=False)
        goto_menu.add_command(label='转到行…', command=self.go_to_editor_line, accelerator='Ctrl+G')
        goto_menu.add_command(label='查找…', command=self.focus_editor_find, accelerator='Ctrl+F')
        tools_menu = tk.Menu(self.menu_bar, tearoff=False)
        tools_menu.add_command(label='轮式底盘 PRBS 辨识', command=lambda: self.show_workspace('wheel_prbs'))
        tools_menu.add_command(label='波形分析与记录…', command=self.show_analysis)
        tools_menu.add_command(label='调试面板…', command=self.show_debug)
        tools_menu.add_command(label='暂停后快照', command=lambda: self.worker.submit('debug_action', 'snapshot'))
        help_menu = tk.Menu(self.menu_bar, tearoff=False)
        help_menu.add_command(label='检查软件更新', command=self.check_for_updates)
        help_menu.add_separator()
        help_menu.add_command(label='关于 ChipView…', command=self.show_about)
        self.menu_bar.add_cascade(label='转到', menu=goto_menu)
        self.menu_bar.add_cascade(label='工具', menu=tools_menu)
        self.menu_bar.add_cascade(label='帮助', menu=help_menu)
        # 使用应用内菜单栏统一深色外观，保留原菜单对象和命令。
        self.menu_strip = tk.Frame(self, background=self.palette['panel'], height=32, borderwidth=0,
                                   highlightthickness=0)
        self.menu_strip.pack(side='top', fill='x')
        if hasattr(self, '_icon'):
            self._menu_icon = self._icon.subsample(12, 12)
            tk.Label(self.menu_strip, image=self._menu_icon, background=self.palette['panel'],
                     padx=8).pack(side='left', padx=(8, 0))
        self.menu_buttons = {}
        self.menus = {'文件': file_menu, '编辑': edit_menu, '选择': select_menu, '查看': view_menu,
                      '转到': goto_menu, '工具': tools_menu, '帮助': help_menu}
        for label, menu in self.menus.items():
            button = tk.Button(self.menu_strip, text=label, background=self.palette['panel'], foreground=self.palette['text'],
                               activebackground=self.palette['hover'], activeforeground=self.palette['text'],
                               relief='flat', borderwidth=0, padx=9, pady=4, takefocus=True,
                               highlightthickness=0)
            button.configure(command=lambda b=button, m=menu: self._post_menu(b, m))
            button.pack(side='left')
            self.menu_buttons[label] = button
        self._window_control_icons = [
            make_icon(self, name, self.palette['text'], 16)
            for name in ('close', 'maximize', 'minimize')
        ]
        for icon, command in zip(self._window_control_icons,
                                 (self.close, self._toggle_maximize, self._minimize)):
            tk.Button(self.menu_strip, image=icon, command=command, background=self.palette['panel'],
                      activebackground=self.palette['hover'], relief='flat', borderwidth=0,
                      padx=0, pady=0, width=42, height=32,
                      highlightthickness=0).pack(side='right')
        self._left_layout_icon = make_icon(self, 'left-pane', self.palette['muted'], 20)
        self._right_layout_icon = make_icon(self, 'right-pane', self.palette['muted'], 20)
        self.left_layout_button = tk.Button(self.menu_strip, image=self._left_layout_icon,
                                            command=self.toggle_left_sidebar,
                                            background=self.palette['panel'], foreground=self.palette['muted'],
                                            activebackground=self.palette['hover'], relief='flat', borderwidth=0,
                                            padx=7, pady=3, highlightthickness=0)
        self.right_layout_button = tk.Button(self.menu_strip, image=self._right_layout_icon,
                                             command=self.toggle_right_sidebar,
                                             background=self.palette['panel'], foreground=self.palette['muted'],
                                             activebackground=self.palette['hover'], relief='flat', borderwidth=0,
                                             padx=7, pady=3, highlightthickness=0)
        self.right_layout_button.pack(side='right')
        self.left_layout_button.pack(side='right')
        self._release_bell_icon = make_bell_icon(
            self, self.palette['accent'] if self.release_notes_unread else self.palette['muted'],
            self.release_notes_unread, 18)
        self.release_notes_button = tk.Button(
            self.menu_strip, image=self._release_bell_icon, command=self.show_release_notes,
            background=self.palette['panel'], activebackground=self.palette['hover'],
            relief='flat', borderwidth=0, padx=8, pady=3, highlightthickness=0)
        self.release_notes_button.pack(side='right')
        self._bind_sidebar_tooltip(self.release_notes_button, '版本更新记录' +
                                   (' · 有新版本记录' if self.release_notes_unread else ''))
        self._bind_sidebar_tooltip(self.left_layout_button, '切换资源管理器')
        self._bind_sidebar_tooltip(self.right_layout_button, '切换右侧调试概览')
        drag_widgets = [self.menu_strip]
        drag_widgets.extend(widget for widget in self.menu_strip.winfo_children()
                            if isinstance(widget, tk.Label))
        for widget in drag_widgets:
            widget.bind('<Button-1>', self._move_window)
            widget.bind('<B1-Motion>', self._drag_window)
            widget.bind('<ButtonRelease-1>', self._end_window_drag)
            widget.bind('<Double-Button-1>', self._toggle_maximize)
        self.bind('<Alt-f>', lambda _: self._post_menu(self.menu_buttons['文件'], file_menu))
        self.bind_all('<F5>', self._start_sampling_shortcut)
        self.bind_all('<Shift-F5>', self._stop_sampling_shortcut)

    def _start_sampling_shortcut(self, event=None):
        self.start_samples()
        return 'break'

    def _stop_sampling_shortcut(self, event=None):
        self.worker.submit('stop_sampling')
        return 'break'

    def _editor_menu_event(self, sequence):
        widget = self.focus_get()
        if widget is not None and hasattr(widget, 'event_generate'):
            widget.event_generate(sequence)

    def _post_menu(self, button, menu):
        try:
            menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        finally:
            menu.grab_release()

    def show_release_notes(self):
        try:
            lines = (APP_DIR / 'CHANGELOG.md').read_text(encoding='utf-8').splitlines()
        except OSError as exc:
            messagebox.showerror('更新记录', f'无法读取版本记录：{exc}', parent=self)
            return

        self.release_notes_seen = APP_VERSION
        self.release_notes_unread = False
        self._release_bell_icon = make_bell_icon(self, self.palette['muted'], False, 18)
        self.release_notes_button.configure(image=self._release_bell_icon)

        try:
            APPEARANCE_PATH.parent.mkdir(parents=True, exist_ok=True)
            APPEARANCE_PATH.write_text(json.dumps({
                'theme': self.theme_var.get(), 'accent': self.accent_var.get(),
                'release_notes_seen': self.release_notes_seen,
                'editor_font_size': self.editor_default_font_size,
                'swd_frequency_khz': self.swd_default_frequency_khz,
            }, ensure_ascii=False), encoding='utf-8')
        except OSError as exc:
            self.status_var.set(f'更新记录已打开，但未能保存已读状态：{exc}')

        window = tk.Toplevel(self)
        window.title('ChipView · 更新记录')
        window.configure(background=self.palette['background'])
        window.transient(self)
        self._center_window(window, 560, 620)
        window.minsize(420, 360)
        window.transient(self)
        if hasattr(self, '_icon'):
            window.iconphoto(False, self._icon)
        if sys.platform == 'win32' and (APP_DIR / 'assets/chipview.ico').exists():
            window.iconbitmap(str(APP_DIR / 'assets/chipview.ico'))

        header = ttk.Frame(window, padding=(18, 16, 18, 10))
        header.pack(fill='x')
        ttk.Label(header, text='更新记录', style='Section.TLabel',
                  font=('Microsoft YaHei UI', 15, 'bold')).pack(side='left')
        ttk.Label(header, text=f'ChipView {APP_VERSION}', style='Muted.TLabel').pack(side='right', pady=3)

        body = ttk.Frame(window, padding=(18, 0, 18, 12))
        body.pack(fill='both', expand=True)
        text = tk.Text(body, wrap='word', background=self.palette['editor'],
                       foreground=self.palette['text'], insertbackground=self.palette['text'],
                       selectbackground=self.palette['selection'], relief='flat', borderwidth=0,
                       padx=16, pady=14, spacing1=2, spacing3=5,
                       font=('Microsoft YaHei UI', 10), cursor='arrow', takefocus=True)
        scrollbar = ttk.Scrollbar(body, orient='vertical', command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        text.tag_configure('intro', foreground=self.palette['muted'], spacing3=12)
        text.tag_configure('version', foreground=self.palette['accent'],
                           font=('Microsoft YaHei UI', 12, 'bold'), spacing1=12, spacing3=4)
        text.tag_configure('item', lmargin1=12, lmargin2=18, spacing3=6)
        first_version = True
        for line in lines:
            if line.startswith('# '):
                continue
            if line.startswith('## '):
                version = line[3:].strip()
                text.insert('end', version + ('  ·  当前版本' if first_version else '') + '\n', 'version')
                first_version = False
            elif line.startswith('- '):
                text.insert('end', '•  ' + line[2:].strip() + '\n', 'item')
            elif line.strip():
                text.insert('end', line.strip() + '\n', 'intro')
            else:
                text.insert('end', '\n')
        text.configure(state='disabled')
        text.bind('<MouseWheel>', lambda event: text.yview_scroll(-1 if event.delta > 0 else 1, 'units'))
        ttk.Button(window, text='关闭', command=window.destroy).pack(side='right', padx=18, pady=(0, 14))
        window.bind('<Escape>', lambda _: window.destroy())
        window.bind('<Control-w>', lambda _: window.destroy())
        self._queue_taskbar_icon(window)
        return window

    def check_for_updates(self):
        if self.update_checking:
            return
        if not getattr(sys, 'frozen', False):
            messagebox.showinfo('检查更新', '在线更新安装仅在打包版 ChipView 中可用。', parent=self)
            return
        self.update_checking = True
        self.status_var.set('正在检查 GitHub Release…')

        def check():
            try:
                result = (check_latest_release(), '')
            except GitHubUpdateError as exc:
                result = (None, str(exc))
            self.events.put(('update_check_done', result))

        threading.Thread(target=check, name='ChipViewUpdateCheck', daemon=True).start()

    def _handle_update_check(self, payload):
        self.update_checking = False
        release, error = payload
        if error:
            self.status_var.set('检查更新失败')
            messagebox.showerror('检查更新失败', error, parent=self)
            return
        if release is None or not is_newer(release.version, APP_VERSION):
            self.status_var.set(f'当前已是最新版本 {APP_VERSION}')
            messagebox.showinfo('检查更新', f'当前版本 {APP_VERSION} 已是最新版本。', parent=self)
            return
        notes = release.notes.strip()
        if len(notes) > 1800:
            notes = notes[:1800] + '\n…'
        prompt = f'发现新版本 {release.version}，当前版本为 {APP_VERSION}。\n\n{notes or "此版本没有附带更新说明。"}\n\n现在下载并更新吗？'
        if not messagebox.askyesno('发现 ChipView 更新', prompt, parent=self, default='no'):
            return
        self.status_var.set(f'正在下载 ChipView {release.version}…')
        destination = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ChipView' / 'update' / 'ChipView.exe.new'

        def download():
            try:
                path = download_release(release, destination)
                result = (str(path), '')
            except (GitHubUpdateError, OSError) as exc:
                result = ('', str(exc))
            self.events.put(('update_download_done', (result, release.version)))

        threading.Thread(target=download, name='ChipViewUpdateDownload', daemon=True).start()

    def _handle_update_download(self, payload):
        (path, error), version = payload
        if error:
            self.status_var.set('更新下载失败')
            messagebox.showerror('更新下载失败', error, parent=self)
            return
        self.status_var.set(f'ChipView {version} 下载并校验完成')
        if not messagebox.askyesno('准备安装更新', '更新文件已校验。现在退出 ChipView 并安装更新吗？',
                                   parent=self, default='no'):
            return
        try:
            launch_update_helper(path, sys.executable, os.getpid())
        except GitHubUpdateError as exc:
            self.status_var.set('无法启动更新辅助程序')
            messagebox.showerror('无法安装更新', str(exc), parent=self)
            return
        self.close()

    def show_about(self):
        messagebox.showinfo('关于 ChipView',
                            f'ChipView\n版本 {APP_VERSION}\n\n'
                            'STM32 变量观测、波形显示与固件烧录工具\n'
                            '支持 ST-Link / CMSIS-DAP\n支持 Agent 调试接入', parent=self)

    def show_appearance(self, toggle=False):
        if 'appearance' not in self.config_panels:
            body = self._create_config_panel('appearance', '个性化')
            ttk.Label(body, text='主题').grid(row=1, column=0, sticky='w', padx=(0, 24), pady=8)
            theme = ttk.Combobox(body, textvariable=self.theme_var, values=('深色', '浅色'), state='readonly', width=16)
            theme.grid(row=1, column=1, sticky='ew')
            theme.bind('<<ComboboxSelected>>', self.change_appearance)
            ttk.Label(body, text='主题色').grid(row=2, column=0, sticky='w', pady=8)
            accent = ttk.Combobox(body, textvariable=self.accent_var, values=tuple(ACCENTS), state='readonly', width=16)
            accent.grid(row=2, column=1, sticky='ew')
            accent.bind('<<ComboboxSelected>>', self.change_appearance)
            ttk.Label(body, text='代码默认字号').grid(row=5, column=0, sticky='w', padx=(0, 24), pady=8)
            font_size = ttk.Spinbox(body, from_=8, to=24, width=8, textvariable=self.editor_font_size_var)
            font_size.grid(row=5, column=1, sticky='w')
            font_size.bind('<FocusOut>', self.change_appearance)
            font_size.bind('<Return>', self.change_appearance)
            ttk.Label(body, text='默认 SWD 频率 (kHz)').grid(row=6, column=0, sticky='w', padx=(0, 24), pady=8)
            self.swd_frequency_combo = ttk.Combobox(
                body, textvariable=self.swd_frequency_var, values=SWD_FREQUENCY_OPTIONS_KHZ,
                state='readonly', width=12)
            self.swd_frequency_combo.grid(row=6, column=1, sticky='w')
            self.swd_frequency_combo.bind('<<ComboboxSelected>>', self.change_appearance)
            ttk.Label(body, text='即时应用并自动保存', style='Muted.TLabel').grid(row=3, column=0, columnspan=2, sticky='w', pady=(16, 0))
        self.show_config('appearance', toggle=toggle)

    def change_appearance(self, event=None):
        try:
            font_size = max(8, min(24, int(self.editor_font_size_var.get())))
        except (TypeError, ValueError):
            font_size = self.editor_font_size
            self.editor_font_size_var.set(str(font_size))
        self.editor_font_size = self.editor_default_font_size = font_size
        try:
            frequency = max(10, min(20000, int(self.swd_frequency_var.get())))
        except (TypeError, ValueError):
            frequency = self.swd_default_frequency_khz
        self.swd_default_frequency_khz = frequency
        self.swd_frequency_var.set(str(frequency))
        if event is not None and event.widget is getattr(self, 'swd_frequency_combo', None):
            self.clock_var.set(str(frequency))
        for document in self._editor_documents.values():
            document['text'].configure(font=('Consolas', font_size))
        self._apply_theme()
        def recolor(widget):
            kind = widget.winfo_class()
            if kind in ('Tk', 'Toplevel'):
                widget.configure(background=self.palette['background'])
            elif kind in ('Frame', 'Label', 'Button'):
                if widget is self.workspace_shell:
                    background = self.palette['background']
                elif widget in getattr(self, '_pane_shells', ()):
                    background = self.pane_outline
                else:
                    background = self.palette['panel']
                widget.configure(background=background)
                if kind in ('Label', 'Button'):
                    widget.configure(foreground=self.palette['text'])
                if kind == 'Button':
                    widget.configure(activebackground=self.palette['hover'], activeforeground=self.palette['text'])
            elif kind == 'Canvas':
                widget.configure(background=(self.palette['background']
                                             if widget is self.info_row else self.palette['editor']))
                if widget is self.info_row:
                    self._draw_bottom_bar()
            elif kind == 'Menu':
                widget.configure(background=self.palette['panel'], foreground=self.palette['text'],
                                 activebackground=self.palette['selection'], activeforeground=self.palette['text'])
            for child in widget.winfo_children():
                recolor(child)
        recolor(self)
        self._apply_editor_theme()
        self._apply_memory_theme()
        if hasattr(self, 'memory_view'):
            self.memory_view.apply_theme()
        for button in [self.settings_button, *self.sidebar_buttons.values()]:
            button.configure(background=self.palette['panel'], foreground=self.palette['muted'],
                             activebackground=self.palette['hover'], activeforeground=self.palette['text'])
        self._highlight_sidebar()
        self._highlight_workspace()
        self._agent_activity_icon = make_icon(self, 'agent', self.palette['muted'])
        self.info_row.itemconfigure(self._bottom_items['agent'], image=self._agent_activity_icon)
        self._draw_bottom_bar()
        self.quick_connect_button.configure(
            background=self.palette['background'], activebackground=self.palette['hover'],
            anchor='center', padx=0, pady=0, highlightthickness=0)
        self._quick_connection_appearance = None
        self._set_quick_connection_state(
            'connected' if self.connected else ('pending' if self._probe_connect_pending else 'disconnected'))
        self._left_layout_icon = make_icon(self, 'explorer', self.palette['muted'], 18)
        self._right_layout_icon = make_icon(self, 'layout', self.palette['muted'], 18)
        self._release_bell_icon = make_bell_icon(
            self, self.palette['accent'] if self.release_notes_unread else self.palette['muted'],
            self.release_notes_unread, 18)
        self.release_notes_button.configure(image=self._release_bell_icon, background=self.palette['panel'])
        self.left_layout_button.configure(image=self._left_layout_icon, background=self.palette['panel'])
        self.right_layout_button.configure(image=self._right_layout_icon, background=self.palette['panel'])
        self._style_watch_rows()
        if sys.platform == 'win32':
            from ctypes import wintypes
            get_ancestor = ctypes.windll.user32.GetAncestor
            get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
            get_ancestor.restype = wintypes.HWND
            dark = ctypes.c_int(self.theme_var.get() != '浅色')
            for window in [self, self.wave_window]:
                if window is not None and window.winfo_exists():
                    hwnd = get_ancestor(window.winfo_id(), 2)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(dark), ctypes.sizeof(dark))
        self.draw_wave()
        try:
            APPEARANCE_PATH.parent.mkdir(parents=True, exist_ok=True)
            APPEARANCE_PATH.write_text(json.dumps({
                'theme': self.theme_var.get(), 'accent': self.accent_var.get(),
                'release_notes_seen': self.release_notes_seen,
                'editor_font_size': self.editor_default_font_size,
                'swd_frequency_khz': self.swd_default_frequency_khz,
            }, ensure_ascii=False), encoding='utf-8')
        except OSError as exc:
            self.status_var.set(f'个性化设置保存失败：{exc}')

    def _create_config_panel(self, name, title):
        panel = ttk.Frame(self.dock)
        header = ttk.Frame(panel, padding=(10, 6))
        header.pack(fill='x')
        ttk.Label(header, text=title, style='Section.TLabel',
                  font=('Microsoft YaHei UI', 10, 'bold')).pack(side='left')
        body = ttk.Frame(panel, padding=12)
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1)
        self.config_panels[name] = panel
        return body

    def hide_config(self):
        if self.active_panel is not None:
            self.dock.configure(width=self.dock.winfo_width())
            self.config_panels[self.active_panel].grid_remove()
            self.content_split.forget(self.dock_shell)
            self._set_left_sidebar_joined(False)
            self.active_panel = None
            self._highlight_sidebar()

    def _bind_sidebar_tooltip(self, widget, text):
        def display():
            widget._tooltip_after = None
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            if getattr(widget, '_tooltip_window', None):
                return
            tooltip = tk.Toplevel(self)
            tooltip.withdraw()
            widget._tooltip_window = tooltip
            tooltip.wm_overrideredirect(True)
            tooltip.configure(background=self.palette['border'])
            tk.Label(tooltip, text=text, background=self.palette['panel'], foreground=self.palette['text'],
                     font=('Microsoft YaHei UI', 9), padx=8, pady=4).pack(padx=1, pady=1)
            tooltip.update_idletasks()
            pointer_x, pointer_y = getattr(widget, '_tooltip_pointer', (0, 0))
            if not pointer_x and not pointer_y:
                tooltip.destroy()
                widget._tooltip_window = None
                return
            left, top = self.winfo_vrootx(), self.winfo_vrooty()
            right = left + self.winfo_vrootwidth()
            bottom = top + self.winfo_vrootheight()
            x = min(max(left, pointer_x + 12), right - tooltip.winfo_width())
            y = min(max(top, pointer_y + 12), bottom - tooltip.winfo_height())
            tooltip.geometry(f'+{x}+{y}')
            tooltip.deiconify()
            tooltip.lift(self)

        def show(event):
            widget._tooltip_pointer = (event.x_root, event.y_root)
            if getattr(widget, '_tooltip_after', None) is None:
                widget._tooltip_after = self.after(450, display)

        def hide(_event):
            callback = getattr(widget, '_tooltip_after', None)
            if callback is not None:
                self.after_cancel(callback)
                widget._tooltip_after = None
            tooltip = getattr(widget, '_tooltip_window', None)
            if tooltip is not None and tooltip.winfo_exists():
                tooltip.destroy()
            widget._tooltip_window = None

        widget.bind('<Enter>', show, add='+')
        widget.bind('<Leave>', hide, add='+')

    def _highlight_sidebar(self):
        colors = (self.palette['muted'], self.palette['accent'])
        if getattr(self, '_sidebar_icon_colors', None) != colors:
            self._sidebar_icons = {(name, active): make_icon(self, name, colors[active])
                                   for name in ('explorer', 'editor', 'connection', 'variables', 'flash', 'appearance')
                                   for active in (False, True)}
            self._sidebar_icon_colors = colors
        for label, button in self.sidebar_buttons.items():
            name = self._sidebar_button_names[label]
            active = name == self.active_panel
            button.configure(image=self._sidebar_icons[name, active],
                             background=self.palette['hover'] if active else self.palette['panel'],
                             activebackground=self.palette['hover'],
                             foreground=self.palette['text'] if active else self.palette['muted'],
                             highlightbackground=self.palette['panel'], highlightcolor=self.palette['accent'])
        self._update_agent_indicator()
        active = self.active_panel == 'appearance'
        self.settings_button.configure(image=self._sidebar_icons['appearance', active],
                                       background=self.palette['hover'] if active else self.palette['panel'],
                                       activebackground=self.palette['hover'],
                                       foreground=self.palette['text'] if active else self.palette['muted'],
                                       highlightbackground=self.palette['panel'], highlightcolor=self.palette['accent'])
        for button in getattr(self, 'run_toolbar_buttons', {}).values():
            image = make_icon(self, button._run_icon_name, self.palette['muted'], 18)
            button._run_icon = image
            button.configure(image=image, background=self.palette['panel'],
                             activebackground=self.palette['hover'])

    def show_config(self, name, toggle=False):
        if name in ('editor', 'memory'):
            if toggle and self.active_workspace == name:
                return
            self.show_workspace(name)
            if name == 'editor' and self.project_root is not None and self.active_panel != 'explorer':
                self.show_config('explorer')
            return
        if toggle and self.active_panel == name:
            self.hide_config()
            return
        if self.active_panel is not None:
            self.config_panels[self.active_panel].grid_remove()
        else:
            self.content_split.insert(0, self.dock_shell, weight=1)
            self._set_left_sidebar_joined(True)
        self.active_panel = name
        self.config_panels[name].grid(row=0, column=0, sticky='nsew')
        self._highlight_sidebar()
        if name == 'connection':
            self.refresh_probes()

    def _build_explorer(self, body):
        self.explorer_body = body
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        self.explorer_root_var = tk.StringVar(value='')
        root_row = ttk.Frame(body, style='Sidebar.TFrame', padding=(4, 1))
        root_row.grid(row=0, column=0, sticky='ew')
        root_row.columnconfigure(1, weight=1)
        self._project_root_expanded = True
        self._project_root_chevron_hovered = False
        self._project_root_empty_icon = make_tree_chevron_icon(
            self, self.palette['panel'], True, 18)
        self._project_root_chevron_icons = {
            (expanded, hovered): make_tree_chevron_icon(
                self, self.palette['accent'] if hovered else self.palette['muted'], expanded, 18)
            for expanded in (False, True) for hovered in (False, True)
        }
        self.project_root_toggle_button = tk.Button(
            root_row, image=self._project_root_chevron_icons[True, False],
            command=self._toggle_project_root, background=self.palette['panel'],
            activebackground=self.palette['hover'], relief='flat', borderwidth=0,
            padx=0, pady=0, width=28, height=26, highlightthickness=0,
            state='disabled')
        self.project_root_toggle_button.grid(row=0, column=0, sticky='w', padx=(0, 2))
        self.project_root_toggle_button.bind('<Enter>', self._project_root_chevron_enter, add='+')
        self.project_root_toggle_button.bind('<Leave>', self._project_root_chevron_leave, add='+')
        root_label = ttk.Label(root_row, textvariable=self.explorer_root_var,
                               style='Explorer.Root.TLabel', width=1)
        root_label.grid(row=0, column=1, sticky='ew')
        style = ttk.Style(self)
        style.configure('Explorer.Root.TLabel', background=self.palette['panel'],
                        foreground=self.palette['text'], font=('Microsoft YaHei UI', 10, 'bold'))

        self._explorer_icon_names = ('source', 'open', 'refresh', 'collapse')
        self._explorer_icon_shapes = {
            'source': 'file', 'open': 'folder', 'refresh': 'refresh', 'collapse': 'chevron-up',
        }
        self._explorer_icon_cache = {}
        self._explorer_icon_active = {}
        for name in self._explorer_icon_names:
            shape = self._explorer_icon_shapes[name]
            for level in range(5):
                self._explorer_icon_cache[name, level] = make_icon_opacity(
                    self, shape, self.palette['muted'], 16, level / 4)
            self._explorer_icon_active[name] = make_icon_opacity(
                self, shape, self.palette['accent'], 16, 1)
        self._explorer_hovered_icon = None
        self._explorer_toolbar_buttons = {}
        self._explorer_fade_level = 0
        self._explorer_fade_target = 0
        self._explorer_fade_after = None
        self._explorer_leave_after = None
        actions = (
            ('source', self.open_editor_file, '\u6253\u5f00\u6587\u4ef6'),
            ('open', self.open_project, '\u6253\u5f00\u6587\u4ef6\u5939'),
            ('refresh', self.refresh_project, '\u5237\u65b0'),
            ('collapse', self._collapse_project_tree, '\u6298\u53e0\u6587\u4ef6\u5939'),
        )
        for column, (name, command, hint) in enumerate(actions, start=2):
            button = tk.Button(
                root_row, image=self._explorer_icon_cache[name, 0], command=command,
                background=self.palette['panel'], activebackground=self.palette['hover'],
                relief='flat', borderwidth=0, padx=0, pady=0, width=27, height=26,
                highlightthickness=0, cursor='hand2')
            button.grid(row=0, column=column, padx=0)
            button.bind('<Enter>', lambda event, icon=name: self._explorer_toolbar_enter(event, icon), add='+')
            button.bind('<Leave>', lambda event, icon=name: self._explorer_toolbar_leave(event, icon), add='+')
            self._bind_sidebar_tooltip(button, hint)
            self._explorer_toolbar_buttons[name] = button

        self.tree_frame = ttk.Frame(body)
        self.tree_frame.grid(row=1, column=0, sticky='nsew')
        self.tree_frame.rowconfigure(0, weight=1)
        self.tree_frame.columnconfigure(0, weight=1)
        project_style = ttk.Style(self)
        project_style.layout('Project.Treeview.Item', [
            ('Treeitem.padding', {'sticky': 'nswe', 'children': [
                ('Treeitem.image', {'side': 'left', 'sticky': ''}),
                ('Treeitem.text', {'sticky': 'nswe'}),
            ]}),
        ])
        project_style.layout('Project.Treeview', [
            ('Treeview.treearea', {'sticky': 'nswe'}),
        ])
        project_style.configure('Project.Treeview', rowheight=24, background=self.palette['panel'],
                                fieldbackground=self.palette['panel'], foreground=self.palette['text'],
                                borderwidth=0, relief='flat', indent=20, font=('Microsoft YaHei UI', 9))
        self.project_tree = ttk.Treeview(self.tree_frame, show='tree', selectmode='browse',
                                         style='Project.Treeview')
        self.project_tree.grid(row=0, column=0, sticky='nsew')
        self.explorer_scrollbar = tk.Scrollbar(
            self.tree_frame, orient='vertical', command=self.project_tree.yview,
            width=1, background=self.palette['panel'], troughcolor=self.palette['panel'],
            activebackground=self.palette['accent'], highlightthickness=0, bd=0, relief='flat')
        self.explorer_scrollbar.grid(row=0, column=1, sticky='ns')
        self.project_tree.configure(yscrollcommand=self.explorer_scrollbar.set)
        self.project_tree.bind('<Button-1>', self._project_tree_click, add='+')
        self.project_tree.bind('<<TreeviewOpen>>', self._expand_project_folder)
        self.project_tree.bind('<<TreeviewClose>>', self._collapse_project_folder_event)
        self.project_tree.bind('<Double-1>', self._open_project_file)
        self._project_paths = {}
        self._project_folder_icons = {
            False: make_tree_chevron_icon(self, self.palette['muted'], False),
            True: make_tree_chevron_icon(self, self.palette['muted'], True),
        }
        self._project_file_icons = {}
        self.project_path_var = tk.StringVar(value='\u5c1a\u672a\u6253\u5f00\u5de5\u7a0b')
        self._explorer_hover_widgets = [
            body, root_row, root_label, self.project_root_toggle_button, self.tree_frame,
            self.project_tree, self.explorer_scrollbar, *self._explorer_toolbar_buttons.values(),
        ]
        for widget in self._explorer_hover_widgets:
            widget.bind('<Enter>', self._explorer_pointer_enter, add='+')
            widget.bind('<Leave>', self._explorer_pointer_leave, add='+')
        self._apply_explorer_fade()

    def _toggle_project_root(self):
        if self.project_root is None:
            return
        self._project_root_expanded = not self._project_root_expanded
        if self._project_root_expanded:
            self.tree_frame.grid()
        else:
            self.tree_frame.grid_remove()
        self._update_project_root_chevron()

    def _update_project_root_chevron(self):
        icon = (self._project_root_chevron_icons[
            self._project_root_expanded, self._project_root_chevron_hovered]
            if self.project_root is not None else self._project_root_empty_icon)
        self.project_root_toggle_button.configure(image=icon)

    def _project_root_chevron_enter(self, event=None):
        self._project_root_chevron_hovered = True
        self._update_project_root_chevron()

    def _project_root_chevron_leave(self, event=None):
        self._project_root_chevron_hovered = False
        self._update_project_root_chevron()

    def _explorer_pointer_enter(self, event=None):
        pending = self._explorer_leave_after
        if pending is not None:
            self.after_cancel(pending)
            self._explorer_leave_after = None
        self._set_explorer_fade_target(4)

    def _explorer_pointer_leave(self, event=None):
        if self._explorer_leave_after is None:
            self._explorer_leave_after = self.after(70, self._finish_explorer_pointer_leave)

    def _finish_explorer_pointer_leave(self):
        self._explorer_leave_after = None
        x, y = self.winfo_pointerx(), self.winfo_pointery()
        left, top = self.explorer_body.winfo_rootx(), self.explorer_body.winfo_rooty()
        inside = left <= x < left + self.explorer_body.winfo_width() and top <= y < top + self.explorer_body.winfo_height()
        self._set_explorer_fade_target(4 if inside else 0)

    def _set_explorer_fade_target(self, target):
        self._explorer_fade_target = target
        if self._explorer_fade_after is None and self._explorer_fade_level != target:
            self._explorer_fade_after = self.after(24, self._step_explorer_fade)

    def _step_explorer_fade(self):
        self._explorer_fade_after = None
        if self._explorer_fade_level < self._explorer_fade_target:
            self._explorer_fade_level += 1
        elif self._explorer_fade_level > self._explorer_fade_target:
            self._explorer_fade_level -= 1
        self._apply_explorer_fade()
        if self._explorer_fade_level != self._explorer_fade_target:
            self._explorer_fade_after = self.after(24, self._step_explorer_fade)

    def _blend_explorer_color(self, background, foreground, opacity):
        base = tuple(int(background[index:index + 2], 16) for index in (1, 3, 5))
        tint = tuple(int(foreground[index:index + 2], 16) for index in (1, 3, 5))
        channels = [round(a + (b - a) * opacity) for a, b in zip(base, tint)]
        return '#%02x%02x%02x' % tuple(channels)

    def _apply_explorer_fade(self):
        level = self._explorer_fade_level
        for name, button in self._explorer_toolbar_buttons.items():
            image = (self._explorer_icon_active[name] if self._explorer_hovered_icon == name
                     else self._explorer_icon_cache[name, level])
            button.configure(image=image)
        thumb = self._blend_explorer_color(self.palette['panel'], self.palette['muted'], level / 4)
        widths = (1, 3, 5, 7, 9)
        self.explorer_scrollbar.configure(
            width=widths[level], background=thumb, troughcolor=self.palette['panel'],
            activebackground=self.palette['accent'])

    def _explorer_toolbar_enter(self, event, name):
        self._explorer_hovered_icon = name
        event.widget.configure(background=self.palette['hover'])
        self._apply_explorer_fade()

    def _explorer_toolbar_leave(self, event, name):
        if self._explorer_hovered_icon == name:
            self._explorer_hovered_icon = None
        event.widget.configure(background=self.palette['panel'])
        self._apply_explorer_fade()

    def _build_project_options(self, body):
        options = ttk.LabelFrame(body, text='\u5de5\u7a0b\u76ee\u6807', padding=8)
        options.grid(row=1, column=0, sticky='ew', pady=(10, 0))
        options.columnconfigure(1, weight=1)
        self.project_combo = ttk.Combobox(options, textvariable=self.project_target_var, state='readonly')
        self.project_combo.grid(row=0, column=1, sticky='ew', pady=3)
        ttk.Label(options, text='\u76ee\u6807').grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.project_combo.bind('<<ComboboxSelected>>', self._select_project_target)
        summary = ttk.Label(options, textvariable=self.project_summary_var, style='Muted.TLabel')
        summary.grid(row=1, column=0, columnspan=2, sticky='ew', pady=4)
        summary.bind('<Configure>', lambda event: summary.configure(wraplength=max(80, event.width - 4)))
        ttk.Label(options, text='AXF / ELF').grid(row=2, column=0, sticky='w', padx=(0, 6))
        self.project_symbols_combo = ttk.Combobox(options, textvariable=self.project_symbols_var, state='readonly')
        self.project_symbols_combo.grid(row=2, column=1, sticky='ew', pady=3)
        self.project_symbols_combo.bind('<<ComboboxSelected>>', self._select_project_symbols)
        ttk.Label(options, text='\u70e7\u5f55\u6587\u4ef6').grid(row=3, column=0, sticky='w', padx=(0, 6))
        self.project_firmware_combo = ttk.Combobox(options, textvariable=self.project_firmware_var, state='readonly')
        self.project_firmware_combo.grid(row=3, column=1, sticky='ew', pady=3)
        self.project_firmware_combo.bind('<<ComboboxSelected>>', self._select_project_firmware)

    def _collapse_project_tree(self):
        def collapse(item):
            for child in self.project_tree.get_children(item):
                collapse(child)
            if item in self._project_paths and self._project_paths[item].is_dir():
                self.project_tree.item(item, open=False, image=self._project_folder_icons[False])
            else:
                self.project_tree.item(item, open=False)
        for item in self.project_tree.get_children(''):
            collapse(item)

    def _build_editor(self, body):
        body.rowconfigure(1, weight=1)
        body.columnconfigure(0, weight=1)
        self.editor_tabs = DocumentStack(body)
        self.editor_tabs.grid(row=1, column=0, sticky='nsew')
        self.editor_tabs.bind('<<NotebookTabChanged>>', self._editor_tab_changed)
        self.editor_empty = ttk.Frame(body)
        self.editor_empty.grid(row=1, column=0, sticky='nsew')
        empty = ttk.Frame(self.editor_empty)
        empty.place(relx=.5, rely=.46, anchor='center')
        ttk.Label(empty, text='\u9009\u62e9\u6e90\u6587\u4ef6\u5f00\u59cb\u7f16\u8f91', style='Section.TLabel',
                  font=('Microsoft YaHei UI', 17, 'bold')).pack(pady=(0, 8))
        ttk.Label(empty, text='\u4ece\u8d44\u6e90\u7ba1\u7406\u5668\u9009\u62e9\u6216\u6253\u5f00\u6e90\u6587\u4ef6',
                  style='Muted.TLabel').pack(pady=(0, 16))
        ttk.Button(empty, text='\u6253\u5f00\u6e90\u6587\u4ef6', style='Accent.TButton',
                   command=self.open_editor_file).pack()
        self.editor_status_var = tk.StringVar(value='Ln 1, Col 1')
        self.editor_find_var = tk.StringVar()
        find_row = ttk.Frame(body)
        find_row.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        find_row.columnconfigure(0, weight=1)
        self.editor_find_entry = ttk.Entry(find_row, textvariable=self.editor_find_var, width=10)
        self.editor_find_entry.grid(row=0, column=0, sticky='ew')
        self.editor_find_entry.bind('<Return>', lambda _: self.find_editor_text())
        ttk.Button(find_row, text='\u4e0b\u4e00\u4e2a', command=self.find_editor_text).grid(row=0, column=1, padx=3)
        ttk.Button(find_row, text='\u5173\u95ed', command=find_row.grid_remove).grid(row=0, column=2)
        find_row.grid_remove()
        self.bind_all('<Control-s>', self._save_active_workspace)
        self.bind_all('<Control-o>', lambda event: self.open_editor_file())
        self.bind_all('<Control-f>', self.focus_editor_find)
        self.bind_all('<F3>', lambda event: self.find_editor_text())
        self.bind_all('<Shift-F3>', lambda event: self.find_editor_text(reverse=True))
        self.bind_all('<Control-w>', self._close_active_workspace)
        self.bind_all('<Control-g>', self.go_to_editor_line)
        self.bind_all('<Control-Tab>', lambda event: self.cycle_editor_tab(1))
        self.bind_all('<Control-Shift-Tab>', lambda event: self.cycle_editor_tab(-1))

    def choose_uv4(self):
        path = filedialog.askopenfilename(parent=self, title='\u9009\u62e9 Keil UV4.exe',
                                          filetypes=[('UV4.exe', 'UV4.exe'), ('\u53ef\u6267\u884c\u6587\u4ef6', '*.exe')])
        if path:
            self.uv4_var.set(path)

    def open_editor_file(self):
        path = filedialog.askopenfilename(parent=self, title='\u6253\u5f00\u6e90\u7801\u6587\u4ef6',
                                          filetypes=EDITOR_OPEN_FILETYPES)
        if path:
            self._open_editor_path(Path(path))

    def _open_editor_path(self, path):
        path = Path(path).resolve()
        if path in self._editor_documents:
            self._check_editor_disk_changes()
            self.editor_tabs.select(self._editor_documents[path]['frame'])
            self.show_config('editor')
            return
        try:
            signature, raw = self._read_editor_disk(path)
            content, encoding, newline = self._decode_editor_source(raw)
        except (OSError, UnicodeError) as exc:
            self.status_var.set(f'\u65e0\u6cd5\u8bfb\u53d6\u6e90\u7801\uff1a{exc}')
            return
        frame = ttk.Frame(self.editor_tabs)
        frame.rowconfigure(1, weight=1)
        frame.columnconfigure(1, weight=1)
        warning = ttk.Frame(frame, padding=(5, 3))
        warning.grid(row=0, column=0, columnspan=3, sticky='ew')
        warning_label = ttk.Label(warning)
        warning_label.pack(side='left')
        ttk.Button(warning, text='查看并处理…', command=lambda: self._show_editor_disk_conflict(path)).pack(side='right')
        warning.grid_remove()
        gutter = tk.Canvas(frame, width=48, background=self.palette['panel'], highlightthickness=0)
        gutter.grid(row=1, column=0, sticky='ns')
        editor = tk.Text(frame, wrap='none', undo=True, background=self.palette['editor'],
                         foreground=self.palette['text'], insertbackground=self.palette['text'],
                         selectbackground=self.palette['selection'], font=('Consolas', self.editor_font_size), relief='flat')
        editor.grid(row=1, column=1, sticky='nsew')
        ybar = ttk.Scrollbar(frame, orient='vertical', command=editor.yview)
        ybar.grid(row=1, column=2, sticky='ns')
        xbar = ttk.Scrollbar(frame, orient='horizontal', command=editor.xview)
        xbar.grid(row=2, column=1, sticky='ew')
        editor.configure(yscrollcommand=lambda *args, p=path: self._editor_scroll(p, *args), xscrollcommand=xbar.set)
        editor.insert('1.0', content)
        editor.mark_set('insert', '1.0')
        editor.edit_reset()
        editor.edit_modified(False)
        self.editor_tabs.add(frame, text=path.name)
        self.editor_empty.grid_remove()
        self._editor_documents[path] = {'frame': frame, 'text': editor, 'gutter': gutter, 'ybar': ybar,
                                        'disk_signature': signature, 'disk_digest': sha256(raw).digest(),
                                        'disk_conflict': None, 'disk_warning': warning, 'disk_label': warning_label,
                                        'encoding': encoding, 'newline': newline, 'dirty': False,
                                        'refresh_after': None}
        editor.bind('<<Modified>>', lambda event, p=path: self._editor_modified(p))
        editor.bind('<KeyRelease>', lambda event, p=path: self._schedule_editor_refresh(p), add='+')
        editor.bind('<ButtonRelease-1>', lambda event, p=path: self._schedule_editor_refresh(p), add='+')
        editor.bind('<Configure>', lambda event, p=path: self._schedule_editor_refresh(p), add='+')
        editor.bind('<Return>', lambda event, p=path: self._editor_newline(p))
        editor.bind('<Tab>', lambda event, p=path: self._editor_indent(p))
        editor.bind('<Shift-Tab>', lambda event, p=path: self._editor_indent(p, reverse=True))
        editor.bind('<Control-MouseWheel>', lambda event, p=path: self._zoom_editor(p, event))
        editor.bind('<Control-space>', lambda event, p=path: self.show_editor_completions(p))
        gutter.bind('<Button-1>', lambda event, p=path: self._editor_gutter_click(p, event))
        self.editor_tabs.select(frame)
        self.show_config('editor')
        self._apply_editor_theme()
        self._schedule_editor_refresh(path)

    def _apply_editor_theme(self):
        colors = {'keyword': '#c586c0', 'preprocessor': '#c586c0', 'string': '#ce9178',
                  'comment': '#6a9955', 'number': '#b5cea8', 'function': '#dcdcaa',
                  'type': '#4ec9b0', 'constant': '#4fc1ff'}
        if self.theme_var.get() == '浅色':
            colors.update(keyword='#af00db', preprocessor='#af00db', string='#a31515',
                          comment='#008000', number='#098658', function='#795e26',
                          type='#267f99', constant='#0070c1')
        for document in getattr(self, '_editor_documents', {}).values():
            editor = document['text']
            editor.configure(background=self.palette['editor'], foreground=self.palette['text'],
                              insertbackground=self.palette['text'], selectbackground=self.palette['selection'])
            document['gutter'].configure(background=self.palette['editor'])
            for name, color in colors.items():
                editor.tag_configure(f'syntax_{name}', foreground=color)
            editor.tag_raise('sel')
            self._draw_editor_gutter(document)
        output = getattr(self, 'build_output', None)
        if output is not None:
            output.configure(background=self.palette['editor'], foreground=self.palette['text'],
                             insertbackground=self.palette['text'])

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
        if not document:
            return
        callback = document.get('refresh_after')
        if callback is not None:
            self.after_cancel(callback)
        document['refresh_after'] = self.after(80, lambda p=path: self._refresh_editor_view(p))

    def _refresh_editor_view(self, path):
        document = self._editor_documents.get(path)
        if not document:
            return
        document['refresh_after'] = None
        editor = document['text']
        pattern = editor_pattern_for(path)
        if pattern:
            first_line = int(editor.index('@0,0').split('.')[0])
            last_line = first_line
            line = first_line
            while True:
                info = editor.dlineinfo(f'{line}.0')
                if info is None or info[1] > editor.winfo_height():
                    break
                last_line = line
                next_index = editor.index(f'{line}.0 +1line')
                if editor.compare(next_index, '>=', 'end'):
                    break
                line += 1
            for line in range(first_line, last_line + 1):
                for tag in ('keyword', 'preprocessor', 'string', 'comment', 'number',
                            'function', 'type', 'constant'):
                    editor.tag_remove(f'syntax_{tag}', f'{line}.0', f'{line}.end')
            content = editor.get('1.0', 'end-1c')
            visible_start = len(editor.get('1.0', f'{first_line}.0'))
            visible_end = len(editor.get('1.0', f'{last_line}.end'))
            for match in pattern.finditer(content):
                if match.end() <= visible_start or match.start() >= visible_end:
                    continue
                tag = match.lastgroup
                if tag:
                    start = max(match.start(), visible_start)
                    end = min(match.end(), visible_end)
                    editor.tag_add(f'syntax_{tag}',
                                   editor.index(f'1.0 + {start} chars'),
                                   editor.index(f'1.0 + {end} chars'))
        if path == self._active_editor_path():
            line, column = map(int, editor.index('insert').split('.'))
            language = editor_language(path)
            self.editor_status_var.set(f'Ln {line}, Col {column + 1} · {language} · {document["encoding"]}')
        self._draw_editor_gutter(document)

    def _editor_tab_changed(self, event=None):
        self._close_editor_completion()
        path = self._active_editor_path()
        if path and self.active_workspace == 'editor':
            key = ('editor', str(path))
            if key not in self.open_workspaces:
                self.open_workspaces.add(key)
                self.workspace_tab_order.append(key)
            self.active_workspace_tab = key
            self._refresh_workspace_tabs()
        if path:
            self._schedule_editor_refresh(path)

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
        self.editor_default_font_size = self.editor_font_size
        self.editor_font_size_var.set(str(self.editor_default_font_size))
        for document in self._editor_documents.values():
            document['text'].configure(font=('Consolas', self.editor_font_size))
        try:
            APPEARANCE_PATH.parent.mkdir(parents=True, exist_ok=True)
            APPEARANCE_PATH.write_text(json.dumps({
                'theme': self.theme_var.get(), 'accent': self.accent_var.get(),
                'release_notes_seen': self.release_notes_seen,
                'editor_font_size': self.editor_default_font_size,
                'swd_frequency_khz': self.swd_default_frequency_khz,
            }, ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass
        return 'break'

    def focus_editor_find(self, event=None):
        if not self._editor_documents:
            return 'break'
        self.show_config('editor')
        self.editor_find_entry.master.grid()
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

    def _save_active_workspace(self, event=None):
        if self.active_workspace == 'editor':
            self.save_editor_file()
        return 'break'

    def _close_active_workspace(self, event=None):
        if self.active_workspace_tab is not None:
            self.close_workspace_tab(self.active_workspace_tab)
        return 'break'

    def _close_editor_path(self, path):
        document = self._editor_documents.get(path)
        if document is None:
            return
        key = ('editor', str(path))
        was_active = self.active_workspace_tab == key
        if self._editor_document_dirty(document):
            answer = messagebox.askyesnocancel('关闭文件', f'保存对 {path.name} 的更改？', parent=self)
            if answer is None or (answer and not self.save_editor_file(path)):
                return
        if was_active:
            self._close_editor_completion()
        callback = document.get('refresh_after')
        if callback:
            self.after_cancel(callback)
        self.open_workspaces.discard(key)
        if key in self.workspace_tab_order:
            self.workspace_tab_order.remove(key)
        self.editor_tabs.forget(document['frame'])
        del self._editor_documents[path]
        next_path = self._active_editor_path()
        if next_path is None:
            self.editor_status_var.set('Ln 1, Col 1')
            self.editor_empty.grid(row=1, column=0, sticky='nsew')
        if was_active:
            if next_path is None:
                self._activate_remaining_workspace()
                return
            self.active_workspace_tab = ('editor', str(next_path))
        self._refresh_workspace_tabs()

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
            editor.edit_modified(False)
            if not document['dirty']:
                document['dirty'] = True
                self.editor_tabs.tab(document['frame'], text=path.name + ' *')
                self._refresh_workspace_tabs()

    def _active_editor_path(self):
        selected = self.editor_tabs.select()
        return next((path for path, doc in self._editor_documents.items()
                     if str(doc['frame']) == selected), None)

    @staticmethod
    def _editor_document_dirty(document):
        return document['dirty'] or document['text'].edit_modified()

    @staticmethod
    def _editor_disk_signature(path):
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError('路径不是普通文件')
        return (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)

    def _read_editor_disk(self, path, signature=None):
        if signature is None:
            signature = self._editor_disk_signature(path)
        raw = path.read_bytes()
        if self._editor_disk_signature(path) != signature:
            raise OSError('文件正在变化，请稍后再试')
        return signature, raw

    @staticmethod
    def _decode_editor_source(raw):
        if b'\x00' in raw or any(byte < 0x20 and byte not in (0x09, 0x0a, 0x0c, 0x0d) for byte in raw):
            raise UnicodeError('文件包含二进制数据')
        encoding = 'utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'
        try:
            content = raw.decode(encoding)
        except UnicodeDecodeError:
            encoding = 'gb18030'
            content = raw.decode(encoding)
        newline = next((ending for ending in ('\r\n', '\n', '\r') if ending in content), '\n')
        # Tk 文本缓冲区只使用 LF，磁盘上的换行制式单独保存。
        return content.replace('\r\n', '\n').replace('\r', '\n'), encoding, newline

    @staticmethod
    def _encode_editor_source(document):
        content = document['text'].get('1.0', 'end-1c').replace('\r\n', '\n').replace('\r', '\n')
        return content.replace('\n', document['newline']).encode(document['encoding'])

    def _set_editor_disk_conflict(self, path, document, conflict):
        if conflict in ('missing', 'unreadable'):
            document['disk_signature'] = None
        if document['disk_conflict'] == conflict:
            return
        document['disk_conflict'] = conflict
        if conflict is None:
            document['disk_warning'].grid_remove()
        else:
            warning = EDITOR_DISK_WARNINGS[conflict]
            document['disk_label'].configure(text=warning)
            document['disk_warning'].grid()
            self.status_var.set(f'{path.name} · {warning}')
        self._refresh_workspace_tabs()

    def _reload_editor_disk(self, path, document, signature, digest, content, encoding, newline):
        editor = document['text']
        cursor = editor.index('insert')
        top = editor.index('@0,0').split('.')[0] + '.0'
        left = editor.xview()[0]
        editor.replace('1.0', 'end-1c', content)
        editor.edit_reset()
        editor.edit_modified(False)
        editor.mark_set('insert', cursor)
        editor.yview(top)
        editor.xview_moveto(left)
        document.update(encoding=encoding, newline=newline, dirty=False,
                        disk_signature=signature, disk_digest=digest)
        self._set_editor_disk_conflict(path, document, None)
        self.editor_tabs.tab(document['frame'], text=path.name)
        self._schedule_editor_refresh(path)
        self.status_var.set(f'{path.name} · 已加载磁盘版本')

    def _reconcile_editor_disk(self, path, document, signature, raw, digest):
        document['disk_signature'] = signature
        if digest == document['disk_digest']:
            self._set_editor_disk_conflict(path, document, None)
            return True
        if self._editor_document_dirty(document):
            self._set_editor_disk_conflict(path, document, 'changed')
            return False
        try:
            source = self._decode_editor_source(raw)
        except UnicodeError:
            self._set_editor_disk_conflict(path, document, 'unreadable')
            return False
        self._reload_editor_disk(path, document, signature, digest, *source)
        return True

    def _check_editor_disk_changes(self):
        for path, document in self._editor_documents.items():
            try:
                signature = self._editor_disk_signature(path)
                if document['disk_signature'] == signature and document['disk_conflict'] != 'unreadable':
                    continue
                signature, raw = self._read_editor_disk(path, signature)
            except FileNotFoundError:
                self._set_editor_disk_conflict(path, document, 'missing')
            except OSError:
                self._set_editor_disk_conflict(path, document, 'unreadable')
            else:
                self._reconcile_editor_disk(path, document, signature, raw, sha256(raw).digest())

    def _poll_editor_disk_changes(self):
        if self._closing:
            return
        try:
            self._check_editor_disk_changes()
        finally:
            self.after(EDITOR_DISK_CHECK_MS, self._poll_editor_disk_changes)

    def _show_editor_disk_conflict(self, path):
        document = self._editor_documents.get(path)
        if not document or not document['disk_conflict']:
            return
        source = None
        try:
            signature, raw = self._read_editor_disk(path)
            disk_version = (signature, sha256(raw).digest())
            if disk_version[1] == document['disk_digest']:
                self._reconcile_editor_disk(path, document, signature, raw, disk_version[1])
                return
            source = self._decode_editor_source(raw)
            warning = EDITOR_DISK_WARNINGS['changed']
        except FileNotFoundError:
            disk_version = (None, None)
            warning = EDITOR_DISK_WARNINGS['missing']
        except (OSError, UnicodeError) as exc:
            disk_version = None
            warning = f'{EDITOR_DISK_WARNINGS["unreadable"]} {exc}'

        window = tk.Toplevel(self)
        window.title(f'外部文件变更 · {path.name}')
        window.geometry('820x480')
        window.minsize(520, 300)
        window.transient(self)
        body = ttk.Frame(window, padding=12)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=warning, wraplength=480).pack(anchor='w', pady=(0, 6))
        actions = ttk.Frame(body)
        actions.pack(side='bottom', fill='x', pady=(8, 0))
        ttk.Button(actions, text='关闭', command=window.destroy).pack(side='right')

        def save_copy():
            destination = filedialog.asksaveasfilename(parent=window, title='另存当前编辑的副本',
                initialdir=path.parent, initialfile=f'{path.stem}（本地副本）{path.suffix}')
            if not destination:
                return
            try:
                data = self._encode_editor_source(document)
                with Path(destination).open('xb') as stream:
                    stream.write(data)
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('无法另存副本', f'请选择新文件名。\n{exc}', parent=window)
            else:
                self.status_var.set(f'已另存副本 · {Path(destination).name}')

        def use_disk():
            if not messagebox.askyesno('加载磁盘版本', '放弃此标签中的当前内容并加载磁盘版本？', parent=window):
                return
            try:
                current, raw = self._read_editor_disk(path)
                latest_version = (current, sha256(raw).digest())
            except OSError:
                latest_version = None
            if latest_version != disk_version:
                messagebox.showwarning('磁盘版本已变化', '请关闭比较窗口并重新比较。', parent=window)
                return
            self._reload_editor_disk(path, document, *disk_version, *source)
            window.destroy()

        def save_local():
            prompt = ('用当前标签中的内容重新创建原文件？' if disk_version[0] is None else
                      '用当前标签中的内容覆盖刚才比较的磁盘版本？')
            if messagebox.askyesno('保存当前版本', prompt, parent=window):
                if self.save_editor_file(path, _expected_disk=disk_version):
                    window.destroy()
                else:
                    messagebox.showwarning('未保存', self.status_var.get(), parent=window)

        ttk.Button(actions, text='另存副本…', command=save_copy).pack(side='left', padx=(0, 4))
        if disk_version is not None:
            action = '重新创建文件…' if disk_version[0] is None else '使用当前编辑覆盖…'
            ttk.Button(actions, text=action, command=save_local).pack(side='left', padx=(0, 4))
        if source is not None:
            ttk.Button(actions, text='加载磁盘版本…', command=use_disk).pack(side='left', padx=(0, 4))
            local = document['text'].get('1.0', 'end-1c')
            disk_text, disk_encoding, disk_newline = source
            endings = {'\n': 'LF', '\r\n': 'CRLF', '\r': 'CR'}
            ttk.Label(body, text=f'磁盘版本 {disk_encoding} · {endings[disk_newline]}    '
                                 f'当前编辑 {document["encoding"]} · {endings[document["newline"]]}').pack(anchor='w')
            preview = ttk.Frame(body)
            preview.pack(fill='both', expand=True, pady=(4, 0))
            diff = tk.Text(preview, width=1, height=1, wrap='none', font=('Consolas', self.editor_font_size),
                           background=self.palette['editor'], foreground=self.palette['text'])
            scroll = ttk.Scrollbar(preview, orient='vertical', command=diff.yview)
            horizontal = ttk.Scrollbar(preview, orient='horizontal', command=diff.xview)
            diff.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
            preview.rowconfigure(0, weight=1)
            preview.columnconfigure(0, weight=1)
            diff.grid(row=0, column=0, sticky='nsew')
            scroll.grid(row=0, column=1, sticky='ns')
            horizontal.grid(row=1, column=0, sticky='ew')
            light = self.theme_var.get() == '浅色'
            diff.tag_configure('add', foreground='#16803c' if light else '#89d197')
            diff.tag_configure('remove', foreground='#b42323' if light else '#f48771')
            if len(disk_text) + len(local) > 500_000 or disk_text.count('\n') + local.count('\n') > 4000:
                diff.insert('end', '文件较大，未生成差异预览。可另存副本后用外部编辑器比较。')
            else:
                lines = difflib.unified_diff(disk_text.splitlines(keepends=True), local.splitlines(keepends=True),
                                             fromfile='磁盘版本', tofile='当前编辑')
                for line in lines:
                    tag = 'add' if line.startswith('+') else 'remove' if line.startswith('-') else ''
                    diff.insert('end', line if line.endswith('\n') else line + '\n', tag)
                if diff.index('end-1c') == '1.0':
                    diff.insert('end', '正文相同，差异可能来自文件编码或换行格式。')
                elif disk_text.endswith('\n') != local.endswith('\n'):
                    diff.insert('end', '\n磁盘版本与当前编辑的末尾换行状态不同。')
            diff.configure(state='disabled')
        window.bind('<Escape>', lambda _: window.destroy())
        window.wait_visibility()
        window.grab_set()

    def save_editor_file(self, path=None, *, _expected_disk=None):
        path = Path(path).resolve() if path else self._active_editor_path()
        document = self._editor_documents.get(path)
        if not document:
            return False
        editor = document['text']
        try:
            signature, raw = self._read_editor_disk(path)
            digest = sha256(raw).digest()
            disk_version = (signature, digest)
        except FileNotFoundError:
            disk_version = (None, None)
            self._set_editor_disk_conflict(path, document, 'missing')
        except OSError as exc:
            self._set_editor_disk_conflict(path, document, 'unreadable')
            self.status_var.set(f'{path.name} · 无法核对磁盘版本 · {exc}')
            return False

        if _expected_disk is not None and disk_version != _expected_disk:
            self._check_editor_disk_changes()
            self.status_var.set(f'{path.name} · 磁盘版本再次变化，请重新比较')
            return False
        if _expected_disk is None:
            if disk_version == (None, None):
                self.status_var.set(f'{path.name} · 磁盘文件已不存在，请先处理冲突')
                return False
            if not self._reconcile_editor_disk(path, document, signature, raw, digest):
                self.status_var.set(f'{path.name} · 保存已暂停，请先处理外部变更')
                return False
            if not self._editor_document_dirty(document):
                return True

        try:
            data = self._encode_editor_source(document)
            if disk_version == (None, None):
                with path.open('xb') as stream:
                    stream.write(data)
            elif self._editor_disk_signature(path) == disk_version[0]:
                path.write_bytes(data)
            else:
                self._check_editor_disk_changes()
                self.status_var.set(f'{path.name} · 保存前磁盘版本发生变化，请重新处理')
                return False
        except (OSError, UnicodeError) as exc:
            self.status_var.set(f'\u4fdd\u5b58\u5931\u8d25\uff1a{exc}')
            return False
        editor.edit_modified(False)
        document.update(dirty=False, disk_signature=None, disk_digest=sha256(data).digest())
        self._set_editor_disk_conflict(path, document, None)
        self.editor_tabs.tab(document['frame'], text=path.name)
        self._refresh_workspace_tabs()
        return True

    def save_all_editor_files(self):
        return all(not self._editor_document_dirty(doc) or self.save_editor_file(path)
                   for path, doc in list(self._editor_documents.items()))

    def build_mdk5(self):
        target = self._project_target()
        build_system = getattr(target, 'build_system', 'keil') if target else 'keil'
        if self._build_running:
            self.status_var.set('\u6b63\u5728\u7f16\u8bd1')
            return
        if self.right_mode.get() != 'compile':
            self._set_right_panel('compile')
        if not self.right_sidebar_visible:
            self.toggle_right_sidebar()

        def blocked(reason):
            self.status_var.set(reason)
            self._set_build_output('未启动编译\n\n' + reason)

        if self.sampling or self.flashing or self.replay_reader:
            blocked('请先停止采样、退出回放并等待烧录完成')
            return
        if not target or not target.source or build_system not in ('keil', 'cmake'):
            blocked('请先打开工程并选择有效的编译目标')
            return
        if not target.source.is_file():
            blocked(f'找不到构建配置文件：{target.source}')
            return
        project_root = (self.project_root or target.source.parent).resolve()
        configure = None
        if build_system == 'cmake':
            build_directory = getattr(target, 'build_directory', None)
            cmake = find_cmake(build_directory)
            if not cmake:
                blocked('未找到 CMake。请配置 CMake、Ninja 和 GCC 的 PATH，或先在 STM32CubeIDE 配置工程。')
                return
            build_preset = getattr(target, 'build_preset', '')
            if not build_preset:
                blocked('所选 CMake 目标没有可用的构建 preset')
                return
            command = cmake_build_command(cmake, build_preset)
            if build_directory is not None and not (build_directory / 'CMakeCache.txt').is_file():
                configure = cmake_configure_command(cmake, target.configure_preset)
            working_directory = project_root
            tool_label = f'CMake ({build_preset})'
        else:
            if target.source.suffix.lower() not in ('.uvprojx', '.uvproj'):
                blocked('Keil 目标缺少有效的 .uvprojx 工程文件')
                return
            uv4_text = self.uv4_var.get().strip().strip('"')
            uv4 = Path(uv4_text).expanduser().resolve() if uv4_text else None
            if not uv4 or not uv4.is_file():
                blocked('找不到 UV4.exe，请指定 Keil MDK5 安装中的 UV4.exe')
                return
            project_file = target.source.resolve()
            build_log = project_root / '.chipview-build.log'
            command = build_command(uv4, project_file, target.build_target, build_log)
            working_directory = project_file.parent
            tool_label = 'MDK5'
        if not self.save_all_editor_files():
            self._set_build_output('未启动编译，源码尚未保存。\n\n' + self.status_var.get())
            return
        self._build_running = True
        commands = [configure, command] if configure else [command]
        header = f'编译：{target.name}\n' + '\n'.join(map(subprocess.list2cmdline, commands))
        self._set_build_output(header)
        self.status_var.set(f'\u6b63\u5728\u7f16\u8bd1 {target.name}')
        def run_build():
            artifacts = None
            log = []
            try:
                if build_system == 'cmake':
                    for step in commands:
                        exit_code, output = run_cmake_build(step, working_directory)
                        if output:
                            log.append(output)
                        if exit_code:
                            break
                    if exit_code == 0 and build_directory is not None:
                        artifacts = cmake_artifacts(build_directory, target.build_target)
                else:
                    exit_code, output = run_mdk_build(command, working_directory, build_log)
                    log.append(output)
            except Exception as exc:
                logging.exception('无法运行 %s 构建：%s', tool_label, target.source)
                exit_code = -1
                log.append(f'无法运行 {tool_label}：{exc}')
            self.events.put(('project_build_done', (exit_code, '\n\n'.join(log), target, header, build_system, artifacts)))
        threading.Thread(target=run_build, daemon=True).start()

    def _set_build_output(self, text):
        self.build_output.configure(state='normal')
        self.build_output.delete('1.0', 'end')
        self.build_output.insert('1.0', text)
        self.build_output.see('end')
        self.build_output.configure(state='disabled')

    def open_project(self):
        if self.sampling or self.flashing:
            self.status_var.set('请先停止采样或等待烧录完成再切换工程')
            return
        folder = filedialog.askdirectory(parent=self, title='打开工程目录')
        if folder:
            self._open_project_path(folder)

    def refresh_project(self):
        if self.project_root is not None:
            self._open_project_path(self.project_root, self.project_combo.current())

    def _open_project_path(self, folder, target_index=0):
        if self.sampling or self.flashing:
            self.status_var.set('请先停止采样或等待烧录完成再切换工程')
            return
        root = Path(folder).resolve()
        if not root.is_dir():
            self.status_var.set('请选择有效工程目录')
            return
        self._project_scan_id += 1
        scan_id = self._project_scan_id
        self._project_loading = True
        self.project_summary_var.set('正在识别工程配置与编译产物…')
        self.show_config('explorer')
        def discover():
            try:
                self.events.put(('project_scan', (scan_id, root, scan_project(root), '', target_index)))
            except Exception as exc:
                self.events.put(('project_scan', (scan_id, root, [], str(exc), target_index)))
        threading.Thread(target=discover, daemon=True).start()

    def _apply_project(self, root, targets, index=0, sync_worker=True, loaded_symbols=None):
        self.project_root = Path(root)
        self.project_targets = targets
        self.project_path_var.set(str(root))
        target_names = [item.name for item in targets]
        self.project_combo['values'] = target_names
        self.compile_target_combo.configure(values=target_names, state='readonly' if targets else 'disabled')
        self.explorer_root_var.set(self.project_root.name)
        self._project_root_expanded = True
        self.tree_frame.grid()
        self.project_root_toggle_button.configure(state='normal')
        self._update_project_root_chevron()
        self.project_tree.delete(*self.project_tree.get_children())
        self._project_paths.clear()
        self._project_paths[''] = self.project_root
        self._populate_project_folder('')
        self.project_combo.current(index)
        self._select_project_target(sync_worker=sync_worker, loaded_symbols=loaded_symbols)

    def _populate_project_folder(self, item):
        folder = self._project_paths[item]
        for child in self.project_tree.get_children(item):
            self._project_paths.pop(child, None)
            self.project_tree.delete(child)
        try:
            paths = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as exc:
            self.status_var.set(str(exc))
            return
        for path in paths:
            if path.name in ('.git', '__pycache__') or path.is_symlink() or not path.resolve().is_relative_to(self.project_root):
                continue
            if path.is_dir():
                icon = self._project_folder_icons[False]
            else:
                extension = path.suffix.lower()
                icon = self._project_file_icons.get(extension)
                if icon is None:
                    icon = self._project_file_icons[extension] = make_tree_file_icon(self, extension)
            node = self.project_tree.insert(item, 'end', text=path.name, image=icon)
            self._project_paths[node] = path
            if path.is_dir():
                self.project_tree.insert(node, 'end', text='...')

    def _project_tree_click(self, event):
        item = self.project_tree.identify_row(event.y)
        path = self._project_paths.get(item)
        if path is None or not path.is_dir():
            return
        opened = bool(int(self.project_tree.item(item, 'open') or 0))
        self.project_tree.selection_set(item)
        self.project_tree.focus(item)
        self.project_tree.item(item, open=not opened,
                               image=self._project_folder_icons[not opened])
        if not opened:
            children = self.project_tree.get_children(item)
            if len(children) == 1 and children[0] not in self._project_paths:
                self._populate_project_folder(item)
        return 'break'

    def _expand_project_folder(self, event=None):
        item = self.project_tree.focus()
        path = self._project_paths.get(item)
        if path is not None and path.is_dir():
            self.project_tree.item(item, image=self._project_folder_icons[True])
            children = self.project_tree.get_children(item)
            if len(children) == 1 and children[0] not in self._project_paths:
                self._populate_project_folder(item)

    def _collapse_project_folder_event(self, event=None):
        item = self.project_tree.focus()
        path = self._project_paths.get(item)
        if path is not None and path.is_dir():
            self.project_tree.item(item, image=self._project_folder_icons[False])

    def _project_target(self):
        index = self.project_combo.current()
        return self.project_targets[index] if 0 <= index < len(self.project_targets) else None

    def _select_project_target(self, event=None, sync_worker=True, loaded_symbols=None):
        if self.replay_reader:
            self._restore_project_target_selection()
            self.status_var.set('请先退出回放再切换工程')
            return
        if self.sampling or self.flashing:
            self._restore_project_target_selection()
            self.status_var.set('请先停止采样或等待烧录完成再切换工程目标')
            return
        target = self._project_target()
        if target is None:
            return
        self._active_project_target_index = self.project_combo.current()
        self._sync_build_tool_ui(target)
        if sync_worker and self.connected and target.target != self.connected_target:
            self.worker.submit('disconnect')
            self.connected = False
            self.connected_target = ''
            self.connection_var.set('未连接')
            self.connection_dot.configure(style='Muted.TLabel')
        self.target_var.set(target.target)
        self.pack_var.set(find_pack(target.target) if target.target else '')
        self.project_summary_var.set(f'芯片：{target.device or "未识别，请在连接设置中选择"}\n目标：{target.target or "待选择"}')
        self._set_project_artifact_choices(target)
        # 工程切换时清理旧符号和观测缓存，地址以当前产物为准。
        self.symbols = None
        self._clear_watch()
        self.symbol_tree.delete(*self.symbol_tree.get_children())
        self.nodes.clear()
        self.elf_var.set('')
        self.firmware_var.set('')
        self.wave.clear()
        self.samples.clear()
        self.last_values.clear()
        self.stats.clear()
        self.origin = None
        self.symbols_match = None
        if sync_worker:
            self.worker.submit('set_project', self.project_root, self.project_targets, self.project_combo.current())
            self.worker.submit('set_symbols', None)
            self.worker.submit('set_watch', [])
        path = self._project_symbol_paths.get(self.project_symbols_var.get())
        if loaded_symbols is not None:
            self._apply_symbol_table(loaded_symbols, sync_worker=sync_worker)
            symbols_ok = True
        else:
            symbols_ok = self._load_symbols_path(path, sync_worker=sync_worker) if path else False
        self._select_project_firmware()
        missing = []
        if not target.symbols or not symbols_ok:
            missing.append('AXF/ELF未生成或缺少调试信息')
        if not target.firmware:
            missing.append('烧录文件未生成')
        self.status_var.set(f'已打开工程 {target.name}' + (' · ' + '，'.join(missing) if missing else ' · 已选用芯片、符号和烧录文件'))

    def _restore_project_target_selection(self):
        if 0 <= self._active_project_target_index < len(self.project_targets):
            self.project_combo.current(self._active_project_target_index)

    def _set_project_artifact_choices(self, target, preserve_selection=False):
        def update(paths, combo, variable):
            choices = {str(p.relative_to(self.project_root)) if p.is_relative_to(self.project_root) else str(p): p
                       for p in paths}
            previous = variable.get() if preserve_selection else ''
            combo['values'] = list(choices)
            variable.set(previous if previous in choices else next(iter(choices), ''))
            return choices

        self._project_symbol_paths = update(target.symbols, self.project_symbols_combo, self.project_symbols_var)
        self._project_firmware_paths = update(target.firmware, self.project_firmware_combo, self.project_firmware_var)

    def _sync_build_tool_ui(self, target=None):
        target = target or self._project_target()
        if getattr(target, 'build_system', 'keil') == 'cmake':
            self.build_tool_label.configure(text='CMake / GCC')
            self.choose_build_tool_button.configure(state='disabled')
            self.uv4_entry.grid_remove()
            self.cmake_preset_var.set(getattr(target, 'build_preset', '') or '未配置')
            self.cmake_entry.grid(row=2, column=0, sticky='ew', pady=(0, 8))
        else:
            self.build_tool_label.configure(text='UV4.exe')
            self.choose_build_tool_button.configure(state='normal')
            self.cmake_entry.grid_remove()
            self.uv4_entry.grid(row=2, column=0, sticky='ew', pady=(0, 8))

    def _select_project_symbols(self, event=None):
        path = getattr(self, '_project_symbol_paths', {}).get(self.project_symbols_var.get())
        if path is not None and not self.sampling and not self.flashing:
            ok = self._load_symbols_path(path)
            if not ok:
                self.project_summary_var.set(self.project_summary_var.get().split('\n符号加载失败')[0] + '\n符号加载失败：' + self.status_var.get())
            return ok
        return False

    def _select_project_firmware(self, event=None):
        path = getattr(self, '_project_firmware_paths', {}).get(self.project_firmware_var.get())
        if path is not None and not self.flashing:
            self.firmware_var.set(str(path))

    def _open_project_file(self, event=None):
        items = self.project_tree.selection()
        path = self._project_paths.get(items[0]) if items else None
        if path is None or path.is_dir():
            return
        if self.sampling or self.flashing:
            self.status_var.set('请先停止采样或等待烧录完成再选择文件')
            return
        if path.suffix.lower() in ('.elf', '.axf'):
            self._load_symbols_path(path)
        elif path.suffix.lower() in ('.hex', '.bin'):
            self.firmware_var.set(str(path))
            self.status_var.set(f'已选烧录文件：{path.name}')
        elif is_editor_source_path(path):
            self._open_editor_path(path)
        else:
            self.status_var.set(str(path))

    def _new_wave_toolbar(self, parent, expanded=False):
        from advanced_plot import AXIS_MODES
        from workbench import SPECTRUM_SIZES

        bar = ttk.Frame(parent, height=32)
        groups = []

        def group():
            frame = ttk.Frame(bar)
            groups.append(frame)
            return frame

        def button(frame, text, command, **options):
            control = ttk.Button(frame, text=text, command=command, style='Wave.TButton', **options)
            control.pack(side='left', padx=(0, 2))
            return control

        def combo(frame, variable, values, width, readonly=True):
            control = ttk.Combobox(frame, textvariable=variable, values=values, width=width,
                                   state='readonly' if readonly else 'normal', style='Wave.TCombobox')
            control.pack(side='left', padx=(0, 4))
            control.bind('<<ComboboxSelected>>', lambda _: self.draw_wave())
            control.bind('<Return>', lambda _: self.draw_wave())
            return control

        domain = group()
        bar.domain_buttons = {name: button(domain, name, lambda value=name: self.set_wave_domain(value))
                              for name in ('时域', '频域')}
        self._bind_sidebar_tooltip(bar.domain_buttons['频域'], '显示当前时间窗内的一路 FFT 频谱')
        if expanded:
            sampling = group()
            ttk.Label(sampling, text='采样 Hz', style='Muted.TLabel').pack(side='left', padx=(0, 4))
            combo(sampling, self.hz_var, ('10', '50', '100', '200', '500', '1000', '2000'), 5, False)
            button(sampling, '开始', self.start_samples)
            button(sampling, '停止', lambda: self.worker.submit('stop_sampling'))
            button(sampling, '导出 CSV', self.export_csv)

        navigation = group()
        ttk.Label(navigation, text='时间窗', style='Muted.TLabel').pack(side='left', padx=(0, 5))
        time_combo = combo(navigation, self.seconds_var, ('0.2', '0.5', '1', '2', '5', '10', '30', '60'), 6, False)
        self._bind_sidebar_tooltip(time_combo, '时间窗长度，可输入 0.2 至 600 秒')
        ttk.Label(navigation, text='s', style='Muted.TLabel').pack(side='left', padx=(0, 6))
        bar.follow_button = button(navigation, '', self.toggle_plot_follow, textvariable=self.plot_follow_var, width=9)
        self._bind_sidebar_tooltip(bar.follow_button, '暂停或恢复图表滚屏，采样和记录保持原状态')
        fit = button(navigation, '全历史', self.fit_plot_history)
        self._bind_sidebar_tooltip(fit, '显示缓存中的历史数据，最长 600 秒')

        scale = group()
        combo(scale, self.plot_mode, ('平移', '框选', '游标A', '游标B'), 6)
        combo(scale, self.axis_mode, AXIS_MODES, 9)
        auto = button(scale, '自适应 Y', self.autoscale_plot)
        self._bind_sidebar_tooltip(auto, '恢复纵轴自动量程，保留当前时间窗')

        frequency = group()
        ttk.Label(frequency, text='通道', style='Muted.TLabel').pack(side='left', padx=(0, 4))
        bar.spectrum_channels = combo(frequency, self.spectrum_channel_var, (), 15)
        ttk.Label(frequency, text='FFT 点数', style='Muted.TLabel').pack(side='left', padx=(4, 4))
        combo(frequency, self.spectrum_size_var, SPECTRUM_SIZES, 7)

        actions = group()
        if expanded:
            button(actions, '全屏 F11', self.toggle_wave_fullscreen)
            button(actions, '返回主界面', self.close_wave_window)
        else:
            button(actions, '分析 / 记录', self.show_analysis)
            button(actions, '放大波形 ↗', self.open_wave_window)

        def reflow(event=None):
            width = event.width if event else bar.winfo_width()
            selected = self.wave_domain_var.get()
            inactive = scale if selected == '频域' else frequency
            inactive.place_forget()
            visible = [frame for frame in groups if frame is not inactive]
            line_height = max(frame.winfo_reqheight() for frame in visible) + 4
            x, y = 0, 0
            for frame in visible:
                size = frame.winfo_reqwidth()
                if x and x + size > width:
                    x, y = 0, y + line_height
                frame.place(x=x, y=y, height=line_height)
                x += size + 10
            if int(bar.cget('height')) != y + line_height:
                bar.configure(height=y + line_height)

        bar.bind('<Configure>', reflow)
        bar.reflow = reflow
        return bar

    def _new_wave_canvas(self, parent):
        canvas = tk.Canvas(parent, background=self.palette['panel'], highlightthickness=0, height=240)
        import advanced_plot, frequency_plot

        def time_only(action):
            return lambda event: action(event) if self.wave_domain_var.get() == '时域' else 'break'

        canvas.bind('<MouseWheel>', time_only(self._zoom_wave))
        canvas.bind('<ButtonPress-1>', time_only(lambda event: advanced_plot.press(self, event)))
        canvas.bind('<B1-Motion>', time_only(lambda event: advanced_plot.motion(self, event)))
        canvas.bind('<ButtonRelease-1>', time_only(lambda event: advanced_plot.release(self, event)))
        canvas.bind('<Motion>', lambda event: (frequency_plot.hover if self.wave_domain_var.get() == '频域'
                                               else advanced_plot.hover)(self, event))
        canvas.bind('<Leave>', lambda event: (frequency_plot.leave if self.wave_domain_var.get() == '频域'
                                              else advanced_plot.leave)(self, event))
        canvas.bind('<Double-3>', time_only(lambda _: self.live_plot()))
        canvas.bind('<Map>', lambda event: self._draw_wave(event.widget))
        return canvas

    def _wave_seconds(self):
        try:
            seconds = float(self.seconds_var.get())
            return max(0.2, min(seconds, 600)) if math.isfinite(seconds) else 10
        except ValueError:
            return 10

    def _zoom_wave(self, event):
        from advanced_plot import zoom
        return zoom(self, event)

    def open_wave_window(self):
        if self.wave_window is not None:
            self.wave_window.deiconify()
            self.wave_window.lift()
            return
        window = self.wave_window = tk.Toplevel(self)
        window.configure(background=self.palette['background'])
        window.title('ChipView · 波形')
        window.geometry('1200x760')
        window.minsize(1050, 450)
        if hasattr(self, '_icon'):
            window.iconphoto(False, self._icon)
        if sys.platform == 'win32' and (APP_DIR / 'assets/chipview.ico').exists():
            window.iconbitmap(str(APP_DIR / 'assets/chipview.ico'))
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)
        self.expanded_wave_toolbar = self._new_wave_toolbar(window, expanded=True)
        self.expanded_wave_toolbar.grid(row=0, column=0, sticky='ew', padx=10, pady=(8, 5))
        self.wave_canvas = self._new_wave_canvas(window)
        self.wave_canvas.grid(row=1, column=0, sticky='nsew', padx=10)
        footer = ttk.Frame(window, padding=10)
        footer.grid(row=2, column=0, sticky='ew')
        ttk.Label(footer, textvariable=self.rate_var).pack(side='left')
        self.expanded_measure_label = ttk.Label(footer, textvariable=self.plot_measure_var, wraplength=700)
        self.expanded_measure_label.pack(side='right')
        window.protocol('WM_DELETE_WINDOW', self.close_wave_window)
        window.bind('<F11>', self.toggle_wave_fullscreen)
        window.bind('<Escape>', lambda _: window.attributes('-fullscreen', False))
        window.state('zoomed')
        self._queue_taskbar_icon(window)
        self.draw_wave()

    def toggle_wave_fullscreen(self, event=None):
        if self.wave_window is not None:
            self.wave_window.attributes('-fullscreen', not self.wave_window.attributes('-fullscreen'))
        return 'break'

    def close_wave_window(self):
        if self.wave_window is not None:
            for name in ('_plot_drag', '_timeline_drag'):
                drag = getattr(self, name, None)
                if drag and drag[0] is self.wave_canvas:
                    setattr(self, name, None)
            self.wave_window.destroy()
            self.wave_window = None
            self.wave_canvas = None
            self.expanded_wave_toolbar = None
            self.expanded_measure_label = None
            self.draw_wave()

    def refresh_probes(self):
        def discover():
            try:
                self.events.put(('probes', list_probes()))
            except Exception as exc:
                self.events.put(('error', str(exc)))
        threading.Thread(target=discover, daemon=True).start()

    def toggle_quick_connection(self):
        if getattr(self, '_quick_disconnect_pending', False):
            return
        if self.connected:
            self.disconnect_probe()
        else:
            self.connect_probe(quick=True)

    def _set_quick_connection_state(self, state):
        colors = {'connected': '#2dbb73', 'pending': self.palette['accent'], 'disconnected': self.palette['muted']}
        color = colors.get(state, self.palette['muted'])
        appearance = (state, color)
        if getattr(self, '_quick_connection_appearance', None) == appearance:
            return
        self._quick_connection_icon = make_icon(self, 'connection', color, 18)
        self.quick_connect_button.configure(image=self._quick_connection_icon)
        self._quick_connection_appearance = appearance

    def choose_pack(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[('CMSIS设备包', '*.pack')])
        if path:
            self.pack_var.set(path)

    def _target_changed(self, event=None):
        target = self.target_var.get().strip().lower()
        default_paths = {find_pack(name) for name in COMMON_TARGETS}
        if not self.pack_var.get().strip() or self.pack_var.get() in default_paths:
            self.pack_var.set(find_pack(target))

    def _choose_dir(self, variable):
        path = filedialog.askdirectory(parent=self)
        if path:
            variable.set(path)

    def connect_probe(self, quick=False):
        if self.flashing or self._probe_connect_pending:
            return
        try:
            self._target_changed()
            probes = getattr(self, 'probes', {})
            selected = self.probe_var.get()
            if not probes or selected not in probes:
                if quick:
                    if self._quick_connect_after_probe_refresh:
                        return
                    self._quick_connect_after_probe_refresh = True
                    self.status_var.set('正在搜索 ST-Link / CMSIS-DAP 探针…')
                    self.refresh_probes()
                else:
                    self.status_var.set('尚未发现探针，请检查 ST-Link / CMSIS-DAP 连接后刷新')
                return
            uid = probes[selected]
            frequency = int(self.clock_var.get()) * 1000
            if not 10000 <= frequency <= 20000000:
                raise ValueError('SWD频率范围为10～20000kHz')
            self.worker.submit('request_connect', uid, self.target_var.get().strip(), frequency, self.pack_var.get().strip())
            self._probe_connect_pending = True
            self._set_quick_connection_state('pending')
            self.connection_var.set('正在连接…')
            self.status_var.set('正在连接探针（保持CPU当前运行状态）')
        except Exception as exc:
            self.status_var.set(str(exc))

    def disconnect_probe(self):
        if not self.flashing and not self._probe_connect_pending and not self._quick_disconnect_pending:
            self._quick_disconnect_pending = True
            self._set_quick_connection_state('pending')
            self.worker.submit('disconnect')

    def load_symbols(self):
        if self.sampling or self.flashing:
            self.status_var.set('请先停止采样')
            return
        path = filedialog.askopenfilename(parent=self,
                                          filetypes=[('ARM符号文件', '*.axf *.elf')])
        if path:
            self._load_symbols_path(path)

    def _load_symbols_path(self, path, sync_worker=True):
        if self.replay_reader:
            self.status_var.set('请先退出回放再加载符号')
            return False
        try:
            table = SymbolTable(path)
            self._apply_symbol_table(table, sync_worker=sync_worker)
            self.status_var.set(f'已加载{len(table.variables)}个变量；AXF/ELF须与芯片当前固件一致')
            return True
        except Exception as exc:
            self.status_var.set(str(exc))
            return False

    def _apply_symbol_table(self, table, sync_worker=True):
        self._clear_watch()
        self.last_values.clear()
        self.wave.clear()
        self.samples.clear()
        self.stats.clear()
        self.origin = None
        if sync_worker:
            self.worker.submit('set_watch', [])
            self.worker.submit('set_symbols', table)
        self.symbols_match = None
        self.symbols = table
        self.elf_var.set(table.path if table is not None else '')
        self.filter_symbols()

    def check_symbols(self):
        if self.flashing or self._probe_connect_pending:
            return
        if not self.connected:
            self.status_var.set('请先连接探针')
        elif self.symbols is None:
            self.status_var.set('请先加载与芯片固件对应的 AXF 或 ELF')
        else:
            self.worker.submit('stop_sampling')
            self.status_var.set(f'正在只读核对 {Path(self.symbols.path).name} 与芯片 Flash')
            self.worker.submit('check_symbols', self.symbols.path, True)

    def filter_symbols(self):
        self.symbol_tree.delete(*self.symbol_tree.get_children())
        self.nodes.clear()
        if self.symbols is None:
            return
        for name, variable in filter_variables(self.symbols.variables, self.filter_var.get()):
            self._insert_node('', name, variable)

    def _insert_node(self, parent, label, node):
        item = self.symbol_tree.insert(parent, 'end', text=label,
                                       values=(f'0x{node.address:08X}', f'{node.type.name} ({node.type.size}B)'))
        self.nodes[item] = node
        if node.type.kind in ('struct', 'union', 'array'):
            self.symbol_tree.insert(item, 'end', text='…')

    def _expand_symbol(self, _event=None):
        item = self.symbol_tree.focus()
        if self.symbols is None or item not in self.nodes:
            return
        children = self.symbol_tree.get_children(item)
        if len(children) != 1 or children[0] in self.nodes:
            return
        self.symbol_tree.delete(children[0])
        for node in self.symbols.children(self.nodes[item]):
            self._insert_node(item, node.expression.removeprefix(self.nodes[item].expression).lstrip('.'), node)

    def _add_watch(self, nodes, sync_worker=True):
        if self.replay_reader:
            self.status_var.set('回放使用会话内的变量，请先退出回放再添加观测')
            return
        if self.sampling or self.flashing:
            self.status_var.set('请先停止采样再调整观测项')
            return
        known = {node.expression for node in self.watch}
        for root in nodes:
            leaves = [root] if root.scalar else self.symbols.scalar_leaves(root, limit=MAX_WATCH + 1)
            for node in leaves:
                if node.expression in known:
                    continue
                if len(self.watch) >= MAX_WATCH:
                    self.status_var.set(f'最多观测{MAX_WATCH}个标量，实际采样速度随观测数量变化')
                    break
                self.watch.append(node)
                known.add(node.expression)
            if (any(self._watch_contains(root.expression, name) for name in known)
                    and not any(self._watch_contains(item.expression, root.expression) for item in self.watch_roots)):
                self.watch_roots = [item for item in self.watch_roots
                                    if not self._watch_contains(root.expression, item.expression)]
                self.watch_roots.append(root)
        self._rebuild_watch_tree()
        if sync_worker and not self.replay_reader:
            self.worker.submit('set_watch', list(self.watch))

    @staticmethod
    def _watch_contains(parent, expression):
        return expression == parent or expression.startswith(parent + '.') or expression.startswith(parent + '[')

    def _clear_watch(self):
        self.watch = []
        self.watch_roots = []
        self.watch_nodes.clear()
        self.wave_colors.clear()
        self.plot_hidden.clear()
        self.axis_ranges.clear()
        self.plot_end = None
        self.plot_cursors.clear()
        self.plot_measure_var.set('拖动平移 · 滚轮缩放 · 点击通道切换显示')
        self._spectrum_epoch += 1
        self.watch_tree.delete(*self.watch_tree.get_children())

    def _rebuild_watch_tree(self):
        opened = {name for name in self.watch_nodes if self.watch_tree.item(name, 'open')}
        selected = self.watch_tree.selection()
        self.watch_tree.delete(*self.watch_tree.get_children())
        self.watch_nodes.clear()
        allowed = {node.expression for node in self.watch}
        def insert(node, parent=''):
            if not any(self._watch_contains(node.expression, name) for name in allowed):
                return
            name = node.expression
            label = name.removeprefix(parent).lstrip('.') if parent else name
            self.watch_tree.insert(parent, 'end', iid=name, text=label,
                                   values=(f'0x{node.address:08X}', node.type.name, '—' if node.scalar else ''),
                                   open=name in opened)
            self.watch_nodes[name] = node
            if not node.scalar:
                if node.type.kind == 'array':
                    indices = sorted({int(expression[len(name) + 1:].split(']', 1)[0])
                                      for expression in allowed if expression.startswith(name + '[')})
                    children = [self.symbols.resolve(f'{name}[{index}]') for index in indices]
                else:
                    children = self.symbols.children(node)
                for child in children:
                    insert(child, name)
        for root in self.watch_roots:
            insert(root)
        self.watch_tree.selection_set([name for name in selected if name in self.watch_nodes])
        self._style_watch_rows()
        self._refresh_values()

    def _style_watch_rows(self):
        selected = set(self.watch_tree.selection())
        self.watch_tree.tag_configure('watch_selected', background=self.palette['selection'], foreground=self.palette['text'])
        for name in self.watch_nodes:
            color = self.wave_colors.get(name)
            if color:
                tag = 'wave_' + color[1:]
                self.watch_tree.tag_configure(tag, background=color, foreground='#102030')
                self.watch_tree.item(name, tags=(tag,))
            else:
                self.watch_tree.item(name, tags=('watch_selected',) if name in selected else ())

    def _selected_watch_leaves(self):
        selected = self.watch_tree.selection()
        return [node for node in self.watch if any(self._watch_contains(item, node.expression) for item in selected)]

    def _set_wave_visible(self, visible, nodes=None):
        for node in self._selected_watch_leaves() if nodes is None else nodes:
            name = node.expression
            if not visible:
                self.wave_colors.pop(name, None)
                self.plot_hidden.discard(name)
                self.axis_ranges.pop(name, None)
            elif name not in self.wave_colors:
                colors = COLORS + ['#%02x%02x%02x' % tuple(round(c * 255) for c in colorsys.hsv_to_rgb(i * .61803398875 % 1, .52, .96))
                                   for i in range(MAX_WATCH)]
                self.wave_colors[name] = next(color for color in colors if color not in self.wave_colors.values())
        self._style_watch_rows()
        self.draw_wave()

    def _toggle_wave(self, event):
        item = self.watch_tree.identify_row(event.y)
        if item in self.watch_nodes and self.watch_tree.identify_column(event.x) == '#3':
            self.watch_tree.selection_set(item)
            self.watch_tree.focus(item)
            node = self.watch_nodes[item]
            if node.scalar:
                self._begin_inline_watch_edit(node)
            return 'break'
        if self.watch_tree.identify_region(event.x, event.y) not in ('tree', 'cell') or item not in self.watch_nodes:
            return
        node = self.watch_nodes[item]
        if node.scalar:
            self._set_wave_visible(item not in self.wave_colors, [node])
            return 'break'

    def _watch_context_menu(self, event):
        item = self.watch_tree.identify_row(event.y)
        if not item:
            return
        if item not in self.watch_tree.selection():
            self.watch_tree.selection_set(item)
        self.watch_tree.focus(item)
        nodes = self._selected_watch_leaves()
        self.watch_menu.entryconfigure(0, state='normal' if any(node.expression not in self.wave_colors for node in nodes) else 'disabled')
        self.watch_menu.entryconfigure(1, state='normal' if any(node.expression in self.wave_colors for node in nodes) else 'disabled')
        self.watch_menu.entryconfigure(3, state='disabled' if self.flashing else 'normal')
        self.watch_menu.entryconfigure(5, state='normal' if len(nodes) == 1 and not self.flashing and not self.replay_reader else 'disabled')
        self._post_menu_at_pointer(self.watch_menu, event)

    @staticmethod
    def _post_menu_at_pointer(menu, event):
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def add_selected(self):
        if self.symbols is None:
            return
        nodes = []
        for item in self.symbol_tree.selection():
            if item in self.nodes:
                nodes.append(self.nodes[item])
        self._add_watch(nodes)

    def add_expression(self):
        try:
            if self.symbols is None:
                raise ValueError('请先加载AXF/ELF')
            self._add_watch([self.symbols.resolve(self.expr_var.get().strip())])
        except Exception as exc:
            self.status_var.set(str(exc))

    def add_address(self):
        try:
            self._add_watch([manual_variable(self.address_var.get().strip(), self.type_var.get())])
        except Exception as exc:
            self.status_var.set(str(exc))

    def remove_selected(self):
        if self.flashing:
            return
        selection = {node.expression for node in self._selected_watch_leaves()}
        self.watch = [node for node in self.watch if node.expression not in selection]
        for name in selection:
            self.wave_colors.pop(name, None)
            self.last_values.pop(name, None)
        self.watch_roots = [root for root in self.watch_roots
                            if any(self._watch_contains(root.expression, node.expression) for node in self.watch)]
        self._rebuild_watch_tree()
        if not self.replay_reader:
            self.worker.submit('set_watch', list(self.watch))
        self.draw_wave()

    def start_samples(self):
        if self.replay_reader:
            self.status_var.set('请先退出回放再开始设备采样')
            return
        if self.flashing or self._project_loading:
            return
        if not self.connected or self._probe_connect_pending:
            self.status_var.set('请先连接探针')
            return
        try:
            self.worker.submit('start_sampling', float(self.hz_var.get()))
            self.stats.clear()
        except ValueError:
            self.status_var.set('采样频率请输入数值')

    def read_once(self):
        if not self.flashing:
            if not self.connected or self._probe_connect_pending:
                self.status_var.set('请先连接探针')
                return
            self.worker.submit('read_once', True)

    def control_cpu(self, action):
        if not self.flashing:
            self.worker.submit('control', action)

    def choose_firmware(self):
        path = filedialog.askopenfilename(parent=self,
                                          filetypes=[('固件文件', '*.hex *.bin *.axf *.elf')])
        if path:
            self.firmware_var.set(path)

    def start_flash(self):
        if self._probe_connect_pending:
            return
        if not self.connected or self.flashing or self._project_loading:
            self.status_var.set('请先连接探针')
            return
        try:
            path = Path(self.firmware_var.get()).resolve()
            if not path.is_file():
                raise ValueError('请选择固件文件')
            base = int(self.base_var.get(), 0)
        except ValueError as exc:
            self.status_var.set(str(exc))
            return
        full_erase = self.full_erase_var.get()
        is_g4 = (self.connected_target or self.target_var.get()).startswith('stm32g4')
        preserve = is_g4 and not full_erase
        erase_text = ('整片擦除，清空片内Flash。' if full_erase else
                      '按扇区擦除，保留末尾4KB菜单参数区。' if preserve else
                      '按扇区擦除，保留固件覆盖范围以外的数据。')
        if not messagebox.askyesno('烧录固件', f'将通过SWD擦写固件并复位设备：\n{path}\n\n{erase_text}\n当前CPU运行和采样会暂停。', parent=self):
            return
        self.flashing = True
        self.symbols_match = None
        self._clear_live_values()
        self._flash_symbol_note = ''
        self.flash_button.configure(state='disabled')
        self.flash_progress.set(0)
        self.main_flash_progress.grid()
        self.worker.submit('flash', str(path), base, preserve, full_erase)

    def _poll(self):
        try:
            keep_polling = self._poll_once()
            self._last_poll_error = None
        except Exception as exc:
            error = (type(exc), str(exc))
            if error != getattr(self, '_last_poll_error', None):
                logging.exception('界面刷新失败')
                self._last_poll_error = error
            if self._closing and not self.worker.is_alive():
                self.destroy()
                return
            try:
                self.status_var.set('界面刷新失败，详细信息已写入 debug.log')
            except tk.TclError:
                return
            keep_polling = True
        if keep_polling:
            try:
                self.after(50, self._poll)
            except tk.TclError:
                pass

    def _poll_once(self):
        count = 0
        deadline = time.perf_counter() + 0.008
        while count < 200 and time.perf_counter() < deadline:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            count += 1
            if kind == 'probes':
                self.probes = {description: uid for uid, description in payload}
                self.probe_combo['values'] = list(self.probes)
                if self.probes and self.probe_var.get() not in self.probes:
                    self.probe_var.set(next(iter(self.probes)))
                if self._quick_connect_after_probe_refresh:
                    self._quick_connect_after_probe_refresh = False
                    if self.probes:
                        self.connect_probe(quick=True)
                    else:
                        self.status_var.set('未发现 ST-Link / CMSIS-DAP 探针，请检查 USB 连接')
            elif kind == 'project_scan':
                scan_id, root, targets, error, target_index = payload
                if scan_id == self._project_scan_id:
                    self._project_loading = False
                    if error:
                        self.project_summary_var.set('工程识别失败')
                        self.status_var.set(error)
                    else:
                        self._apply_project(root, targets, min(target_index, max(0, len(targets) - 1)))
            elif kind == 'project_build_done':
                self._build_running = False
                result, output, built_target, header, build_system, artifacts = payload
                state = build_status(result) if build_system == 'keil' else ('success' if result == 0 else 'error')
                build_label = {'success': '编译成功', 'warning': '编译完成（有警告）', 'error': '编译失败'}[state]
                tool_name = 'MDK5' if build_system == 'keil' else 'CMake / GCC'
                summary = f'{tool_name} {build_label} (exit {result})'
                empty_output = 'Keil 未写出构建日志。' if build_system == 'keil' else 'CMake 未输出构建诊断信息。'
                self._set_build_output(f'{header}\n\n{output or empty_output}\n\n{summary}\n')
                if artifacts is not None:
                    project_firmware = {str(path) for target in self.project_targets for path in target.firmware}
                    built_target.symbols, built_target.firmware = artifacts
                    if self._project_target() is built_target:
                        self._set_project_artifact_choices(built_target, preserve_selection=True)
                        if not self.firmware_var.get() or self.firmware_var.get() in project_firmware:
                            self.firmware_var.set('')
                            self._select_project_firmware()
                symbol_type = 'AXF' if build_system == 'keil' else 'ELF'
                hint = '，详见右侧编译输出' if state == 'error' else f'，烧录新固件后请重新加载 {symbol_type}'
                self.status_var.set(f'{built_target.name} · {build_label}{hint}')
            elif kind == 'connected':
                self._probe_connect_pending = False
                self.connected = True
                self._set_quick_connection_state('connected')
                self.connected_target = payload['target']
                self.target_var.set(payload['target'])
                self.pack_var.set(payload.get('pack', self.pack_var.get()))
                self.clock_var.set(f"{payload['frequency'] / 1000:g}")
                selected_probe = next((label for label, uid in self.probes.items() if uid == payload.get('uid')), None)
                if selected_probe:
                    self.probe_var.set(selected_probe)
                self.connection_var.set(f"{payload['target']}   ·   {payload['frequency']/1000:g} kHz")
                self.connection_dot.configure(style='ConnectionDot.TLabel')
                self.symbols_match = None
                self._clear_live_values()
                if hasattr(self, 'memory_view'):
                    self.memory_view.reset()
                elif hasattr(self, 'memory_region_combo'):
                    self.memory_regions = []
                    self.memory_previous.clear()
                    self.refresh_memory_regions()
                self.status_var.set(f"已连接{payload['target']} · SWD {payload['frequency']/1000:g}kHz · {payload['flash_label']} · {payload['state']}")
            elif kind == 'disconnected':
                self.connected = False
                self._quick_disconnect_pending = False
                self._set_quick_connection_state('pending' if self._probe_connect_pending else 'disconnected')
                self.connected_target = ''
                self.symbols_match = None
                self._clear_live_values()
                self.connection_var.set('正在连接…' if self._probe_connect_pending else '未连接')
                self.connection_dot.configure(style='Muted.TLabel')
                if hasattr(self, 'memory_view'):
                    self.memory_view.reset()
                elif hasattr(self, 'memory_region_combo'):
                    self.memory_regions = []
                    self.memory_previous.clear()
                    self.memory_bytes = {}
                    self.memory_state_var.set('设备已断开')
                if not self._probe_connect_pending:
                    self.status_var.set('已断开连接')
            elif kind == 'connect_failed':
                self._probe_connect_pending = False
                self._quick_disconnect_pending = False
                self._set_quick_connection_state('disconnected')
                self.connection_var.set('未连接')
                self.status_var.set(f'连接失败：{payload}')
            elif kind == 'sampling':
                self.sampling = payload
            elif kind == 'agent_project':
                root, targets, index, table = payload
                self._apply_project(root, targets, index, sync_worker=False, loaded_symbols=table)
            elif kind == 'agent_symbols':
                self._apply_symbol_table(payload, sync_worker=False)
                self.status_var.set(f'已加载{len(payload.variables)}个变量；AXF/ELF须与芯片当前固件一致')
            elif kind == 'agent_flash_start':
                self.flashing = True
                self.symbols_match = None
                self._clear_live_values()
                self._flash_symbol_note = ''
                self.flash_button.configure(state='disabled')
                self.flash_progress.set(0)
                self.main_flash_progress.grid()
            elif kind == 'symbols_match':
                self.symbols_match = payload
                if payload is False:
                    self._clear_live_values()
                self.status_var.set('AXF/ELF与芯片Flash内容一致，变量地址可用' if payload else 'AXF/ELF与芯片Flash内容不一致，请选择匹配的符号文件')
            elif kind == 'firmware_check_result':
                table, path, matched, detail = payload
                if table is not None and self.symbols is table:
                    self.symbols_match = matched
                    if not matched:
                        self._clear_live_values()
                    self.status_var.set(f'{path.name} 与芯片固件一致' if matched else
                                        f'{path.name} 与芯片固件不一致 · {detail}')
            elif kind == 'flash_symbols':
                path, table, issue, from_elf = payload
                if table is not None:
                    if self.symbols is not table:
                        self._apply_symbol_table(table, sync_worker=False)
                    self.symbols_match = True
                    label = next((key for key, value in getattr(self, '_project_symbol_paths', {}).items()
                                  if value == Path(table.path)), '')
                    self.project_symbols_var.set(label)
                    self._flash_symbol_note = f' · 已同步符号 {Path(table.path).name}'
                elif from_elf:
                    self._apply_symbol_table(None, sync_worker=False)
                    self.project_symbols_var.set('')
                    self._flash_symbol_note = f' · 无法加载 {path.name} 的符号：{issue}'
                else:
                    self._flash_symbol_note = f' · {path.name} 没有找到匹配的配套符号文件'
            elif kind == 'update_check_done':
                self._handle_update_check(payload)
            elif kind == 'update_download_done':
                self._handle_update_download(payload)
            elif kind == 'samples':
                if self.connected and not self.flashing:
                    self._accept_samples(payload)
            elif kind in ('error', 'status'):
                if kind == 'error' and self._quick_connect_after_probe_refresh:
                    self._quick_connect_after_probe_refresh = False
                if kind == 'error' and self._probe_connect_pending and payload.startswith('连接已断开：'):
                    continue
                self.status_var.set(payload)
                if kind == 'error' and self.flashing:
                    self._end_flash(False, payload)
            elif kind == 'flash_progress':
                value, label = payload
                self.flash_progress.set(value)
                self.status_var.set(f'{label} {value:.0f}%')
            elif kind in ('flash_done', 'flash_error'):
                self._end_flash(kind == 'flash_done', payload)
            else:
                self.workbench_event(kind, payload)
        self._refresh_values()
        self._update_agent_indicator()
        self.draw_wave()
        if self._closing and not self.worker.is_alive():
            self.destroy()
            return False
        return True

    def _end_flash(self, success, message):
        self.flashing = False
        self.flash_button.configure(state='normal')
        self.main_flash_progress.grid_remove()
        if success:
            self.flash_progress.set(100)
        self.status_var.set(message + self._flash_symbol_note if success else message)
        self._flash_symbol_note = ''

    def _accept_samples(self, samples):
        if self.replay_reader:
            return
        self.total_sample_frames += len(samples)
        for timestamp, values, count, duration in samples:
            if self.origin is None:
                self.origin = timestamp
            self.samples.append((timestamp - self.origin, values.copy()))
            self.wave.append((timestamp, values))
            self.stats.append((timestamp, count, duration))
            self.last_values.update(values)
        if self.stats:
            while len(self.stats) > 1 and self.stats[0][0] < self.stats[-1][0] - 2:
                self.stats.popleft()

    def _clear_live_values(self):
        if self.replay_reader:
            return
        self.last_values.clear()
        self.stats.clear()
        self.rate_var.set('')
        for node in self.watch:
            if self.watch_tree.exists(node.expression):
                self.watch_tree.set(node.expression, 'value', '—')

    def _refresh_values(self):
        for node in self.watch:
            if node.expression in self.last_values:
                mode = {'十进制': 'decimal', '十六进制': 'hex', '枚举': 'enum'}.get(self.watch_format_var.get(), 'decimal')
                self.watch_tree.set(node.expression, 'value', node.display(self.last_values[node.expression], mode))
        if len(self.stats) >= 2:
            dt = self.stats[-1][0] - self.stats[0][0]
            if dt > 0:
                hz = (len(self.stats) - 1) / dt
                kb = sum(item[1] for item in list(self.stats)[1:]) / dt / 1024
                ms = sum(item[2] for item in self.stats) * 1000 / len(self.stats)
                overwritten = max(0, self.total_sample_frames - len(self.samples))
                text = f'实测 {hz:.1f} Hz · 有效读取 {kb:.2f} KB/s · 单次 {ms:.2f} ms · 缓存 {len(self.samples)} 帧'
                if overwritten: text += f' · 已覆盖 {overwritten} 帧'
                self.rate_var.set(text)

    def draw_wave(self):
        # 独立窗口与主页共享采样缓存，当前可见画布按 20Hz 刷新。
        follow = self.plot_end is None
        domain = self.wave_domain_var.get()
        label = '暂停滚屏' if follow else '跟随最新'
        if self.plot_follow_var.get() != label:
            self.plot_follow_var.set(label)
        for bar in (self.wave_toolbar, getattr(self, 'expanded_wave_toolbar', None)):
            if bar:
                style = 'Wave.Live.TButton' if follow else 'Wave.TButton'
                if bar.follow_button.cget('style') != style:
                    bar.follow_button.configure(style=style)
                if getattr(bar, '_wave_domain', None) != domain:
                    bar._wave_domain = domain
                    for name, control in bar.domain_buttons.items():
                        control.configure(style='Wave.Live.TButton' if name == domain else 'Wave.TButton')
                    bar.reflow()
        for footer in (self.measure_label, getattr(self, 'expanded_measure_label', None)):
            if footer and getattr(footer, '_wave_domain', None) != domain:
                footer._wave_domain = domain
                if domain == '频域':
                    footer.configure(textvariable='', text='当前时间窗 FFT · 去均值及 Hann 窗 · 悬停查看频点')
                else:
                    footer.configure(textvariable=self.plot_measure_var)
        if self.wave_canvas is not None and self.wave_window.state() != 'iconic':
            self._draw_wave(self.wave_canvas)
        else:
            self._draw_wave(self.canvas)

    def _draw_wave(self, canvas):
        if not canvas.winfo_ismapped():
            return
        if self.wave_domain_var.get() == '频域':
            import frequency_plot
            self.refresh_spectrum()
            name = self.spectrum_channel_var.get()
            result = self.spectrum_result
            color = self.wave_colors.get(name)
            signature = ('频域', canvas.winfo_width(), canvas.winfo_height(), tuple(self.palette.items()),
                         name, id(result), self.spectrum_note, color)
            if getattr(canvas, '_last_signature', None) != signature:
                frequency_plot.draw(self, canvas, name, result, self.spectrum_note)
                canvas._last_signature = signature
            return
        canvas._spectrum_geometry = None
        canvas._spectrum_result = None
        from advanced_plot import draw, draw_timeline
        seconds = self._wave_seconds()
        # 固定历史窗口时，新到达且位于窗口之外的帧只更新历史条。
        live_extent = None
        if not self.replay_reader and self.wave and self.wave_colors:
            first, last = self.wave[0][0], self.wave[-1][0]
            if self.plot_end is None or last <= self.plot_end or first > self.plot_end - seconds:
                live_extent = (first, last, len(self.wave)) if self.plot_end is None or last <= self.plot_end else (first,)
        signature = (canvas.winfo_width(), canvas.winfo_height(), live_extent, self.origin,
                     tuple(self.wave_colors.items()), self._wave_seconds(), self.plot_end, self.axis_mode.get(),
                     self.axis_low.get(), self.axis_high.get(), tuple(self.axis_ranges.items()),
                     tuple(self.plot_cursors.items()), frozenset(self.plot_hidden),
                     self.replay_position.get() if self.plot_end is None else None, self.replay_reader,
                     tuple(self.palette.items()), self.wave[-1][0] if self.wave and not self.wave_colors else None)
        if getattr(canvas, '_last_signature', None) == signature:
            draw_timeline(self, canvas)
            return
        draw(self, canvas)
        canvas._last_signature = signature

    def export_csv(self):
        if not self.samples:
            return
        path = filedialog.asksaveasfilename(defaultextension='.csv', initialfile='swd_variables.csv')
        if path:
            snapshot = list(self.samples)
            self.status_var.set('正在后台导出CSV')
            def save():
                try:
                    names = list(dict.fromkeys(key for _, values in snapshot for key in values))
                    with open(path, 'w', newline='', encoding='utf-8-sig') as stream:
                        writer = csv.writer(stream)
                        writer.writerow(['time_s'] + names)
                        for timestamp, values in snapshot:
                            writer.writerow([timestamp] + [values.get(name, '') for name in names])
                    self.events.put(('status', f'已导出{len(snapshot)}帧：{path}'))
                except Exception as exc:
                    self.events.put(('error', str(exc)))
            threading.Thread(target=save, daemon=True).start()

    def save_config(self):
        path = filedialog.asksaveasfilename(defaultextension='.json', initialfile='chip_view_watch.json')
        if not path:
            return
        def serialize(nodes):
            return [{'expression': n.expression, 'address': n.address,
                     'manual_type': n.type.name if n.expression.startswith('0x') else None} for n in nodes]
        config = {'symbols': self.elf_var.get(), 'target': self.target_var.get(), 'pack': self.pack_var.get(),
                  'clock_khz': self.clock_var.get(), 'sample_hz': self.hz_var.get(),
                  'watch': serialize(self.watch), 'watch_roots': serialize(self.watch_roots),
                  'plot': {'axis_mode': self.axis_mode.get(), 'low': self.axis_low.get(), 'high': self.axis_high.get(),
                           'seconds': self.seconds_var.get(), 'buffer_frames': self.buffer_frames.get()}}
        Path(path).write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
        self.status_var.set(f'已保存配置：{path}')

    def load_config(self):
        if self.sampling or self.flashing or self.replay_reader:
            return
        path = filedialog.askopenfilename(filetypes=[('观测配置', '*.json')])
        if not path:
            return
        try:
            config = json.loads(Path(path).read_text(encoding='utf-8'))
            for key, variable in [('target', self.target_var), ('pack', self.pack_var), ('clock_khz', self.clock_var), ('sample_hz', self.hz_var)]:
                if key in config:
                    variable.set(config[key])
            if config.get('symbols'):
                self._load_symbols_path(config['symbols'])
            nodes = []
            for item in config.get('watch', []):
                nodes.append(manual_variable(item['address'], item['manual_type']) if item.get('manual_type') else self.symbols.resolve(item['expression']))
            roots = [manual_variable(item['address'], item['manual_type']) if item.get('manual_type')
                     else self.symbols.resolve(item['expression']) for item in config.get('watch_roots', config.get('watch', []))]
            self._clear_watch()
            self._add_watch(nodes)
            allowed = {node.expression for node in self.watch}
            self.watch_roots = [root for root in roots
                                if any(self._watch_contains(root.expression, name) for name in allowed)]
            self.watch_roots.extend(node for node in self.watch
                                    if not any(self._watch_contains(root.expression, node.expression) for root in self.watch_roots))
            self._rebuild_watch_tree()
            self.worker.submit('set_watch', list(self.watch))
            plot = config.get('plot', {})
            from advanced_plot import AXIS_MODES
            if plot.get('axis_mode') in AXIS_MODES:
                self.axis_mode.set(plot['axis_mode'])
            for key, variable in [('low', self.axis_low), ('high', self.axis_high), ('seconds', self.seconds_var), ('buffer_frames', self.buffer_frames)]:
                if key in plot: variable.set(plot[key])
            if plot: self.resize_wave_buffer()
        except Exception as exc:
            self.status_var.set(f'配置载入失败：{exc}')

    def close(self):
        if self._build_running:
            self.status_var.set('\u6784\u5efa\u5b8c\u6210后\u518d\u5173\u95ed')
            return
        if any(self._editor_document_dirty(document) for document in self._editor_documents.values()):
            answer = messagebox.askyesnocancel('\u4fdd\u5b58\u6e90\u7801', '\u6709\u4fee\u6539\u7684\u6e90\u7801\u5c1a\u672a\u4fdd\u5b58\uff0c\u73b0\u5728\u4fdd\u5b58\u5417\uff1f', parent=self)
            if answer is None:
                return
            if answer and not self.save_all_editor_files():
                return
        if self.flashing:
            self.status_var.set('正在烧录，完成后可关闭')
            return
        if not self._closing:
            self._closing = True
            self.worker.submit('close')

    def _update_agent_indicator(self):
        broker = getattr(self, 'agent_broker', None)
        connected = bool(broker and time.monotonic() - broker.last_client_activity < 30)
        state = 'Agent 已连接' if connected else '等待 Agent 接入'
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

    def destroy(self):
        if self.replay_reader:
            self.replay_reader.close()
            self.replay_reader = None
        if self.agent_broker is not None:
            self.agent_broker.close()
            self.agent_broker = None
        # 关闭窗口时取消仍待执行的界面回调。
        for callback in self.tk.splitlist(self.tk.call('after', 'info')):
            self.tk.call('after', 'cancel', callback)
        super().destroy()


def main():
    if sys.argv[1:] == ['--mcp']:
        from agent_mcp import run
        run()
        return
    if len(sys.argv) == 3 and sys.argv[1] == '--export-agent-config':
        from agent_transport import export_configs
        export_configs(sys.argv[2])
        return
    log_dir = Path.home() / 'AppData/Local/ChipView'
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(log_dir / 'debug.log'), encoding='utf-8', level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(name)s %(message)s')
    if len(sys.argv) == 3 and sys.argv[1] == '--diagnose':
        # 打包后的只读自检，便于检查USB依赖、设备包及Tk资源。
        report = {}
        try:
            from pyocd.target.pack.pack_target import PackTargets
            from pyocd.target import TARGET
            report['probes'] = list_probes()
            report['pack'] = find_pack()
            report['packs'] = sorted({find_pack(name) for name in COMMON_TARGETS} - {''})
            PackTargets.populate_targets_from_pack(report['packs'])
            report['target_available'] = 'stm32g484cetx' in TARGET
            report['targets'] = {target: target in TARGET for target in COMMON_TARGETS}
            app = ChipView(enable_agent=False)
            app.withdraw()
            app.update_idletasks()
            report['gui'] = app.title()
            report['menus'] = [app.menu_bar.entrycget(i, 'label') for i in range(app.menu_bar.index('end') + 1)]
            report['config_panels'] = sorted(app.config_panels)
            report['docked_settings'] = all(panel.winfo_toplevel() is app for panel in app.config_panels.values())
            report['explorer'] = 'explorer' in app.config_panels and bool(app.sidebar_buttons['资源管理器'].cget('image'))
            report['single_titlebar'] = sys.platform != 'win32' or not (
                ctypes.windll.user32.GetWindowLongW(app._native_icon_window, -16) & 0x00C00000)
            report['window_icon'] = app.iconbitmap()
            if sys.platform == 'win32':
                report['native_icons'] = len(getattr(app, '_native_icons', [])) == 2 and all(
                    ctypes.windll.user32.SendMessageW(app._native_icon_window, 0x7F, kind, 0) == handle
                    for kind, handle in app._native_icons)  # WM_GETICON
                app_id = ctypes.c_wchar_p()
                if ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(app_id)) == 0:
                    report['app_id'] = app_id.value
                    ctypes.windll.ole32.CoTaskMemFree(app_id)
            app.worker.submit('close')
            app.worker.join(3)
            app.destroy()
            report['ok'] = all(report['targets'].values()) and report['single_titlebar'] and report['docked_settings'] and report['explorer'] and (sys.platform != 'win32' or
                          report.get('app_id') == APP_ID and report.get('native_icons', False))
        except Exception as exc:
            report['ok'] = False
            report['error'] = str(exc)
            logging.exception('打包自检失败')
        Path(sys.argv[2]).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return
    app = ChipView()
    app.mainloop()


if __name__ == '__main__':
    main()
