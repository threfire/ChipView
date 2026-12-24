ChipView 已内置 MCP（供 Agent 调用工具的通信协议）服务，启动命令为 `ChipView.exe --mcp`，客户端使用标准输入输出管道交换消息。服务自动打开 ChipView 界面，界面与 Agent 共用同一个 pyOCD 探针会话，硬件请求在后台线程依次执行。

手动打开的 ChipView 可跨客户端会话持续复用。自动启动的界面由启动它的客户端管理生命周期，Windows 客户端退出时可能一并回收界面进程。

在“配置 → Agent 接入”复制 MCP 配置，或导出 `mcp.json`、`vscode-mcp.json`、`codex-mcp.toml` 和 `chipview-debug/SKILL.md`。通用配置用于支持 mcpServers 的客户端，VS Code 配置使用 servers，Codex 配置使用 mcp_servers；将对应配置加入客户端后重新加载工具。Skill 为调试操作说明，可复制到客户端的技能目录。导出的命令使用当前程序绝对路径，移动程序后重新导出。命令行 `ChipView.exe --export-agent-config 输出目录` 也可导出配置。

Agent 可通过 status 查看会话、list_probes 枚举探针、open_project 识别工程、connect 连接设备、list_variables 检索变量、describe_variable 查看结构体成员、read_variables 读取值、read_memory 读取原始字节、capture 采样并导出 CSV。另提供 read_registers、control、set_breakpoint、remove_breakpoint、write_memory、flash_firmware 和 disconnect。变量读取前核对 AXF/ELF 与设备 Flash 内容；采样返回实际频率，单次最长 10 秒，期间界面操作排队。多个运行中变量的读取可能跨越应用更新时刻。

2.0新增write_variable、snapshot、call_stack、threads，合计21个工具，变量读取上限提升至1024个标量。write_variable默认允许在运行中写入普通RAM标量并读回校验，设置allow_running=false时要求CPU暂停，位域写入仍要求CPU已暂停。snapshot暂停读取当前观测列表并恢复原运行状态；call_stack使用编译调试信息回溯，threads检查FreeRTOS任务，两者要求CPU已暂停及匹配的符号文件。DMA和目标数据缓存仍受芯片硬件配置影响。

写 RAM、寄存器读取及硬件断点要求 CPU 已暂停；暂停、复位、单步、写入及烧录由 Agent 按用户指令执行。烧录复用现有芯片检查、范围检查和读回校验，默认按扇区擦写，G4 默认保留菜单参数区；整片擦除会清空全部 Flash。通信超时后先查询状态核实结果。本机桥接仅监听 127.0.0.1，并使用每次启动生成的随机令牌；接入客户端与 ChipView 运行于同一台电脑。
