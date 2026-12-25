import gc
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from chip_view import ChipView
from symbols import SymbolTable, TypeInfo, Variable, manual_variable
from analysis_tools import MAX_WATCH

from firmware_fixture import AXF


class WatchWaveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = SymbolTable(AXF)

    def setUp(self):
        self.app = ChipView(enable_agent=False)
        self.app.show_workspace("monitor")
        self.app.symbols = self.table
        self.app.elf_var.set(str(AXF))
        self.app.update_idletasks()

    def tearDown(self):
        self.app.worker.submit('close')
        self.app.worker.join(3)
        self.app.destroy()
        del self.app
        gc.collect()

    def test_structure_nested_members_and_group_removal(self):
        app = self.app
        root = self.table.resolve('g_odom[0]')
        app._add_watch([root])
        self.assertEqual(app.watch_tree.get_children(), (root.expression,))
        member = 'g_odom[0].cfg.wheel_diameter_mm'
        self.assertEqual(app.watch_tree.parent(member), 'g_odom[0].cfg')
        self.assertEqual(app.watch_tree.parent('g_odom[0].cfg'), root.expression)
        self.assertGreater(len(app.watch), 32)
        self.assertFalse(app.wave_colors)
        app.watch_tree.selection_set(root.expression)
        app._set_wave_visible(True)
        self.assertEqual(len(app.wave_colors), len(app.watch))
        self.assertEqual(len(set(app.wave_colors.values())), len(app.watch))
        app.sampling = True
        with patch.object(app.worker, 'submit') as submit:
            app.watch_menu.invoke('移除观测')
            submit.assert_called_once_with('set_watch', [])
        self.assertFalse(app.watch)
        self.assertFalse(app.watch_roots)
        self.assertFalse(app.wave_colors)
        self.assertFalse(app.watch_tree.get_children())

    def test_overlapping_member_and_parent_have_one_copy(self):
        app = self.app
        leaf = self.table.resolve('g_xv7011.gyro_dps')
        app._add_watch([leaf])
        app._add_watch([self.table.resolve('g_xv7011')])
        self.assertEqual(app.watch_tree.get_children(), ('g_xv7011',))
        self.assertEqual(app.watch_tree.parent(leaf.expression), 'g_xv7011')
        self.assertEqual(sum(n.expression == leaf.expression for n in app.watch), 1)
        app.watch_tree.selection_set(leaf.expression)
        app.remove_selected()
        self.assertTrue(app.watch_tree.exists('g_xv7011'))
        self.assertFalse(app.watch_tree.exists(leaf.expression))
        app._add_watch([leaf])
        self.assertEqual(app.watch_tree.parent(leaf.expression), 'g_xv7011')

    def test_double_click_only_toggles_leaf_and_keeps_row_color(self):
        app = self.app
        app._add_watch([self.table.resolve('g_xv7011')])
        app.watch_tree.item('g_xv7011', open=True)
        app.update_idletasks()
        name = 'g_xv7011.gyro_dps'
        app.watch_tree.see(name)
        app.update_idletasks()
        x, y, width, height = app.watch_tree.bbox(name)
        event = SimpleNamespace(x=x + 80, y=min(y + height // 2, app.watch_tree.winfo_height() - 5))
        app.watch_tree.selection_set(name)
        self.assertEqual(app._toggle_wave(event), 'break')
        color = app.wave_colors[name]
        tag = app.watch_tree.item(name, 'tags')[0]
        self.assertEqual(str(app.watch_tree.tag_configure(tag, 'background')), color)
        app.watch_tree.selection_set('g_xv7011')
        app._style_watch_rows()
        self.assertEqual(app.watch_tree.item(name, 'tags')[0], tag)
        app._toggle_wave(event)
        self.assertNotIn(name, app.wave_colors)
        self.assertFalse(app.watch_tree.item(name, 'tags'))

    def test_right_click_targets_row_and_exposes_wave_actions(self):
        app = self.app
        app._add_watch([self.table.resolve('g_xv7011')])
        app.update_idletasks()
        x, y, width, height = app.watch_tree.bbox('g_xv7011')
        event = SimpleNamespace(x=x + 70, y=y + height // 2, x_root=700, y_root=400)
        with patch.object(app.watch_menu, 'tk_popup') as popup, patch.object(app.watch_menu, 'grab_release'):
            app._watch_context_menu(event)
            popup.assert_called_once_with(700, 400)
        self.assertEqual(app.watch_tree.selection(), ('g_xv7011',))
        app.watch_menu.invoke('加入波形显示')
        self.assertTrue(app.wave_colors)
        with patch.object(app.watch_menu, 'tk_popup'), patch.object(app.watch_menu, 'grab_release'):
            app._watch_context_menu(event)
        app.watch_menu.invoke('移除波形显示')
        self.assertFalse(app.wave_colors)

    def test_shared_grid_is_opt_in_and_uses_actual_common_scale(self):
        app = self.app
        nodes = [manual_variable(0x20000000 + 4 * i, 'float') for i in range(10)]
        app._add_watch(nodes)
        samples = [(1 + i, {n.expression: i + index * 10 for index, n in enumerate(nodes)}, 40, .001)
                   for i in range(3)]
        app._accept_samples(samples)
        app.watch_tree.selection_set(nodes[0].expression)
        app.draw_wave()
        self.assertFalse(app.canvas.find_withtag('wave'))
        self.assertTrue(app.canvas.find_withtag('grid'))
        app._set_wave_visible(True, nodes)
        curves = app.canvas.find_withtag('wave')
        self.assertEqual(len(curves), 1)
        self.assertEqual(len(app.canvas._plot_series_points), 10)
        self.assertEqual(set(app.canvas._plot_series_points), {node.expression for node in nodes})
        app.watch_tree.selection_set(nodes[2].expression)
        app.draw_wave()
        self.assertEqual(len(app.canvas.find_withtag('wave')), 1)
        self.assertEqual(len(app.canvas._plot_series_points), 10)
        app._set_wave_visible(False, nodes)
        self.assertFalse(app.canvas.find_withtag('wave'))
        self.assertTrue(app.canvas.find_withtag('grid'))

    def test_config_retains_structure_and_removed_member(self):
        app = self.app
        app._add_watch([self.table.resolve('g_xv7011')])
        removed = 'g_xv7011.gyro_dps'
        app.watch_tree.selection_set(removed)
        app.remove_selected()
        expected = {n.expression for n in app.watch}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'watch.json'
            with patch('chip_view.filedialog.asksaveasfilename', return_value=str(path)):
                app.save_config()
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['watch_roots'][0]['expression'], 'g_xv7011')
            app._clear_watch()
            with patch('chip_view.filedialog.askopenfilename', return_value=str(path)):
                app.load_config()
        self.assertEqual(app.watch_tree.get_children(), ('g_xv7011',))
        self.assertEqual({n.expression for n in app.watch}, expected)
        self.assertFalse(app.watch_tree.exists(removed))
        self.assertFalse(app.wave_colors)

    def test_config_retains_late_member_when_group_reaches_limit(self):
        app = self.app
        root = self.table.resolve('g_odom[0]')
        late = self.table.resolve('g_odom[0].state.distance_mm')
        app._add_watch([late, root])
        expected = {node.expression for node in app.watch}
        self.assertGreater(len(expected), 32)
        self.assertIn(late.expression, expected)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'watch.json'
            with patch('chip_view.filedialog.asksaveasfilename', return_value=str(path)):
                app.save_config()
            with patch('chip_view.filedialog.askopenfilename', return_value=str(path)):
                app.load_config()
        self.assertEqual({node.expression for node in app.watch}, expected)
        self.assertTrue(app.watch_tree.exists(late.expression))
        self.assertEqual(app.watch_tree.parent(late.expression), 'g_odom[0].state')

    def test_large_array_keeps_explicitly_added_late_element(self):
        app = self.app
        table = object.__new__(SymbolTable)
        root = Variable('samples', 0x20000000, TypeInfo('float[2048]', 8192, 'array',
                                                       element=TypeInfo('float', 4, 'float'), count=2048))
        table.variables = {'samples': root}
        app.symbols = table
        app._add_watch([table.resolve('samples[1023]'), root])
        self.assertEqual(app.watch_tree.get_children(), ('samples',))
        self.assertEqual(app.watch_tree.parent('samples[1023]'), 'samples')
        self.assertEqual(len(app.watch), MAX_WATCH)


if __name__ == '__main__':
    unittest.main()
