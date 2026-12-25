# ChipView 项目工作流

每次修改本项目的代码、界面、配置或打包流程前，先读取并遵循 `.agents/skills/chipview-error-prevention/SKILL.md`。启动流程或 Tkinter 布局发生变化后，重新构建并实际启动发布版 EXE，确认主窗口可打开后再交付。

需要重新构建时，直接关闭本项目 dist 目录下运行的 ChipView.exe 实例（含 MCP 进程），等待退出后在原路径覆盖构建，无需再次询问。
