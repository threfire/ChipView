---
name: chipview-debug
description: 通过 ChipView MCP 读取 STM32 内存变量、结构体、采样数据和调试状态，并按用户指令控制 CPU 或烧录固件。用于 ST-Link、DAPLink 连接的本机调试。
---

使用已配置的 chipview MCP 工具。服务由 `ChipView.exe --mcp` 启动，自动打开界面并共享同一个探针会话，所有硬件操作在后台线程依次执行。

先用 `status` 查看连接；需要连接时用 `list_probes` 取得 uid，用 `open_project` 识别目标和 AXF/ELF，再调用 `connect`。多个探针时明确选择 uid；更换设备前调用 `disconnect`。

`list_variables` 按名称检索，`describe_variable` 查看结构体成员与地址，`read_variables` 支持 `g_state.member`、`g_array[0].value`，展开上限为 1024 个标量。首次读取会核对符号文件与设备 Flash 内容；使用与板上固件同次编译的 AXF/ELF。

`read_memory` 在 CPU 保持当前状态时读取原始字节；外设寄存器可能具有读后清除行为。多个运行中变量的读取可能跨越应用更新时刻。

`snapshot` 暂停CPU捕获当前观测列表，然后恢复原运行状态并返回捕获值。它会停止连续采样；DMA等总线主设备及数据缓存仍受硬件配置影响。`write_variable` 默认在CPU运行中修改RAM标量并读回校验。传入`allow_running=false`时先要求CPU暂停；工具会检查地址位于RAM并读回校验。CPU同时运行时程序可能更新该变量，位域仍要求CPU已暂停。`call_stack` 使用DWARF调用帧信息返回已解析函数层级，缺失规则时提供停止原因；`threads` 读取FreeRTOS任务列表，两者都要求CPU已暂停及符号与设备匹配。

`capture` 采集 0.05～10 秒并返回实测频率、统计量与样本，可用 csv_path 导出全部数据。该调用期间界面操作排队，界面连续采样须先停止。返回请求频率和实测频率，分析时使用样本 time_s 时间戳。

按用户已授权的调试范围执行暂停、单步、复位、设置断点、写入或烧录。`read_registers`、硬件断点、`write_memory` 要求 CPU 已暂停；运行状态下先明确执行 `control(action="halt")`，操作结束按调试意图恢复运行。RAM 写入最多 4096 字节并读回校验。

`flash_firmware` 支持 BIN、HEX、AXF/ELF，复用界面的范围验证和读回校验，完成后复位运行。full_erase 默认 false；G4 默认保留菜单参数区。full_erase 为 true 时清除全片 Flash 含参数。调用超时后先查询状态，核实结果后再决定下一步。
