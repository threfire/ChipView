"""右上角更新铃铛与版本记录的离线界面回归。"""
import json
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import chip_view
from chip_view import ChipView
from sidebar_icons import render_icon


class ReleaseNotesUiTest(unittest.TestCase):
    def setUp(self):
        self.settings_temp = tempfile.TemporaryDirectory(prefix='chipview-release-notes-')
        self.addCleanup(self.settings_temp.cleanup)
        self.settings_path = Path(self.settings_temp.name) / 'appearance.json'
        self.settings_patch = patch.object(chip_view, 'APPEARANCE_PATH', self.settings_path)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        with patch.object(ChipView, 'refresh_probes'):
            self.app = ChipView(enable_agent=False)
        self.addCleanup(self.close_app)
        self.app.update_idletasks()

    def close_app(self):
        if self.app.winfo_exists():
            self.app.worker.submit('close')
            self.app.worker.join(3)
            self.app.destroy()

    def test_bell_sits_before_pane_controls_and_shows_current_history(self):
        app = self.app
        app.update()
        app_center_x = app.winfo_rootx() + app.winfo_width() / 2
        app_center_y = app.winfo_rooty() + app.winfo_height() / 2
        self.assertLessEqual(abs(app_center_x - app.winfo_screenwidth() / 2), 20)
        self.assertLessEqual(abs(app_center_y - app.winfo_screenheight() / 2), 20)
        self.assertTrue(app.release_notes_unread)
        self.assertLess(app.release_notes_button.winfo_x(), app.right_layout_button.winfo_x())
        self.assertLess(app.left_layout_button.winfo_x(), app.right_layout_button.winfo_x())

        app.release_notes_button.invoke()
        window = next(child for child in app.winfo_children()
                      if isinstance(child, tk.Toplevel) and child.title() == 'ChipView · 更新记录')
        app.update()
        app_center_x = app.winfo_rootx() + app.winfo_width() / 2
        app_center_y = app.winfo_rooty() + app.winfo_height() / 2
        dialog_center_x = window.winfo_rootx() + window.winfo_width() / 2
        dialog_center_y = window.winfo_rooty() + window.winfo_height() / 2
        self.assertLessEqual(abs(dialog_center_x - app_center_x), 12)
        self.assertLessEqual(abs(dialog_center_y - app_center_y), 12)
        self.assertFalse(app.release_notes_unread)
        text = next(widget for widget in window.winfo_children()[1].winfo_children()
                    if widget.winfo_class() == 'Text')
        content = text.get('1.0', 'end')
        self.assertIn(f'{chip_view.APP_VERSION}  ·  当前版本', content)
        self.assertIn('更新铃铛', content)
        saved = json.loads(self.settings_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['release_notes_seen'], chip_view.APP_VERSION)
        app.theme_var.set('浅色')
        app.change_appearance()
        saved = json.loads(self.settings_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['release_notes_seen'], chip_view.APP_VERSION)

    def test_update_check_is_in_help_menu(self):
        app = self.app
        def labels(menu):
            return [menu.entrycget(index, 'label') for index in range(menu.index('end') + 1)
                    if menu.type(index) == 'command']

        help_labels = labels(app.menus['帮助'])
        tools_labels = labels(app.menus['工具'])
        self.assertIn('检查软件更新', help_labels)
        self.assertNotIn('检查软件更新', tools_labels)

    def test_default_swd_frequency_is_saved_and_used_by_quick_connect(self):
        app = self.app
        app.show_appearance()
        app.swd_frequency_var.set('10000')
        app.change_appearance(SimpleNamespace(widget=app.swd_frequency_combo))
        self.assertEqual(app.clock_var.get(), '10000')
        saved = json.loads(self.settings_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['swd_frequency_khz'], 10000)

        app.probes = {'Mock CMSIS-DAP': 'mock-uid'}
        app.probe_var.set('Mock CMSIS-DAP')
        with patch.object(app.worker, 'submit') as submit:
            app.quick_connect_button.invoke()
        submit.assert_called_once_with(
            'request_connect', 'mock-uid', app.target_var.get(), 10000000, app.pack_var.get())
        self.assertEqual(app._quick_connection_appearance[0], 'pending')

        self.close_app()
        with patch.object(ChipView, 'refresh_probes'):
            self.app = ChipView(enable_agent=False)
        self.assertEqual(self.app.clock_var.get(), '10000')

    def test_bottom_bar_keeps_agent_and_quick_connect_aligned_after_refresh(self):
        app = self.app
        agent_icon = app._agent_activity_icon
        for _ in range(3):
            app._draw_bottom_bar()
            app.update()
            app._update_agent_indicator()
        self.assertIs(app._agent_activity_icon, agent_icon)
        self.assertEqual(tuple(app.info_row.coords(app._bottom_items['agent'])), (31.0, 24.0))
        self.assertNotIn('agent_dot', app._bottom_items)
        self.assertEqual(tuple(app.info_row.coords(app._bottom_windows['quick_connect'])), (70.0, 24.0))

    def test_agent_icon_keeps_square_rendering_without_extra_dot(self):
        icon = render_icon('agent', '#858585', 24)
        self.assertEqual((icon.width, icon.height), (24, 24))


if __name__ == '__main__':
    unittest.main()
