"""MCP标准stdio服务；GUI与探针之间的数据通过本机桥接发送。"""

import logging
import os
import sys


def restore_stdio():
    """PyInstaller windowed程序在MCP模式下恢复Agent传入的管道句柄。"""
    if sys.platform != 'win32':
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.windll.kernel32
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    for name, number, flag in (('stdin', -10, os.O_RDONLY), ('stdout', -11, os.O_WRONLY), ('stderr', -12, os.O_WRONLY)):
        if getattr(sys, name) is None:
            handle = kernel.GetStdHandle(number & 0xFFFFFFFF)
            if not handle or handle == ctypes.c_void_p(-1).value:
                raise RuntimeError('MCP模式需要由Agent以标准输入输出管道启动')
            descriptor = msvcrt.open_osfhandle(handle, flag | os.O_BINARY)
            stream = os.fdopen(descriptor, 'r' if name == 'stdin' else 'w', encoding='utf-8', buffering=1)
            setattr(sys, name, stream)


def create_server(client=None):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    from agent_transport import AgentClient
    client = client or AgentClient()
    server = FastMCP('ChipView', instructions='通过本机ChipView会话调试STM32；读取默认保持CPU运行，写入、暂停、复位、烧录按用户指令执行。')
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    export = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
    change = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)

    @server.tool(annotations=read)
    def status() -> dict:
        """返回共享探针会话、CPU运行状态、符号文件和采样状态。"""
        return client.call('status')

    @server.tool(annotations=read)
    def list_probes() -> list[dict]:
        """枚举ST-Link和CMSIS-DAP探针，返回供connect使用的uid。"""
        return client.call('list_probes')

    @server.tool(annotations=change)
    def open_project(path: str, target_index: int = 0) -> dict:
        """识别工程芯片、AXF/ELF和烧录文件；同步资源管理器，不烧录。target_index为零起始下标。"""
        return client.call('open_project', path=path, target_index=target_index)

    @server.tool(annotations=change)
    def connect(uid: str = '', target: str = '', frequency: int = 1000000, pack: str = '') -> dict:
        """保持CPU原运行状态连接。target例如stm32h723xx；可使用open_project识别值，相同会话直接复用。"""
        return client.call('connect', uid=uid, target=target, frequency=frequency, pack=pack)

    @server.tool(annotations=change)
    def disconnect() -> dict:
        """断开共享探针并停止界面采样。"""
        return client.call('disconnect')

    @server.tool(annotations=change)
    def load_symbols(path: str, verify: bool = True) -> dict:
        """加载AXF/ELF调试信息；已连接时默认逐段核对Flash，避免使用过期变量地址。"""
        return client.call('load_symbols', path=path, verify=verify)

    @server.tool(annotations=read)
    def list_variables(query: str = '', offset: int = 0, limit: int = 100) -> dict:
        """按名称筛选全局变量和结构体，可分页，limit最多200。"""
        return client.call('list_variables', query=query, offset=offset, limit=limit)

    @server.tool(annotations=read)
    def describe_variable(expression: str) -> dict:
        """解析变量地址、类型和最多100个子成员，支持structure.member及array[0]。"""
        return client.call('describe_variable', expression=expression)

    @server.tool(annotations=read)
    def read_variables(expressions: list[str]) -> dict:
        """读取1～1024个标量/结构体成员；先核对符号与Flash，保持CPU运行。"""
        return client.call('read_variables', expressions=expressions)

    @server.tool(annotations=read)
    def read_memory(address: str, length: int = 64) -> dict:
        """按十六进制地址读取1～65536字节，返回十六进制数据；外设寄存器可能有读清除副作用。"""
        return client.call('read_memory', address=address, length=length)

    @server.tool(annotations=export)
    def capture(expressions: list[str], duration: float = 1.0, frequency: int = 100, sample_limit: int = 1000, csv_path: str = '') -> dict:
        """采集0.05～10秒变量数据，返回实测频率、极值、均值、标准差及最多2000个样本，可指定CSV保存路径。"""
        return client.call('capture', expressions=expressions, duration=duration, frequency=frequency, sample_limit=sample_limit, csv_path=csv_path)

    @server.tool(annotations=read)
    def read_registers(names: list[str] | None = None) -> dict:
        """读取已暂停CPU的寄存器；要求调用方先明确halt，工具不自动暂停或恢复CPU。"""
        return client.call('read_registers', names=names)

    @server.tool(annotations=change)
    def control(action: str) -> dict:
        """执行halt/resume/reset/step/stop_sampling。reset会复位CPU，step要求CPU已暂停。"""
        return client.call('control', action=action)

    @server.tool(annotations=change)
    def set_breakpoint(address: str) -> dict:
        """在已暂停CPU上设置硬件断点，地址例如0x08001234，不修改Flash代码。"""
        return client.call('set_breakpoint', address=address)

    @server.tool(annotations=change)
    def remove_breakpoint(address: str) -> dict:
        """在已暂停CPU上移除指定地址的硬件断点。"""
        return client.call('remove_breakpoint', address=address)

    @server.tool(annotations=change)
    def write_memory(address: str, data_hex: str) -> dict:
        """修改已暂停CPU的RAM，最多4096字节；要求用户授权具体变量/地址修改，写后读回校验。"""
        return client.call('write_memory', address=address, data_hex=data_hex)

    @server.tool(annotations=change)
    def flash_firmware(path: str = '', base_address: str = '0x08000000', full_erase: bool = False) -> dict:
        """擦写并校验固件，完成后复位运行；path可取当前工程产物。full_erase默认False，True会清空整个Flash含参数。"""
        return client.call('flash_firmware', path=path, base_address=base_address, full_erase=full_erase)

    @server.tool(annotations=change)
    def write_variable(expression: str, value: str, allow_running: bool = True) -> dict:
        """按变量类型写入 RAM 标量并读回校验。默认允许 CPU 运行中写普通标量，位域仍要求暂停。"""
        return client.call('write_variable', expression=expression, value=value,
                           allow_running=allow_running)

    @server.tool(annotations=change)
    def snapshot() -> dict:
        """暂停CPU读取当前观测项快照，返回捕获值，随后恢复原CPU运行状态；DMA和缓存仍受硬件配置影响。"""
        return client.call('snapshot')

    @server.tool(annotations=read)
    def call_stack() -> dict:
        """读取已暂停CPU的调用栈，使用匹配AXF/ELF的调用帧信息回溯，返回已解析层级及停止原因。"""
        return client.call('call_stack')

    @server.tool(annotations=read)
    def threads() -> dict:
        """读取已暂停CPU的FreeRTOS任务名、状态、优先级和保存栈指针；要求固件保留任务符号。"""
        return client.call('threads')

    return server


def run():
    restore_stdio()
    logging.getLogger('mcp').setLevel(logging.WARNING)
    create_server().run(transport='stdio')
