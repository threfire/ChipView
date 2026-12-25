import os
from pathlib import Path
import tempfile
from time import monotonic, sleep
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from project import scan_project, target_name

def keil_file(root, name, device, output='Objects'):
    project = ET.Element('Project')
    target = ET.SubElement(ET.SubElement(project, 'Targets'), 'Target')
    ET.SubElement(target, 'TargetName').text = name
    common = ET.SubElement(ET.SubElement(target, 'TargetOption'), 'TargetCommonOption')
    for key, value in [('Device', device), ('OutputDirectory', output + '\\'), ('OutputName', name)]:
        ET.SubElement(common, key).text = value
    path = root / f'{name}.uvprojx'
    ET.ElementTree(project).write(path, encoding='utf-8', xml_declaration=True)
    return path


class ProjectTest(unittest.TestCase):
    def test_complete_device_names_match_debug_targets(self):
        for device, expected in [('STM32G484CET6', 'stm32g484cetx'), ('STM32F103C8T6', 'stm32f103c8'),
                                  ('STM32F103RET6', 'stm32f103re'), ('STM32F407ZGTx', 'stm32f407zg'),
                                  ('STM32H723VGTx', 'stm32h723xx'), ('STM32H743IIT6', 'stm32h743xx')]:
            self.assertEqual(target_name(device), expected)
        self.assertEqual(target_name('unknown'), '')

    def test_real_keil_project_selects_exact_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = keil_file(root, 'Odom', 'STM32G484CET6', 'Objects')
            output = root / 'Objects'
            output.mkdir()
            for name in ('Odom.axf', 'Odom.hex'):
                (output / name).write_bytes(b'fixture')
            target = scan_project(root)[0]
            self.assertEqual(target.target, 'stm32g484cetx')
            self.assertEqual(target.source.resolve(), project.resolve())
            self.assertEqual(target.symbols[0].resolve(), (output / 'Odom.axf').resolve())
            self.assertEqual(target.firmware[0].resolve(), (output / 'Odom.hex').resolve())

    def test_keil_targets_keep_separate_artifacts_and_allow_missing_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keil_file(root, 'First', 'STM32F103C8T6', 'first')
            keil_file(root, 'Second', 'STM32F407VGT6', 'second')
            (root / 'first').mkdir()
            for name in ('First.axf', 'First.hex', 'Other.hex'):
                (root / 'first' / name).write_bytes(b'firmware')
            first, second = scan_project(root)
            self.assertEqual(first.firmware[0].name, 'First.hex')
            self.assertEqual(first.symbols[0].name, 'First.axf')
            self.assertEqual(first.build_target, 'First')
            self.assertEqual(second.symbols, [])
            self.assertEqual(second.firmware, [])

    def test_cmake_preset_is_added_alongside_keil_with_isolated_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keil_file(root, 'Board', 'STM32H723VGT6')
            cmake_dir = root / 'build-gcc'
            cmake_dir.mkdir()
            (root / 'CMakeLists.txt').write_text('project(Board LANGUAGES C ASM)\n', encoding='utf-8')
            (root / 'CMakePresets.json').write_text('''{
                "version": 3,
                "configurePresets": [{"name": "gcc", "generator": "Ninja", "binaryDir": "${sourceDir}/build-gcc"}],
                "buildPresets": [{"name": "gcc", "configurePreset": "gcc"}]
            }''', encoding='utf-8')
            for extension in ('.elf', '.hex', '.bin'):
                (cmake_dir / f'Board{extension}').write_bytes(b'cmake')
            (root / 'Objects').mkdir()
            for extension in ('.axf', '.hex'):
                (root / 'Objects' / f'Board{extension}').write_bytes(b'keil')

            targets = scan_project(root)
            self.assertEqual([target.build_system for target in targets], ['cmake', 'keil'])
            cmake_target = targets[0]
            self.assertEqual(cmake_target.build_preset, 'gcc')
            self.assertEqual(cmake_target.build_target, 'Board')
            self.assertEqual(cmake_target.build_directory.resolve(), cmake_dir.resolve())
            self.assertEqual(cmake_target.configure_preset, 'gcc')
            self.assertEqual(cmake_target.target, 'stm32h723xx')
            self.assertEqual([path.resolve() for path in cmake_target.symbols], [(cmake_dir / 'Board.elf').resolve()])
            self.assertEqual({path.parent.resolve() for path in cmake_target.firmware}, {cmake_dir.resolve()})
            for output in (root / 'Objects').iterdir():
                output.unlink()
            cmake, keil = scan_project(root)
            self.assertEqual((keil.symbols, keil.firmware), ([], []))
            self.assertEqual([path.resolve() for path in cmake.symbols], [(cmake_dir / 'Board.elf').resolve()])

    def test_cmake_build_command_and_runner_use_project_directory(self):
        from cmake_build import build_command, run_build
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            command = build_command(r'C:\Program Files\CMake\bin\cmake.exe', 'gcc')
            self.assertEqual(command, [r'C:\Program Files\CMake\bin\cmake.exe', '--build',
                                       '--preset', 'gcc', '--parallel'])
            with patch('cmake_build.subprocess.run', return_value=SimpleNamespace(
                    returncode=0, stdout='[1/2] 编译完成\r\n'.encode('utf-8'), stderr=b'')) as run:
                code, output = run_build(command, root)
            self.assertEqual((code, output), (0, '[1/2] 编译完成'))
            self.assertEqual(run.call_args.args, (command,))
            self.assertEqual(run.call_args.kwargs['cwd'], str(root))

    def test_cmake_is_found_from_configured_build_cache(self):
        from cmake_build import find_cmake
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cmake = root / 'cmake.exe'
            cmake.touch()
            (root / 'CMakeCache.txt').write_text(f'CMAKE_COMMAND:INTERNAL={cmake}\n', encoding='utf-8')
            with patch('cmake_build.shutil.which', return_value=''):
                self.assertEqual(find_cmake(root), str(cmake.resolve()))

    def test_mdk5_build_command_keeps_paths_as_arguments(self):
        from mdk5_build import build_command
        command = build_command(r'C:\Keil Suite\UV4.exe', r'C:\Firmware Project\Board.uvprojx',
                                'Release Target', r'C:\Firmware Project\build.log')
        self.assertEqual(command, [r'C:\Keil Suite\UV4.exe', '-b', r'C:\Firmware Project\Board.uvprojx',
                                  '-t', 'Release Target', '-o', r'C:\Firmware Project\build.log', '-j0'])

    def test_mdk5_exit_codes_distinguish_warnings_from_errors(self):
        from mdk5_build import build_status
        self.assertEqual(build_status(0), 'success')
        self.assertEqual(build_status(1), 'warning')
        for code in (2, 3, 11, 12, -1):
            with self.subTest(code=code):
                self.assertEqual(build_status(code), 'error')

    def test_mdk5_runner_decodes_log_and_does_not_reuse_stale_output(self):
        from mdk5_build import run_build
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / '.chipview-build.log'
            log.write_bytes(b'obsolete output')
            command = ['UV4.exe', '-b', 'Example.uvprojx', '-j0']
            def compile_fixture(*args, **kwargs):
                self.assertFalse(log.exists())
                log.write_bytes('编译完成，只有警告\r\n'.encode('gbk'))
                return SimpleNamespace(returncode=1, stdout='后台进程\n'.encode('utf-8-sig'),
                                       stderr='编译器输出\n'.encode('utf-16'))
            with patch('mdk5_build.locale.getpreferredencoding', return_value='cp936'), \
                 patch('mdk5_build.subprocess.run', side_effect=compile_fixture) as run:
                result, output = run_build(command, root, log)
            run.assert_called_once()
            self.assertEqual(run.call_args.args, (command,))
            self.assertEqual(run.call_args.kwargs['cwd'], str(root))
            self.assertEqual(result, 1)
            self.assertEqual(output, '编译完成，只有警告\n后台进程\n编译器输出')

    def test_cube_ioc_and_generic_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'board.ioc').write_text('Mcu.Name=STM32H723VGT6\n', encoding='utf-8')
            (root / 'Debug').mkdir()
            (root / 'Debug/app.elf').write_bytes(b'elf')
            (root / 'Debug/app.hex').write_bytes(b'hex')
            (root / 'Debug/other.hex').write_bytes(b'other')
            result = scan_project(root)[0]
            self.assertEqual(result.target, 'stm32h723xx')
            self.assertEqual(result.firmware[0].name, 'app.hex')
            (root / 'board.ioc').unlink()
            self.assertEqual(scan_project(root)[0].target, '')


class ExplorerUiTest(unittest.TestCase):
    def test_project_application_loads_target_and_outputs_and_tree_is_lazy(self):
        from chip_view import ChipView
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keil_file(root, 'Odom', 'STM32G484CET6', 'OdomObjects')
            keil_file(root, 'Spare', 'STM32F103C8T6', 'SpareObjects')
            output = root / 'OdomObjects'
            output.mkdir()
            for name in ('Odom.axf', 'Odom.hex'):
                (output / name).write_bytes(b'fixture')
            app = ChipView(enable_agent=False)
            app.withdraw()
            try:
                loaded = SimpleNamespace(path=str(output / 'Odom.axf'), variables={})
                app._apply_project(root, scan_project(root), loaded_symbols=loaded)
                self.assertEqual(app.target_var.get(), 'stm32g484cetx')
                self.assertEqual(Path(app.firmware_var.get()).resolve(), (output / 'Odom.hex').resolve())
                self.assertEqual(Path(app.elf_var.get()).resolve(), (output / 'Odom.axf').resolve())
                self.assertIsNotNone(app.symbols)
                folder_node = next(item for item, path in app._project_paths.items()
                                   if path.name == 'Odom.uvprojx')
                self.assertTrue(app._project_paths[folder_node].is_file())
                app.project_combo.current(1)
                app._select_project_target()
                self.assertEqual(app.target_var.get(), app.project_targets[1].target)
                self.assertIsNone(app.symbols)
                self.assertEqual(app.elf_var.get(), '')
            finally:
                app.worker.submit('close'); app.worker.join(3); app.destroy()

    def test_icons_exist_panels_have_no_close_button_and_toggle(self):
        from chip_view import ChipView
        app = ChipView(enable_agent=False)
        app.withdraw()
        try:
            self.assertEqual(next(iter(app.sidebar_buttons)), '资源管理器')
            self.assertTrue(all(button.cget('image') for button in app.sidebar_buttons.values()))
            self.assertTrue(app.settings_button.cget('image'))
            def labels(widget):
                result = []
                for child in widget.winfo_children():
                    if 'text' in child.keys():
                        result.append(str(child.cget('text')))
                    result.extend(labels(child))
                return result
            self.assertTrue(all('×' not in labels(panel) for panel in app.config_panels.values()))
            app.sidebar_buttons['资源管理器'].invoke()
            self.assertEqual(app.active_panel, 'explorer')
            app.sidebar_buttons['资源管理器'].invoke()
            self.assertIsNone(app.active_panel)
        finally:
            app.worker.submit('close'); app.worker.join(3); app.destroy()


class EditorUiTest(unittest.TestCase):
    def make_app(self):
        from chip_view import ChipView
        with patch.object(ChipView, 'refresh_probes'):
            app = ChipView(enable_agent=False)
        def close():
            app.worker.submit('close')
            app.worker.join(3)
            app.destroy()
        self.addCleanup(close)
        return app

    def open_source(self, app, directory, name):
        path = (Path(directory) / name).resolve()
        path.write_bytes(b'int value = 6;\r\n')
        app._open_editor_path(path)
        app.update()
        return path, ('editor', str(path)), app._editor_documents[path]['text']

    def test_flash_replaces_stale_symbols_and_ignores_old_verification_response(self):
        app = self.make_app()
        root = Path('D:/Firmware Project')
        old_table = SimpleNamespace(path=str(root / 'MDK-ARM/Board.axf'), variables={})
        gcc_path = root / 'build-gcc/Board.elf'
        new_table = SimpleNamespace(path=str(gcc_path), variables={})
        app._apply_symbol_table(old_table, sync_worker=False)
        app.connected = True
        app.events.put(('agent_flash_start', None))
        app.events.put(('flash_symbols', (gcc_path, new_table, '', True)))
        app.events.put(('flash_done', '烧录成功'))
        app.events.put(('firmware_check_result', (old_table, Path(old_table.path), False, '旧请求')))
        app._poll_once()
        self.assertIs(app.symbols, new_table)
        self.assertIs(app.symbols_match, True)
        self.assertEqual(app.elf_var.get(), str(gcc_path))
        self.assertIn('已同步符号 Board.elf', app.status_var.get())
        with patch.object(app.worker, 'submit') as submit:
            app.check_symbols()
            self.assertEqual(submit.call_args.args, ('check_symbols', str(gcc_path), True))

    def test_disconnected_watch_values_are_cleared_and_old_samples_are_ignored(self):
        from symbols import manual_variable

        app = self.make_app()
        app.connected = True
        node = manual_variable(0x24000000, 'uint32')
        app._add_watch([node], sync_worker=False)
        app.events.put(('samples', [(1.0, {node.expression: 0}, 4, .001)]))
        app._poll_once()
        self.assertEqual(app.watch_tree.set(node.expression, 'value'), '0')

        app.events.put(('disconnected', None))
        app.events.put(('samples', [(1.1, {node.expression: 42}, 4, .001)]))
        app._poll_once()
        self.assertEqual(app.watch_tree.set(node.expression, 'value'), '—')
        self.assertFalse(app.last_values)

        with patch.object(app.worker, 'submit') as submit:
            app.read_once()
            submit.assert_not_called()
        self.assertIn('请先连接探针', app.status_var.get())

    def test_single_connect_request_shows_pending_until_final_result(self):
        app = self.make_app()
        app.probes = {'test probe': 'test-id'}
        app.probe_var.set('test probe')
        app.clock_var.set('1000')
        with patch.object(app.worker, 'submit') as submit:
            app.connect_probe()
            app.connect_probe()
            submit.assert_called_once()
            self.assertEqual(submit.call_args.args[:2], ('request_connect', 'test-id'))
        app.events.put(('disconnected', None))
        app.events.put(('error', '连接已断开：旧探针会话'))
        app._poll_once()
        self.assertEqual(app.connection_var.get(), '正在连接…')
        app.events.put(('connected', {'target': 'stm32h723xx', 'frequency': 1000000, 'uid': 'test-id',
                                      'flash_label': 'Flash 1024KB', 'state': 'RUNNING'}))
        app._poll_once()
        self.assertTrue(app.connected)
        self.assertFalse(app._probe_connect_pending)

    def test_agent_symbol_snapshot_is_shared_with_firmware_check(self):
        app = self.make_app()
        path = Path('Board.elf').resolve()
        table = SimpleNamespace(path=str(path), variables={})
        app.events.put(('agent_symbols', table))
        app.events.put(('firmware_check_result', (table, path, True, '')))
        app._poll_once()
        self.assertIs(app.symbols, table)
        self.assertTrue(app.symbols_match)

    def test_symbol_search_finds_structure_by_name_type_alias_and_member(self):
        from symbols import Member, SymbolTable, TypeInfo, Variable

        app = self.make_app()
        table = SymbolTable.__new__(SymbolTable)
        table.path = str(Path('Board.elf').resolve())
        word = TypeInfo('unsigned int', 4, 'int')
        payload = TypeInfo('SampleRecord', 4, 'struct', members=[Member('sample_count', 0, word)],
                           aliases=('sample_record_t',))
        array = TypeInfo('SampleRecord[3]', 12, 'array', element=payload, count=3)
        table.variables = {'buffer': Variable('buffer', 0x20000000, array),
                           'unrelated': Variable('unrelated', 0x20000010, word)}
        app._apply_symbol_table(table, sync_worker=False)
        for query in ('buffer', 'samplerecord', 'SAMPLE_RECORD_T', 'sample_count'):
            with self.subTest(query=query):
                app.filter_var.set(query)
                app.filter_symbols()
                items = app.symbol_tree.get_children()
                self.assertEqual([app.symbol_tree.item(item, 'text') for item in items], ['buffer'])
                app.symbol_tree.focus(items[0])
                app._expand_symbol()
                first = app.symbol_tree.get_children(items[0])[0]
                self.assertEqual(app.nodes[first].address, 0x20000000)

    def test_editor_undo_dirty_marker_and_save(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, key, editor = self.open_source(app, directory, 'a.c')
            with self.assertRaises(tk.TclError):
                editor.edit_undo()
            self.assertEqual(editor.get('1.0', 'end-1c'), 'int value = 6;\n')
            editor.replace('1.12', '1.13', '7')
            app.update()
            self.assertEqual(app.workspace_tab_buttons[key].winfo_children()[0].cget('text'), 'a.c *')
            editor.focus_force()
            editor.event_generate('<Control-s>')
            app.update()
            self.assertEqual(path.read_bytes(), b'int value = 7;\r\n')
            self.assertEqual(app.workspace_tab_buttons[key].winfo_children()[0].cget('text'), 'a.c')

    def test_close_background_tab_cancel_save_failure_save_and_discard(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            first, first_key, _ = self.open_source(app, directory, 'a.c')
            second, second_key, editor = self.open_source(app, directory, 'b.c')
            editor.insert('1.0', '// draft\n')
            app.update()
            app._select_workspace_tab(first_key)
            app._refresh_editor_view(first)
            status = app.editor_status_var.get()
            app._refresh_editor_view(second)
            self.assertEqual(app.editor_status_var.get(), status)
            with patch('chip_view.messagebox.askyesnocancel', return_value=None) as prompt:
                app.close_workspace_tab(second_key)
            prompt.assert_called_once()
            self.assertEqual(app.active_workspace_tab, first_key)
            self.assertIn(second, app._editor_documents)
            with patch('chip_view.messagebox.askyesnocancel', return_value=True):
                with patch.object(Path, 'write_bytes', side_effect=PermissionError('locked')):
                    app.close_workspace_tab(second_key)
                self.assertIn(second, app._editor_documents)
                self.assertTrue(app._editor_documents[second]['dirty'])
                self.assertEqual(second.read_bytes(), b'int value = 6;\r\n')
                app.close_workspace_tab(second_key)
            self.assertEqual(second.read_bytes(), b'// draft\r\nint value = 6;\r\n')
            self.assertNotIn(second_key, app.workspace_tab_buttons)
            self.assertEqual(app.active_workspace_tab, first_key)
            third, third_key, editor = self.open_source(app, directory, 'c.c')
            editor.insert('1.0', '// discard\n')
            app.update()
            with patch('chip_view.messagebox.askyesnocancel', return_value=False):
                app.close_workspace_tab(third_key)
            self.assertNotIn(third_key, app.workspace_tab_buttons)
            self.assertEqual(third.read_bytes(), b'int value = 6;\r\n')
            self.assertEqual(app.active_workspace_tab, first_key)

    def test_monitor_shortcuts_and_welcome_remap_without_resizing(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, key, editor = self.open_source(app, directory, 'a.c')
            editor.insert('1.0', '// draft\n')
            app.update()
            app.show_workspace('monitor')
            app.focus_force()
            app.event_generate('<Control-s>')
            self.assertEqual(path.read_bytes(), b'int value = 6;\r\n')
            app.event_generate('<Control-w>')
            app.update()
            self.assertEqual(app.active_workspace_tab, key)
            self.assertTrue(editor.winfo_viewable())
            with patch('chip_view.messagebox.askyesnocancel', return_value=False):
                app.close_workspace_tab(key)
            for workspace in (None, 'monitor', 'memory'):
                with self.subTest(workspace=workspace):
                    if workspace:
                        app.show_workspace(workspace)
                        app.update()
                        self.assertFalse(app.welcome_page.winfo_viewable())
                        app.close_workspace_tab(workspace)
                    app.update()
                    self.assertTrue(app.welcome_page.winfo_viewable())
                    self.assertGreater(app.welcome_page.winfo_width(), 300)
                    self.assertTrue(app.welcome_page.winfo_children()[0].winfo_viewable())
                    self.assertFalse(app.workspace_tabs.winfo_ismapped())

    def test_compile_saves_before_launch_and_stops_on_save_failure(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            first, _, first_editor = self.open_source(app, directory, 'a.c')
            second, _, second_editor = self.open_source(app, directory, 'b.h')
            first_editor.insert('1.0', '// a\n')
            second_editor.insert('1.0', '// b\n')
            app.update()
            project, uv4 = root / 'sample.uvprojx', root / 'UV4.exe'
            project.touch()
            uv4.touch()
            app.project_root = root
            app.uv4_var.set(str(uv4))
            target = SimpleNamespace(source=project, build_target='sample', name='sample')
            def compiler(*args, **kwargs):
                self.assertEqual(first.read_bytes(), b'// a\r\nint value = 6;\r\n')
                self.assertEqual(second.read_bytes(), b'// b\r\nint value = 6;\r\n')
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            with patch.object(app, '_project_target', return_value=target), \
                 patch('mdk5_build.subprocess.run', side_effect=compiler) as run, \
                 patch('chip_view.threading.Thread', side_effect=lambda **kwargs: SimpleNamespace(start=kwargs['target'])):
                with patch.object(Path, 'write_bytes', side_effect=PermissionError('locked')):
                    app.build_mdk5()
                    run.assert_not_called()
                    self.assertFalse(app._build_running)
                app.build_mdk5()
                run.assert_called_once()
                app._poll_once()
                self.assertIn('exit 0', app.build_output.get('1.0', 'end'))

    def test_compile_opens_output_and_distinguishes_warnings_from_failures(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project, uv4 = root / 'sample.uvprojx', root / 'UV4.exe'
            project.touch()
            uv4.touch()
            app.uv4_var.set(f'"{uv4}"')
            target = SimpleNamespace(source=project, build_target='Debug build', name='sample')
            with patch.object(app, '_project_target', return_value=target), \
                 patch('chip_view.run_mdk_build') as compiler, \
                 patch('chip_view.threading.Thread', side_effect=lambda **kwargs: SimpleNamespace(start=kwargs['target'])):
                for exit_code, message in ((1, '编译完成（有警告）'), (2, '编译失败')):
                    with self.subTest(exit_code=exit_code):
                        compiler.return_value = (exit_code, '工具链诊断文本')
                        app.build_mdk5()
                        app._poll_once()
                        self.assertFalse(app._build_running)
                        self.assertTrue(app.right_sidebar_visible)
                        self.assertEqual(app.right_mode.get(), 'compile')
                        self.assertIn(message, app.status_var.get())
                        output = app.build_output.get('1.0', 'end')
                        self.assertIn('工具链诊断文本', output)
                        self.assertIn(f'exit {exit_code}', output)
                        self.assertIn('"Debug build"', output)

    def test_compile_routes_cmake_target_to_cmake_preset(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            cmake_file = root / 'CMakeLists.txt'
            cmake_file.touch()
            target = SimpleNamespace(source=cmake_file, build_system='cmake', build_preset='gcc',
                                     build_target='Board', name='Board / CMake gcc')
            with patch.object(app, '_project_target', return_value=target), \
                 patch('chip_view.find_cmake', return_value='cmake'), \
                 patch('chip_view.run_cmake_build', return_value=(0, 'Build finished')) as compiler, \
                 patch('chip_view.threading.Thread', side_effect=lambda **kwargs: SimpleNamespace(start=kwargs['target'])):
                app.project_root = root
                app._sync_build_tool_ui(target)
                app.build_mdk5()
                compiler.assert_called_once_with(['cmake', '--build', '--preset', 'gcc', '--parallel'], root)
                app._poll_once()
                self.assertIn('CMake / GCC', app.build_output.get('1.0', 'end'))
                self.assertIn('Build finished', app.build_output.get('1.0', 'end'))
                self.assertEqual(app.cmake_preset_var.get(), 'gcc')

    def test_cmake_first_build_configures_and_updates_artifact_choices(self):
        from project import ProjectTarget
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            build_dir = root / 'build-gcc'
            cmake_file = root / 'CMakeLists.txt'
            cmake_file.touch()
            target = ProjectTarget('Board / CMake gcc', source=cmake_file, build_target='Board',
                                   build_system='cmake', build_preset='gcc', build_directory=build_dir,
                                   configure_preset='arm-config')
            keil = ProjectTarget('Board / Keil', source=keil_file(root, 'Board', 'STM32H723VGT6'))
            app._apply_project(root, [keil, target], sync_worker=False)
            app.compile_target_combo.current(1)
            app.compile_target_combo.event_generate('<<ComboboxSelected>>')
            self.assertIs(app._project_target(), target)
            self.assertEqual(app.cmake_preset_var.get(), 'gcc')

            def compile_fixture(command, cwd):
                if '--build' in command:
                    self.assertTrue((build_dir / 'CMakeCache.txt').exists())
                    (build_dir / 'Board.elf').touch()
                    (build_dir / 'Board.hex').touch()
                    return 0, 'Build finished'
                build_dir.mkdir()
                (build_dir / 'CMakeCache.txt').touch()
                return 0, 'Configure finished'

            with patch('chip_view.find_cmake', return_value='cmake'), \
                 patch('chip_view.run_cmake_build', return_value=(1, 'Configure failed')) as compiler, \
                 patch('chip_view.threading.Thread', side_effect=lambda **kwargs: SimpleNamespace(start=kwargs['target'])):
                app.build_mdk5()
                app._poll_once()
                compiler.assert_called_once_with(['cmake', '--preset', 'arm-config'], root)
                self.assertIn('编译失败', app.status_var.get())
                self.assertEqual(app.firmware_var.get(), '')
                compiler.reset_mock()
                compiler.side_effect = compile_fixture
                app.build_mdk5()
                app._poll_once()
                self.assertEqual([call.args[0] for call in compiler.call_args_list], [
                    ['cmake', '--preset', 'arm-config'], ['cmake', '--build', '--preset', 'gcc', '--parallel']])
                self.assertEqual([path.resolve() for path in target.symbols], [(build_dir / 'Board.elf').resolve()])
                self.assertEqual(Path(app.firmware_var.get()).resolve(), (build_dir / 'Board.hex').resolve())
                self.assertIn('Configure finished', app.build_output.get('1.0', 'end'))
                self.assertIn('Build finished', app.build_output.get('1.0', 'end'))

    def test_external_reload_preserves_view_and_new_disk_format(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path = (Path(directory) / 'external.c').resolve()
            source = '\n'.join(f'int value_{i:03d}; // ' + 'x' * 320 for i in range(120))
            path.write_bytes(source.encode('utf-8'))
            app._open_editor_path(path)
            app.update()
            document = app._editor_documents[path]
            editor = document['text']
            editor.mark_set('insert', '45.7')
            editor.yview('35.0')
            editor.xview_moveto(.3)
            app.update_idletasks()
            top_line = editor.index('@0,0').split('.')[0]
            left = editor.xview()[0]
            self.assertGreater(int(top_line), 1)
            self.assertGreater(left, 0)

            external = source.replace('value_100', 'value_ABC') + '\n'
            new_bytes = external.replace('\n', '\r\n').encode('utf-8-sig')
            path.write_bytes(new_bytes)
            app._check_editor_disk_changes()
            app.update()

            self.assertEqual(editor.get('1.0', 'end-1c'), external)
            self.assertEqual(editor.index('insert'), '45.7')
            self.assertEqual(editor.index('@0,0').split('.')[0], top_line)
            self.assertAlmostEqual(editor.xview()[0], left, delta=.02)
            self.assertFalse(document['dirty'])
            self.assertIsNone(document['disk_conflict'])
            with self.assertRaises(tk.TclError):
                editor.edit_undo()

            position = editor.search('value_ABC', '1.0', stopindex='end')
            editor.replace(position, f'{position}+9c', 'value_EDF')
            self.assertTrue(app.save_editor_file(path))
            self.assertEqual(path.read_bytes(), new_bytes.replace(b'value_ABC', b'value_EDF'))

    def test_external_atomic_replacement_reloads_background_tab(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, _, editor = self.open_source(app, directory, 'background.c')
            _, active_key, _ = self.open_source(app, directory, 'active.c')
            replacement = path.with_suffix('.tmp')
            old_stat = path.stat()
            replacement.write_bytes(b'int value = 8;\r\n')
            os.utime(replacement, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            replacement.replace(path)

            app._check_editor_disk_changes()
            app.update()
            self.assertEqual(editor.get('1.0', 'end-1c'), 'int value = 8;\n')
            self.assertEqual(app.active_workspace_tab, active_key)
            self.assertFalse(app._editor_documents[path]['dirty'])

    def test_external_change_does_not_replace_dirty_buffer(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, _, editor = self.open_source(app, directory, 'dirty.c')
            editor.insert('1.0', '// local edit\n')
            app.update()
            external = b'int outside = 9;\r\n'
            path.write_bytes(external)

            app._check_editor_disk_changes()
            app.update()
            document = app._editor_documents[path]
            self.assertEqual(editor.get('1.0', 'end-1c'), '// local edit\nint value = 6;\n')
            self.assertTrue(document['dirty'])
            self.assertIsNotNone(document['disk_conflict'])
            self.assertFalse(app.save_editor_file(path))
            self.assertEqual(path.read_bytes(), external)

    def test_save_checks_disk_before_periodic_external_change_check(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, _, editor = self.open_source(app, directory, 'guard.c')
            editor.insert('1.0', '// local edit\n')
            app.update()
            external = b'int outside = 9;\r\n'
            path.write_bytes(external)

            self.assertFalse(app.save_editor_file(path))
            self.assertEqual(path.read_bytes(), external)
            self.assertEqual(editor.get('1.0', 'end-1c'), '// local edit\nint value = 6;\n')
            self.assertIsNotNone(app._editor_documents[path]['disk_conflict'])

    def test_external_deletion_keeps_document_and_requires_resolution(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, key, editor = self.open_source(app, directory, 'deleted.c')
            path.unlink()
            app._check_editor_disk_changes()
            app.update()

            self.assertEqual(app.active_workspace_tab, key)
            self.assertEqual(editor.get('1.0', 'end-1c'), 'int value = 6;\n')
            self.assertIsNotNone(app._editor_documents[path]['disk_conflict'])
            self.assertFalse(app.save_editor_file(path))
            self.assertFalse(path.exists())

    def test_external_reload_runs_from_the_application_timer(self):
        with patch('chip_view.EDITOR_DISK_CHECK_MS', 30):
            app = self.make_app()
            with tempfile.TemporaryDirectory() as directory:
                path, _, editor = self.open_source(app, directory, 'timer.c')
                external = 'int outside = 987;\n'
                path.write_bytes(external.encode('utf-8'))
                deadline = monotonic() + 2
                while editor.get('1.0', 'end-1c') != external and monotonic() < deadline:
                    app.update()
                    sleep(.01)
                self.assertEqual(editor.get('1.0', 'end-1c'), external)

    def widget_descendants(self, widget):
        for child in widget.winfo_children():
            yield child
            yield from self.widget_descendants(child)

    def open_conflict_dialog(self, app, path):
        before = set(app.winfo_children())
        app._show_editor_disk_conflict(path)
        windows = [w for w in set(app.winfo_children()) - before if isinstance(w, tk.Toplevel)]
        self.assertEqual(len(windows), 1)
        return windows[0]

    def conflict_button(self, window, label):
        return next(w for w in self.widget_descendants(window) if isinstance(w, ttk.Button) and w.cget('text') == label)

    def test_conflict_preview_rejects_stale_overwrite_and_can_load_disk(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, _, editor = self.open_source(app, directory, 'conflict.c')
            editor.replace('1.12', '1.13', '7')
            app.update()
            path.write_bytes(b'int value = 8;\r\n')
            app._check_editor_disk_changes()

            window = self.open_conflict_dialog(app, path)
            diff = next(w for w in self.widget_descendants(window) if isinstance(w, tk.Text))
            self.assertIn('-int value = 8;', diff.get('1.0', 'end-1c'))
            self.assertIn('+int value = 7;', diff.get('1.0', 'end-1c'))
            newest = b'int value = 9;\r\n'
            path.write_bytes(newest)
            with patch('chip_view.messagebox.askyesno', return_value=True), \
                 patch('chip_view.messagebox.showwarning') as warning:
                self.conflict_button(window, '使用当前编辑覆盖…').invoke()
                warning.assert_called_once()
            self.assertEqual(path.read_bytes(), newest)
            self.assertEqual(editor.get('1.0', 'end-1c'), 'int value = 7;\n')
            self.conflict_button(window, '关闭').invoke()
            self.assertFalse(window.winfo_exists())

            window = self.open_conflict_dialog(app, path)
            with patch('chip_view.messagebox.askyesno', return_value=True):
                self.conflict_button(window, '加载磁盘版本…').invoke()
            self.assertFalse(window.winfo_exists())
            self.assertEqual(editor.get('1.0', 'end-1c'), 'int value = 9;\n')
            self.assertFalse(app._editor_documents[path]['dirty'])
            self.assertIsNone(app._editor_documents[path]['disk_conflict'])

    def test_conflict_copy_confirmed_overwrite_and_recreation(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            path, _, editor = self.open_source(app, directory, 'original.c')
            editor.replace('1.12', '1.13', '7')
            app.update()
            disk, local = b'int value = 8;\r\n', b'int value = 7;\r\n'
            path.write_bytes(disk)
            app._check_editor_disk_changes()
            window = self.open_conflict_dialog(app, path)

            save_copy = self.conflict_button(window, '另存副本…')
            with patch('chip_view.filedialog.asksaveasfilename', return_value=str(path)), \
                 patch('chip_view.messagebox.showerror') as error:
                save_copy.invoke()
                error.assert_called_once()
            backup = path.with_name('copy.c')
            with patch('chip_view.filedialog.asksaveasfilename', return_value=str(backup)):
                save_copy.invoke()
            self.assertEqual(backup.read_bytes(), local)
            self.assertEqual(path.read_bytes(), disk)
            self.assertTrue(app._editor_documents[path]['dirty'])

            with patch('chip_view.messagebox.askyesno', return_value=True):
                self.conflict_button(window, '使用当前编辑覆盖…').invoke()
            self.assertFalse(window.winfo_exists())
            self.assertEqual(path.read_bytes(), local)
            self.assertFalse(app._editor_documents[path]['dirty'])

            editor.insert('1.0', '// keep this edit\n')
            path.unlink()
            app._check_editor_disk_changes()
            window = self.open_conflict_dialog(app, path)
            recreate = self.conflict_button(window, '重新创建文件…')
            with patch('chip_view.messagebox.askyesno', return_value=False):
                recreate.invoke()
            self.assertFalse(path.exists())
            with patch('chip_view.messagebox.askyesno', return_value=True):
                recreate.invoke()
            self.assertFalse(window.winfo_exists())
            self.assertEqual(path.read_bytes(), b'// keep this edit\r\n' + local)
            self.assertIsNone(app._editor_documents[path]['disk_conflict'])

    def test_save_keeps_source_line_endings_and_layout(self):
        app = self.make_app()
        app.withdraw()
        lines = ('\tint value = 6;  ', '', '// 中文 ' + 'x' * 250, 'return value;')
        cases = (('utf-8', '\r\n', False), ('utf-8-sig', '\r\n', True),
                 ('gb18030', '\n', True), ('utf-8', '\n', False), ('utf-8', '\r', True))
        with tempfile.TemporaryDirectory() as folder:
            for i, (encoding, newline, final_newline) in enumerate(cases):
                with self.subTest(encoding=encoding, newline=repr(newline), final_newline=final_newline):
                    path = (Path(folder) / f'example{i}.c').resolve()
                    source = newline.join(lines) + (newline if final_newline else '')
                    original = source.encode(encoding)
                    path.write_bytes(original)
                    app._open_editor_path(path)
                    editor = app._editor_documents[path]['text']
                    self.assertEqual(editor.get('1.0', 'end-1c'),
                                     '\n'.join(lines) + ('\n' if final_newline else ''))
                    position = editor.search('6', '1.0', stopindex='end')
                    editor.replace(position, f'{position}+1c', '7')
                    self.assertTrue(app.save_editor_file(path))
                    expected = original.replace(b' = 6;', b' = 7;')
                    self.assertEqual(path.read_bytes(), expected)
                    editor.replace('1.end', '2.0', '\r\n')
                    self.assertTrue(app.save_editor_file(path))
                    self.assertEqual(path.read_bytes(), expected)

    def test_common_source_and_configuration_files_open_as_text(self):
        from chip_view import EDITOR_OPEN_FILETYPES, editor_language, is_editor_source_path

        app = self.make_app()
        app.withdraw()
        with tempfile.TemporaryDirectory() as folder:
            cases = (('firmware.rs', 'Rust'), ('web.tsx', 'TypeScript React'),
                     ('settings.json', 'JSON'), ('Dockerfile', 'Dockerfile'),
                     ('Makefile', 'Makefile'), ('CMakeLists.txt', 'CMake'))
            for name, language in cases:
                with self.subTest(name=name):
                    path = (Path(folder) / name).resolve()
                    path.write_text('value = 1\n', encoding='utf-8')
                    self.assertTrue(is_editor_source_path(path))
                    self.assertEqual(editor_language(path), language)
                    app._open_editor_path(path)
                    app._refresh_editor_view(path)
                    self.assertIn(path, app._editor_documents)
                    self.assertIn(language, app.editor_status_var.get())
                    self.assertEqual(app._editor_documents[path]['text'].get('1.0', 'end-1c'), 'value = 1\n')

            extension_filter = EDITOR_OPEN_FILETYPES[0][1]
            self.assertIn('*.rs', extension_filter)
            self.assertIn('*.tsx', extension_filter)
            self.assertIn('*.json', extension_filter)
            self.assertIn('makefile', EDITOR_OPEN_FILETYPES[1][1].casefold())

    def test_explorer_routes_common_code_and_keeps_firmware_handlers(self):
        from chip_view import is_editor_source_path

        app = self.make_app()
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ('app.py', 'main.rs', 'page.tsx', 'Dockerfile')]
            paths.extend((Path(folder) / 'firmware.elf', Path(folder) / 'firmware.hex'))
            app.project_tree = SimpleNamespace(selection=lambda: ('selected',))
            app._project_paths = {'selected': paths[0]}
            with patch.object(app, '_open_editor_path') as open_editor, \
                 patch.object(app, '_load_symbols_path') as load_symbols:
                for path in paths[:4]:
                    app._project_paths['selected'] = path
                    app._open_project_file()
                    open_editor.assert_called_once_with(path)
                    open_editor.reset_mock()
                self.assertTrue(all(is_editor_source_path(path) for path in paths[:4]))

                app._project_paths['selected'] = paths[4]
                app._open_project_file()
                load_symbols.assert_called_once_with(paths[4])
                open_editor.assert_not_called()

                app._project_paths['selected'] = paths[5]
                app._open_project_file()
                self.assertEqual(app.firmware_var.get(), str(paths[5]))
                open_editor.assert_not_called()

    def test_editor_rejects_binary_control_bytes(self):
        from chip_view import ChipView

        with self.assertRaises(UnicodeError):
            ChipView._decode_editor_source(b'MZ\x01binary\x02data')
        with self.assertRaises(UnicodeError):
            ChipView._decode_editor_source(b'\x00\x01\x02')


if __name__ == '__main__':
    unittest.main()
