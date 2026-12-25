"""本机Agent桥接：MCP进程通过回环接口复用GUI的工作线程。"""

from collections import deque
import json
import logging
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
from http.client import RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.request import Request, build_opener, ProxyHandler

from agent_api import TOOL_NAMES

LOG = logging.getLogger(__name__)
ENDPOINT_PATH = Path(os.environ.get('CHIPVIEW_AGENT_ENDPOINT', str(Path.home() / 'AppData/Local/ChipView/agent_endpoint.json')))
OPENER = build_opener(ProxyHandler({}))


class AgentBroker:
    def __init__(self, api, endpoint_path=ENDPOINT_PATH):
        self.api = api
        self.last_client_activity = 0.0
        self.history = deque(maxlen=40)
        self.running = {}
        self.lock = threading.Lock()
        self.read_only = False
        self.paused = False
        self.client_ids = {}
        self.endpoint_path = Path(endpoint_path)
        self.token = secrets.token_urlsafe(32)
        broker = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.connection.settimeout(5)
                if self.path != '/rpc' or self.headers.get('Authorization') != 'Bearer ' + broker.token:
                    self.send_error(403)
                    return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 1024 * 1024:
                        raise ValueError('请求大小超限')
                    message = json.loads(self.rfile.read(length))
                    method = message.get('method')
                    args = message.get('arguments', {})
                    if method not in (*TOOL_NAMES, '_ping', '_heartbeat') or not isinstance(args, dict):
                        raise ValueError('无效工具请求')
                    if method == '_ping':
                        value = {'pid':os.getpid()}
                    elif method == '_heartbeat':
                        with broker.lock:
                            now = time.monotonic()
                            broker.client_ids = {k:t for k,t in broker.client_ids.items() if now-t < 30}
                            broker.client_ids[str(args.get('id',''))[:48]] = now
                            broker.last_client_activity = now
                        value = True
                    else:
                        value = broker.api.worker.call(broker.invoke, method, args, timeout=180)
                    response = {'result': value}
                except Exception as exc:
                    LOG.info('Agent请求失败：%s', exc)
                    response = {'error': str(exc)}
                payload = json.dumps(response, ensure_ascii=False, allow_nan=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.endpoint = {'port': self.server.server_port, 'token': self.token, 'pid': os.getpid(), 'version': 1}
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        self.endpoint_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.endpoint_path.with_name(f'{self.endpoint_path.name}.{os.getpid()}.tmp')
        try:
            temporary.write_text(json.dumps(self.endpoint), encoding='utf-8')
            temporary.replace(self.endpoint_path)
        except OSError:
            self.server.server_close()
            raise
        self.thread.start()

    def invoke(self, method, args):
        key = threading.get_ident()
        result = '失败'
        with self.lock:
            self.running[key] = method
            self.last_client_activity = time.monotonic()
        try:
            if self.paused:
                raise RuntimeError('Agent 接入已暂停')
            if self.read_only and (method not in ('status','list_variables','describe_variable',
                    'read_variables','read_memory','read_registers','call_stack','threads','list_probes','capture')
                    or args.get('csv_path')):
                raise RuntimeError('当前 Agent 仅允许只读操作')
            value = self.api.execute(method,args)
            result = '完成'
            return value
        finally:
            with self.lock:
                self.running.pop(key,None)
                self.last_client_activity = time.monotonic()
                self.history.appendleft(f"{time.strftime('%H:%M:%S')}  {method}  {result}")

    def snapshot(self):
        with self.lock:
            return (next(iter(self.running.values()), ''), tuple(self.history),
                    sum(time.monotonic()-t < 30 for t in self.client_ids.values()))

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        try:
            if json.loads(self.endpoint_path.read_text(encoding='utf-8')).get('token') == self.token:
                self.endpoint_path.unlink()
        except (OSError, ValueError):
            pass


def rpc(endpoint, method, arguments=None, timeout=185):
    port = endpoint.get('port')
    if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(endpoint.get('token'), str):
        raise ValueError('ChipView本机服务信息无效')
    request = Request(f'http://127.0.0.1:{port}/rpc',
                      data=json.dumps({'method': method, 'arguments': arguments or {}}).encode('utf-8'),
                      headers={'Authorization': 'Bearer ' + endpoint['token'], 'Content-Type': 'application/json'})
    with OPENER.open(request, timeout=timeout) as response:
        result = json.load(response)
    if 'error' in result:
        raise RuntimeError(result['error'])
    return result['result']


def launch_command():
    if getattr(sys, 'frozen', False):
        return [sys.executable]
    executable = Path(sys.executable)
    windowed = executable.with_name('pythonw.exe')
    return [str(windowed if windowed.exists() else executable), str(Path(__file__).with_name('chip_view.py'))]


def find_service(auto_launch=True):
    def probe():
        try:
            endpoint = json.loads(ENDPOINT_PATH.read_text(encoding='utf-8'))
            rpc(endpoint, '_ping', timeout=1)
            return endpoint
        except (OSError, ValueError, RuntimeError):
            return None
    endpoint = probe()
    if endpoint is not None:
        return endpoint
    if not auto_launch:
        raise RuntimeError('ChipView尚未启动')
    kwargs = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
    if getattr(sys, 'frozen', False):
        # GUI使用独立的解包目录。
        kwargs['env'] = {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
    if sys.platform == 'win32':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    subprocess.Popen(launch_command(), **kwargs)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        endpoint = probe()
        if endpoint is not None:
            return endpoint
        time.sleep(0.2)
    raise RuntimeError('ChipView启动超时，请手动打开软件后重新调用工具')


class AgentClient:
    def __init__(self):
        self.endpoint = None
        self.client_id = secrets.token_hex(8)
        self.heartbeat = None

    def keep_alive(self):
        while self.endpoint is not None:
            try:
                rpc(self.endpoint, '_heartbeat', {'id':self.client_id}, timeout=2)
            except (OSError, ValueError, RuntimeError, ConnectionError):
                break
            time.sleep(10)

    def call(self, method, **arguments):
        if self.endpoint is None:
            self.endpoint = find_service()
        recoverable = method in {'_ping', 'status', 'list_probes', 'list_variables',
                                 'describe_variable', 'read_variables', 'read_memory'}
        attempts = 2 if recoverable else 1
        for attempt in range(attempts):
            try:
                value = rpc(self.endpoint, method, arguments)
                if method != '_ping' and not (self.heartbeat and self.heartbeat.is_alive()):
                    self.heartbeat = threading.Thread(target=self.keep_alive,daemon=True)
                    self.heartbeat.start()
                return value
            except (OSError, TimeoutError, URLError, RemoteDisconnected, ConnectionError) as exc:
                self.endpoint = None
                if attempt + 1 >= attempts:
                    raise RuntimeError('ChipView 连接中断，请重新连接并确认设备状态') from exc
                self.endpoint = find_service()

def client_configs():
    command = launch_command()
    command += ['--mcp']
    config = {'command': command[0], 'args': command[1:]}
    vscode = {'servers': {'chipview': {'type': 'stdio', **config}}}
    standard = {'mcpServers': {'chipview': config}}
    toml = '[mcp_servers.chipview]\ncommand = ' + json.dumps(config['command']) + '\nargs = ' + json.dumps(config['args']) + '\n'
    return {'mcp.json': standard, 'vscode-mcp.json': vscode, 'codex-mcp.toml': toml}


def export_configs(folder):
    import shutil
    destination = Path(folder)
    destination.mkdir(parents=True, exist_ok=True)
    for name, value in client_configs().items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2) + '\n'
        (destination / name).write_text(text, encoding='utf-8')
    skill = Path(__file__).parent / 'agent_skill/chipview-debug/SKILL.md'
    if skill.exists():
        target = destination / 'chipview-debug'
        target.mkdir(exist_ok=True)
        shutil.copyfile(skill, target / 'SKILL.md')
    return str(destination.resolve())
