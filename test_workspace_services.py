import queue
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from runtime_services import CommandQueue, DisplayQueue, Recording, ReadCycle
from analysis_tools import SessionReader
from demo_device import DemoTarget, BASE
from agent_api import AgentAPI
from backend import DebugWorker
from agent_transport import AgentBroker, rpc


class ServiceTest(unittest.TestCase):
    def test_cancel_queued_capture(self):
        worker = DebugWorker(queue.SimpleQueue())
        worker.request_epoch = worker.capture_epoch
        worker.cancel_capture()
        with self.assertRaisesRegex(RuntimeError,'已取消'):
            AgentAPI(worker).capture(['test'])
        worker.request_epoch = None
        with self.assertRaisesRegex(ValueError,'频率'):
            AgentAPI(worker).capture(['test'],frequency=0)

    def test_priority_and_display_backpressure(self):
        stream = object()
        commands = CommandQueue()
        commands.put(('read_once', ()))
        commands.put(('prbs_command', (stream, 'start', {})))
        commands.put(('prbs_command', (stream, 'stop', None)))
        self.assertEqual(commands.get()[1][1], 'stop')
        self.assertEqual(commands.get()[0], 'read_once')
        self.assertTrue(commands.empty())
        events = DisplayQueue()
        events.put(('error','keep'))
        for i in range(30):
            events.put(('samples',[i]))
        self.assertEqual(events.dropped,18)
        self.assertEqual(events.get(),('error','keep'))
        self.assertEqual(events.get(),('samples',[18]))

    def test_shared_read(self):
        target = DemoTarget()
        cycle = ReadCycle(target)
        with patch.object(target,'read_memory_block8',wraps=target.read_memory_block8) as read:
            cycle.read(BASE,48)
            self.assertEqual(cycle.read(BASE,1),b'\x01')
            self.assertEqual(read.call_count,1)

    def test_background_recording(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'run.cvsession'
            writer = Recording(path,{})
            writer.submit((None,{'a':{'address':0}}))
            for i in range(1200):
                writer.append(i*.001,{'a':i})
            writer.close()
            reader = SessionReader(path)
            self.assertEqual(reader.count,1200)
            self.assertIn('a',reader.metadata['variables'])
            reader.close()

    def test_agent_controls(self):
        worker = DebugWorker(queue.SimpleQueue())
        worker.start()
        try:
            with TemporaryDirectory() as folder:
                broker = AgentBroker(AgentAPI(worker),Path(folder)/'demo.json')
                try:
                    rpc(broker.endpoint,'_heartbeat',{'id':'test'})
                    self.assertEqual(broker.snapshot()[2],1)
                    broker.read_only = True
                    with self.assertRaisesRegex(RuntimeError,'只读'):
                        rpc(broker.endpoint,'control',{'action':'halt'})
                    broker.paused = True
                    with self.assertRaisesRegex(RuntimeError,'暂停'):
                        rpc(broker.endpoint,'status')
                    self.assertEqual(len(broker.snapshot()[1]),2)
                finally:
                    broker.close()
        finally:
            worker.submit('close')
            worker.join(3)


class WorkspaceTest(unittest.TestCase):
    def test_workspace_restore_without_device(self):
        from chip_view import ChipView
        from demo_device import demo_symbols
        with TemporaryDirectory() as folder, patch.object(ChipView,'refresh_probes'):
            app = ChipView(enable_agent=False)
            try:
                app.project_root = Path(folder)
                app._profiles_path = Path(folder)/'workspaces.json'
                app._apply_symbol_table(demo_symbols())
                app.restore_project(0)
                app._add_watch([app.symbols.resolve('目标转速')])
                app.show_workspace('monitor')
                app.hz_var.set('321')
                app.update()
                app.remember_project()
                self.assertTrue(app._profiles_path.exists())
                app._apply_symbol_table(demo_symbols())
                app.hz_var.set('50')
                app.restore_project(0)
                app.update()
                self.assertEqual(int(app.hz_var.get()),321)
                self.assertIn('目标转速',[v.expression for v in app.watch])
                self.assertFalse(app.connected or app.sampling)
            finally:
                app.worker.submit('close')
                app.worker.join(3)
                app.destroy()

    def test_logo_demo_and_experiment(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        def wait(condition):
            deadline = time.monotonic()+5
            while time.monotonic()<deadline:
                app.update()
                if condition():
                    return
                time.sleep(.015)
            self.fail((app.status_var.get(),app.wheel_prbs_page.notice['text']))
        try:
            with patch.object(app,'refresh_probes'):
                wait(lambda:app.flow_logo.timer is not None)
                calls = []
                app.register_tool('测试扩展', lambda: calls.append(True))
                app.menus['工具'].invoke('测试扩展')
                self.assertEqual(calls,[True])
                self.assertIn('测试扩展',app.builtin_tools())
                before = app.flow_logo.frame
                wait(lambda:app.flow_logo.frame is not before)
                from PIL import Image, ImageTk
                logo = app.flow_logo
                logo.toggle()
                self.assertIsNone(logo.timer)
                logo.paint(.25)
                first = ImageTk.getimage(logo.frame)
                logo.paint(.62)
                second = ImageTk.getimage(logo.frame)
                self.assertNotEqual(first.tobytes(),second.tobytes())
                self.assertEqual(first.getchannel('A').tobytes(),second.getchannel('A').tobytes())
                logo.toggle()
                app.toggle_demo()
                wait(lambda:app.demo and app.sampling and len(app.wave)>5)
                self.assertIsNone(app.flow_logo.timer)
                app.math_channels['误差'] = ('目标转速','差值','实际转速',1)
                wait(lambda:'误差' in app.last_values)
                wait(lambda:getattr(app.canvas,'_plot_geometry',None))
                app.wave_reference()
                self.assertTrue(app.reference)
                app.mark_wave()
                self.assertEqual(app.markers[-1][1],1)
                with TemporaryDirectory() as folder:
                    path = Path(folder)/'波形.png'
                    with patch('workspace_ui.filedialog.asksaveasfilename',return_value=str(path)):
                        app.save_wave_image()
                    with Image.open(path) as png:
                        self.assertEqual(png.format,'PNG')
                        png.verify()
                app.wave_reference()
                self.assertFalse(app.reference)
                app.show_workspace('wheel_prbs')
                page = app.wheel_prbs_page
                wait(lambda:page.ready)
                self.assertTrue(page.start_btn.winfo_ismapped())
                with patch('wheel_prbs_window.messagebox.askyesno',return_value=True):
                    page.start()
                wait(lambda:page.active and len(page.records)>12)
                self.assertTrue(any(r['commanded_current'] for t,r in page.records))
                wait(lambda:app.stop_experiment.winfo_ismapped())
                app.stop_experiment.invoke()
                wait(lambda:page.vars['status'].get()=='手动停止')
                app.toggle_demo_fault()
                with patch('wheel_prbs_window.messagebox.askyesno',return_value=True):
                    page.start()
                wait(lambda:page.vars['status'].get()=='电机反馈故障')
                app.toggle_demo()
                wait(lambda:not app.connected and not app.demo)
                self.assertFalse(app.watch)
                self.assertIsNone(app.worker.session)
                app.show_welcome()
                wait(lambda:app.flow_logo.timer is not None)
        finally:
            app.worker.submit('close')
            app.worker.join(3)
            app.destroy()
