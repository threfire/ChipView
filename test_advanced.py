import gc
import math
from pathlib import Path
import queue
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from analysis_tools import SessionReader, SessionWriter, ThresholdTrigger, envelope, spectrum, MAX_WATCH
from backend import DebugWorker
from debug_tools import call_stack, snapshot, write_variable, threads
from symbols import SymbolTable, TypeInfo, Variable, manual_variable
from test_agent import MemoryTarget

from firmware_fixture import AXF


class AnalysisTest(unittest.TestCase):
    def test_pixel_envelope_preserves_spike_and_trough(self):
        points = [(i/10000, 100 if i == 5555 else -80 if i == 5556 else 0) for i in range(10000)]
        reduced = envelope(points, 0, 1, 100)
        self.assertIn((.5555, 100), reduced)
        self.assertIn((.5556, -80), reduced)
        self.assertLessEqual(len(reduced), 400)
        self.assertEqual(reduced, sorted(reduced))

    def test_fft_peak_amplitude_and_nonuniform_timestamps(self):
        points = []
        for i in range(2048):
            t = i/1024 + (.00003 * math.sin(i))
            points.append((t, 4 + 2*math.sin(2*math.pi*64*t)))
        result = spectrum(points)
        self.assertAlmostEqual(result['peak_hz'], 64, delta=.7)
        self.assertAlmostEqual(result['peak_amplitude'], 2, delta=.1)
        with self.assertRaises(ValueError): spectrum(points[:10])
        with self.assertRaises(ValueError): spectrum(points[:100] + [(8, 0)])

    def test_threshold_edges_and_post_time(self):
        trigger = ThresholdTrigger('v', 1, 'rising', .5)
        self.assertFalse(trigger.update(0, {'v': 0}))
        self.assertFalse(trigger.update(1, {'v': 2}))
        self.assertEqual(trigger.fired_at, 1)
        self.assertFalse(trigger.update(1.4, {}))
        self.assertTrue(trigger.update(1.5, {}))
        falling = ThresholdTrigger('v', 1, 'falling', 0)
        self.assertFalse(falling.update(0, {'v': 2}))
        self.assertTrue(falling.update(1, {'v': 0}))

    def test_fft_keeps_original_sampling_density_for_non_power_of_two_history(self):
        result = spectrum([(i/1000, math.sin(2*math.pi*450*i/1000)) for i in range(10000)])
        self.assertEqual(result['count'],8192)
        self.assertAlmostEqual(result['sample_hz'],1000,delta=.01)
        self.assertAlmostEqual(result['peak_hz'],450,delta=.2)

    def test_disk_history_is_complete_and_indexed_by_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'long.cvsession'
            writer = SessionWriter(path, {'variables': {'v': {}}})
            for i in range(210001): writer.append(100 + i*.001, {'v': i, 'nan': math.nan})
            writer.close()
            reader = SessionReader(path)
            try:
                self.assertEqual(reader.count, 210001)
                self.assertEqual(reader.begin, 0)
                self.assertAlmostEqual(reader.end, 210)
                rows = list(reader.window(10, 10.0031))
                self.assertEqual(rows[0][1]['v'], 10000)
                self.assertTrue(math.isnan(rows[0][1]['nan']))
                plan = reader.db.execute('EXPLAIN QUERY PLAN SELECT time FROM samples WHERE time>=10 AND time<=11').fetchall()
                self.assertTrue(any('sample_time' in str(row) for row in plan))
            finally: reader.close()
            with self.assertRaises(ValueError): SessionWriter(path)


class DebugTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.table = SymbolTable(AXF)

    def setUp(self):
        self.worker = DebugWorker(queue.SimpleQueue())
        self.target = MemoryTarget()
        self.target.read32 = lambda address: int.from_bytes(bytes(self.target.read_memory_block8(address, 4)), 'little')
        self.worker.session = SimpleNamespace(target=self.target, close=lambda: None)
        self.worker.target_name = 'stm32g484cetx'
        self.worker.set_symbols(self.table)
        self.worker.symbols_verified = True

    def test_pause_snapshot_returns_halted_values_and_restores_state_on_failure(self):
        node = manual_variable(0x20000000, 'float')
        self.worker.set_watch([node])
        self.target.write_memory_block8(node.address, struct.pack('<f', 3.25))
        original = self.target.read_memory_block8
        def read(address, length):
            self.assertEqual(self.target.state, 'HALTED')
            return original(address, length)
        self.target.read_memory_block8 = read
        result = snapshot(self.worker)
        self.assertEqual(result['values'][node.expression], 3.25)
        self.assertEqual(self.target.state, 'RUNNING')
        self.target.read_memory_block8 = lambda a, n: (_ for _ in ()).throw(OSError('USB'))
        with self.assertRaises(OSError): snapshot(self.worker)
        self.assertEqual(self.target.state, 'RUNNING')
        self.target.state = 'HALTED'
        self.target.read_memory_block8 = original
        self.assertFalse(snapshot(self.worker)['resumed'])
        self.assertEqual(self.target.state, 'HALTED')

    def test_typed_write_float_integer_and_bitfield(self):
        self.target.state = 'HALTED'
        node = manual_variable(0x20000000, 'float')
        write_variable(self.worker, node, '-2.5')
        self.assertEqual(struct.unpack('<f', bytes(self.target.read_memory_block8(node.address,4)))[0], -2.5)
        integer = manual_variable(0x20000004, 'int16')
        write_variable(self.worker, integer, '-100')
        self.assertEqual(integer.decode(bytes(self.target.read_memory_block8(integer.address,2))), -100)
        self.target.write_memory_block8(0x20000008, b'\xAF\xFF\xFF\xFF')
        bits = Variable('flags', 0x20000008, TypeInfo('uint32',4,'int'), 3, 4)
        write_variable(self.worker, bits, '2')
        self.assertEqual(self.target.read32(bits.address), 0xFFFFFFAF & ~0x70 | 0x20)
        with self.assertRaises(ValueError): write_variable(self.worker, integer, '40000')
        with self.assertRaises(ValueError): write_variable(self.worker, node, 'nan')
        self.target.state = 'RUNNING'
        with self.assertRaises(ValueError): write_variable(self.worker, integer, '1')

    def test_live_typed_write_keeps_cpu_running_and_rejects_non_ram(self):
        node=manual_variable(0x20000000,'float')
        self.worker.set_watch([node])
        result=write_variable(self.worker,node,'2.75',allow_running=True)
        self.assertFalse(result['cpu_halted'])
        self.assertEqual(self.target.state,'RUNNING')
        self.assertEqual(result['values'][node.expression],2.75)
        self.assertAlmostEqual(struct.unpack('<f',bytes(self.target.read_memory_block8(node.address,4)))[0],2.75)
        with self.assertRaises(ValueError):
            write_variable(self.worker,manual_variable(0x40000000,'uint32'),'1',allow_running=True)
        bits=Variable('flags',0x20000008,TypeInfo('uint32',4,'int'),3,4)
        with self.assertRaisesRegex(ValueError,'位域'):
            write_variable(self.worker,bits,'1',allow_running=True)
        self.target.state='HALTED'
        result=write_variable(self.worker,bits,'1')
        self.assertTrue(result['cpu_halted'])

    def test_worker_records_every_read_and_trigger_stops(self):
        node = manual_variable(0x20000000,'float'); self.worker.set_watch([node])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'capture.cvsession'
            self.worker.start_recording(path)
            self.worker.arm_trigger(node.expression, 1, 'rising', 0)
            self.worker.sampling = True
            self.target.write_memory_block8(node.address,struct.pack('<f',0))
            self.worker.read_variables()
            self.target.write_memory_block8(node.address,struct.pack('<f',2))
            self.worker.read_variables()
            self.assertFalse(self.worker.sampling)
            self.worker.stop_recording()
            reader = SessionReader(path)
            try:
                self.assertEqual(reader.count, 2)
                self.assertIn(node.expression, reader.metadata['variables'])
            finally: reader.close()

    def test_real_dwarf_cfi_unwinds_return_address(self):
        from elftools.dwarf.callframe import FDE
        entries = [e for e in self.table.dwarf.CFI_entries() if isinstance(e,FDE)]
        selected = None
        for entry in entries:
            for row in entry.get_decoded().table:
                cfa, rule = row['cfa'], row.get(entry.cie['return_address_register'])
                if cfa.reg == 13 and cfa.expr is None and rule and rule.type == 'OFFSET' and cfa.offset > 0:
                    selected = entry, row; break
            if selected: break
        self.assertIsNotNone(selected)
        entry, row = selected
        pc, sp = row['pc'], 0x20001000
        saved = sp + row['cfa'].offset + row[entry.cie['return_address_register']].arg
        caller = entry['initial_location']
        self.target.write_memory_block8(saved, struct.pack('<I', caller | 1))
        registers = [0]*16; registers[13],registers[14],registers[15]=sp,0,pc
        self.target.read_core_registers_raw = lambda names: registers
        self.target.state='HALTED'
        result=call_stack(self.worker, max_frames=3)
        self.assertGreaterEqual(len(result['frames']),2)
        self.assertEqual(int(result['frames'][1]['pc'],0),caller & ~1)
        self.assertEqual(int(result['frames'][1]['sp'],0),sp+row['cfa'].offset)
        self.assertNotEqual(result['frames'][0]['function'],'未知函数')

    def test_freertos_provider_reads_task_list_twice_while_halted(self):
        import pyocd.rtos.freertos as f
        from pyocd.debug.elf.elf import ELFBinaryFile
        table=self.table
        section=table.elf.get_section_by_name('.symtab')
        symbols={s.name:int(s['st_value']) for s in section.iter_symbols()}
        memory={}
        def put(address,value): memory[address]=value
        current=0x20010000; node=0x20011000
        put(symbols['xSchedulerRunning'],1)
        put(symbols['uxCurrentNumberOfTasks'],1)
        put(symbols['pxCurrentTCB'],current)
        put(symbols['uxTopReadyPriority'],0)
        ready=symbols['pxReadyTasksLists']
        put(ready,1); put(ready+f.LIST_INDEX_OFFSET,node)
        put(node+f.LIST_NODE_OBJECT_OFFSET,current);put(node+f.LIST_NODE_NEXT_OFFSET,node)
        put(current+f.THREAD_PRIORITY_OFFSET,3)
        put(current+f.THREAD_STACK_POINTER_OFFSET,0x20012000)
        name_address=current+f.THREAD_NAME_OFFSET
        context=SimpleNamespace(read32=lambda address:memory.get(address,0),read_core_register=lambda name:0,
                                read8=lambda address: (b'worker\0'[address-name_address] if 0<=address-name_address<7 else 0),
                                read_memory_block8=lambda address,size:[(b'worker\0'[a-name_address] if 0<=a-name_address<7 else 0) for a in range(address,address+size)])
        core=SimpleNamespace(elf=ELFBinaryFile(str(AXF)),session=SimpleNamespace(subscribe=lambda *a:None),
                             get_target_context=lambda:context,run_token=1,has_fpu=False,supported_security_states=())
        self.addCleanup(core.elf.close)
        context.core = core
        self.target.selected_core=core;self.target.state='HALTED'
        first=threads(self.worker); second=threads(self.worker)
        self.assertEqual(first['tasks'][0]['name'],'worker')
        self.assertEqual(first['tasks'][0]['sp'],'0x20012000')
        self.assertTrue(first['tasks'][0]['current'])
        self.assertEqual(first,second)


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        from chip_view import ChipView
        with patch.object(ChipView,'refresh_probes'):
            self.app=ChipView(enable_agent=False)
        self.app.update_idletasks()

    def open_monitor(self):
        self.app.show_workspace('monitor')
        self.app.update()
        self.assertTrue(self.app.canvas.winfo_ismapped())

    def tearDown(self):
        self.app.worker.submit('close');self.app.worker.join(3)
        self.app.destroy();del self.app;gc.collect()

    def test_axis_modes_pan_box_and_cursor_measurement(self):
        from advanced_plot import press,motion,release
        self.open_monitor()
        app=self.app
        nodes=[manual_variable(0x20000000+i*4,'float') for i in range(2)]
        app._add_watch(nodes);app._set_wave_visible(True,nodes)
        app._accept_samples([(i, {n.expression: i*(j+1) for j,n in enumerate(nodes)},8,.001) for i in range(20)])
        app.draw_wave();canvas=app.canvas
        geometry=canvas._plot_geometry
        left,top,right,bottom,start,end,limits=geometry
        event=lambda x,y:SimpleNamespace(widget=canvas,x=x,y=y)
        press(app,event(left+50,top+50));motion(app,event(left+80,top+50));release(app,event(left+80,top+50))
        self.assertLess(app.plot_end,end)
        app.live_plot();app.plot_mode.set('框选');app.draw_wave()
        press(app,event(left+40,top+30));motion(app,event(left+140,bottom-30));release(app,event(left+140,bottom-30))
        self.assertEqual(app.axis_mode.get(),'固定纵轴')
        self.assertLess(app._wave_seconds(),10)
        app.live_plot();app.plot_mode.set('游标A');app.draw_wave()
        left,top,right,bottom,*_=canvas._plot_geometry
        press(app,event(left+50,top+30));app.plot_mode.set('游标B');press(app,event(left+150,top+30))
        self.assertIn('Δt=',app.plot_measure_var.get())
        self.assertIn('Δ=',app.plot_measure_var.get())
        app.axis_mode.set('独立纵轴');app.draw_wave()
        self.assertEqual(len(canvas.find_withtag('wave')),1)

    def test_mousewheel_scales_axis_under_pointer_and_anchors_at_cursor(self):
        from advanced_plot import zoom
        self.open_monitor()
        app=self.app
        nodes=[manual_variable(0x20000000+i*4,'float') for i in range(2)]
        app._add_watch(nodes);app._set_wave_visible(True,nodes)
        app._accept_samples([(i*.01,{n.expression:(i-50)*(j+1) for j,n in enumerate(nodes)},8,.001)
                             for i in range(101)])
        app.draw_wave();canvas=app.canvas
        left,top,right,bottom,start,end,common=canvas._plot_geometry
        event=lambda x,y:SimpleNamespace(widget=canvas,x=x,y=y,delta=120)
        app.seconds_var.set('10');app.axis_mode.set('自动纵轴');app.draw_wave()
        left,top,right,bottom,start,end,common=canvas._plot_geometry
        x=(left+right)//2
        fraction=(x-left)/(right-left)
        zoom(app,event(x,bottom+8))
        self.assertAlmostEqual(app._wave_seconds(),8)
        self.assertEqual(app.axis_mode.get(),'自动纵轴')
        self.assertAlmostEqual(app.plot_end,end-(end-start)*.2*(1-fraction))
        app.live_plot();app.seconds_var.set('10');app.draw_wave()
        left,top,right,bottom,start,end,common=canvas._plot_geometry
        zoom(app,event(left-10,(top+bottom)//2))
        self.assertEqual(app._wave_seconds(),10)
        self.assertEqual(app.axis_mode.get(),'固定纵轴')
        self.assertAlmostEqual(float(app.axis_high.get())-float(app.axis_low.get()),(common[1]-common[0])*.8,places=5)
        app.live_plot();app.seconds_var.set('10');app.axis_mode.set('独立纵轴');app.draw_wave()
        left,top,right,bottom,start,end,common=canvas._plot_geometry
        original=dict(canvas._plot_ranges)
        zoom(app,event(left-10,(top+bottom)//2))
        self.assertAlmostEqual(app.axis_ranges[nodes[0].expression][1]-app.axis_ranges[nodes[0].expression][0],
                               (original[nodes[0].expression][1]-original[nodes[0].expression][0])*.8)
        self.assertNotIn(nodes[1].expression,app.axis_ranges)
        self.assertEqual(app._wave_seconds(),10)
        app.axis_ranges.clear();app.draw_wave();left,top,right,bottom,*_=canvas._plot_geometry
        zoom(app,event((left+right)//2,(top+bottom)//2))
        self.assertAlmostEqual(app._wave_seconds(),8)
        self.assertEqual(set(app.axis_ranges),{node.expression for node in nodes})
        self.assertEqual(len(canvas._plot_series_points),2)

    def test_replay_does_not_replace_live_probe_watch(self):
        self.open_monitor()
        app=self.app
        node=manual_variable(0x20000000,'float');app._add_watch([node])
        app.worker.call(lambda:None)
        original=list(app.worker.variables)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'a.cvsession'
            writer=SessionWriter(path)
            for i in range(30):writer.append(i*.1,{'replay_signal':i})
            writer.close()
            try:
                with patch.object(app.worker,'submit') as submit:
                    app.load_replay(path)
                    submit.assert_not_called()
                self.assertIsNotNone(app.replay_reader)
                app._set_wave_visible(True,app.watch)
                app.draw_wave()
                self.assertTrue(app.canvas.find_withtag('wave'))
                self.assertEqual(app.worker.variables,original)
            finally:
                app.close_replay()
            self.assertEqual(app.watch,[node])
        app.show_debug();self.assertEqual(app.active_panel,'debug')

    def test_more_than_32_members_and_peak_survives_rendering(self):
        self.open_monitor()
        app=self.app
        nodes=[manual_variable(0x20000000+i*4,'float') for i in range(100)]
        app._add_watch(nodes);self.assertEqual(len(app.watch),100)
        app._set_wave_visible(True,[nodes[0]])
        app._accept_samples([(i/10000,{nodes[0].expression:100 if i==5555 else 0},4,.001) for i in range(10000)])
        app.draw_wave()
        self.assertEqual(app.canvas._plot_series_points[nodes[0].expression],10000)
        self.assertTrue(app.canvas._plot_image)
        self.assertEqual(len(app.canvas.find_withtag('wave')),1)

    def test_trigger_input_validation_keeps_sampling_stopped(self):
        app=self.app
        app.connected=True
        node=manual_variable(0x20000000,'float');app._add_watch([node])
        with patch.object(app.worker,'submit') as submit:
            app.trigger_expression.set('missing')
            app.arm_plot_trigger();submit.assert_not_called()
            app.trigger_expression.set(node.expression);app.trigger_level.set('nan')
            app.arm_plot_trigger();submit.assert_not_called()
            app.trigger_level.set('2');app.trigger_post.set('.5')
            app.arm_plot_trigger()
            self.assertEqual(submit.call_args_list[0].args,('arm_trigger',node.expression,2.0,'rising',.5))
            self.assertEqual(submit.call_args_list[1].args,('start_sampling',100.0))

    def test_double_click_value_cell_opens_inline_editor_and_commits_running_write(self):
        self.open_monitor()
        app=self.app
        node=manual_variable(0x20000000,'float')
        app._add_watch([node])
        app.watch_tree.set(node.expression,'value','1.25')
        app.update_idletasks()
        x,y,width,height=app.watch_tree.bbox(node.expression,'value')
        event=SimpleNamespace(x=x+10,y=y+height//2)
        with patch.object(app.worker,'submit') as submit:
            self.assertEqual(app._toggle_wave(event),'break')
            entry=app._inline_watch_entry
            self.assertEqual(entry.get(),'1.25')
            self.assertTrue(any('Return' in sequence for sequence in entry.bind()))
            entry.delete(0,'end');entry.insert(0,'2.5')
            self.assertEqual(app._commit_inline_watch_edit(),'break')
            submit.assert_called_once_with('debug_action','write_ui',node,'2.5')
        self.assertIsNone(app._inline_watch_entry)
        self.assertNotIn(node.expression,app.wave_colors)

    def test_double_click_non_value_cell_keeps_wave_toggle(self):
        self.open_monitor()
        app=self.app
        node=manual_variable(0x20000000,'float')
        app._add_watch([node]);app.update_idletasks()
        x,y,width,height=app.watch_tree.bbox(node.expression,'address')
        event=SimpleNamespace(x=x+8,y=y+height//2)
        with patch.object(app,'edit_watch_value') as edit:
            self.assertEqual(app._toggle_wave(event),'break')
            edit.assert_not_called()
        self.assertIn(node.expression,app.wave_colors)


if __name__=='__main__':unittest.main()
