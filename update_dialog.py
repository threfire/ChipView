"""在线更新的下载、校验和安装确认窗口。"""
import math
import threading
import tkinter as tk
from tkinter import ttk

from github_updater import download_release


def _bytes(value):
    for unit in ('B', 'KiB', 'MiB'):
        if value < 1024 or unit == 'MiB':
            return f'{value:.1f} {unit}' if unit != 'B' else f'{int(value)} B'
        value /= 1024


def _remaining(seconds):
    minutes, seconds = divmod(math.ceil(seconds), 60)
    if minutes >= 60:
        return f'{minutes // 60} 小时 {minutes % 60} 分'
    return f'{minutes} 分 {seconds} 秒' if minutes else f'{seconds} 秒'


class UpdateDialog(tk.Toplevel):
    def __init__(self, app, current, release, destination):
        super().__init__(app)
        self.withdraw()
        self.title('ChipView 更新')
        self.transient(app)
        self.resizable(False, False)
        self.release = release
        self.destination = destination
        self.protocol('WM_DELETE_WINDOW', self.dismiss)
        self.bind('<Escape>', lambda event: self.dismiss())
        body = ttk.Frame(self, padding=(24, 20))
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text=f'ChipView   {current}   →   {release.version}',
                  style='WelcomeMuted.TLabel').grid(row=0, column=0, sticky='w')
        self.stage = ttk.Label(body, style='Welcome.TLabel', font=('Microsoft YaHei UI', 13, 'bold'))
        self.stage.grid(row=1, column=0, sticky='w', pady=(10, 8))
        self.percent = ttk.Label(body, style='Welcome.TLabel', font=('Segoe UI', 15, 'bold'))
        self.percent.grid(row=1, column=1, sticky='e', pady=(10, 8))
        ttk.Style(self).configure('Update.Horizontal.TProgressbar', thickness=9)
        self.bar = ttk.Progressbar(body, length=440, style='Update.Horizontal.TProgressbar')
        self.bar.grid(row=2, column=0, columnspan=2, sticky='ew')
        self.amount = ttk.Label(body, style='Welcome.TLabel')
        self.amount.grid(row=3, column=0, sticky='w', pady=8)
        self.rate = ttk.Label(body, style='Welcome.TLabel')
        self.rate.grid(row=3, column=1, sticky='e')
        self.detail = ttk.Label(body, style='WelcomeMuted.TLabel', wraplength=440)
        self.detail.grid(row=4, column=0, columnspan=2, sticky='w')
        actions = ttk.Frame(body)
        actions.grid(row=5, column=0, columnspan=2, sticky='e', pady=(18, 0))
        self.secondary = ttk.Button(actions, command=self.dismiss)
        self.secondary.pack(side='left')
        self.primary = ttk.Button(actions, style='Accent.TButton')
        self.start()
        self.update_idletasks()
        x = app.winfo_rootx() + (app.winfo_width() - self.winfo_reqwidth()) // 2
        y = app.winfo_rooty() + (app.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f'{x:+d}{y:+d}')
        self.deiconify()

    def start(self):
        self.stall_timer = None
        self.cancel = threading.Event()
        self.running = True
        self.primary.pack_forget()
        self.secondary.configure(text='取消下载', state='normal')
        self.stage.configure(text='正在连接 GitHub…')
        self.master.status_var.set('正在连接 GitHub…')
        self.percent.configure(text='—')
        self.amount.configure(text='等待响应')
        self.rate.configure(text='—')
        self.detail.configure(text='下载期间可以继续使用 ChipView。')
        self.bar.configure(mode='indeterminate')
        self.bar.start()
        events = self.master.events

        def download():
            try:
                download_release(self.release, self.destination, cancel=self.cancel,
                                 progress=lambda p: events.put(('update_progress', p)))
                error = ''
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            events.put(('update_download_done', error))

        threading.Thread(target=download, name='ChipViewUpdateDownload', daemon=True).start()

    def dismiss(self):
        if self.running:
            self.cancel.set()
            self.bar.stop()
            self.rate.configure(text='')
            self.stage.configure(text='正在取消下载…')
            self.detail.configure(text='等待当前网络请求结束并清理临时文件。')
            self.secondary.configure(state='disabled')
            return
        self.master.update_dialog = None
        self.destroy()

    def stalled(self):
        self.stall_timer = None
        if not self.cancel.is_set():
            self.rate.configure(text='0 B/s')
            self.detail.configure(text='正在等待网络数据…')

    def progress(self, p):
        if self.cancel.is_set():
            return
        if self.stall_timer:
            self.after_cancel(self.stall_timer)
        self.stall_timer = None if p.verifying else self.after(3000, self.stalled)
        stage = '正在校验 SHA-256' if p.verifying else '正在下载更新'
        self.stage.configure(text=stage)
        amount = _bytes(p.received)
        eta = '正在估算剩余时间…' if p.total else '文件大小未知，暂时无法估算剩余时间。'
        if p.total:
            if str(self.bar['mode']) != 'determinate':
                self.bar.stop()
            percent = min(100, 100 * p.received / p.total)
            self.bar.configure(mode='determinate', value=percent)
            self.percent.configure(text=f'{math.floor(percent)}%')
            amount += ' / ' + _bytes(p.total)
            if p.speed:
                eta = '预计剩余 ' + _remaining(max(0, p.total - p.received) / p.speed)
        self.amount.configure(text=amount)
        self.rate.configure(text=f'{_bytes(p.speed)}/s' if p.speed and not p.verifying else '—')
        self.detail.configure(text='正在核对更新文件的完整性…' if p.verifying else eta)
        self.master.status_var.set(f'{stage}  {self.percent["text"]}  {amount}')

    def finish(self, error):
        if self.stall_timer:
            self.after_cancel(self.stall_timer)
        self.running = False
        self.bar.stop()
        if self.cancel.is_set():
            self.master.status_var.set('已取消下载')
            self.dismiss()
            return
        stage = '更新失败' if error else '校验通过，可以安装'
        self.master.status_var.set(stage)
        self.stage.configure(text=stage)
        self.bar.configure(mode='determinate', value=0 if error else 100)
        if error:
            self.amount.configure(text='未安装更新')
        self.rate.configure(text='')
        self.percent.configure(text='' if error else '100%')
        self.detail.configure(text=error or '安装将关闭 ChipView，完成后自动启动新版本。')
        self.secondary.configure(text='关闭' if error else '暂不安装')
        self.primary.configure(text='重试下载' if error else '安装并重启',
                               command=self.start if error else self.install)
        self.primary.pack(side='left', padx=(10, 0))

    def install(self):
        self.withdraw()
        self.master.close(update_path=self.destination)
        if not self.master._closing:
            self.deiconify()
            self.detail.configure(text='安装尚未开始。请先完成构建、烧录或保存操作，再重试。')
