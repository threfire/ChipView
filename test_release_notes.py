"""右上角更新铃铛与版本记录的离线界面回归。"""
import json
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

import chip_view
from chip_view import ChipView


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
        self.assertTrue(app.release_notes_unread)
        self.assertLess(app.release_notes_button.winfo_x(), app.right_layout_button.winfo_x())
        self.assertLess(app.left_layout_button.winfo_x(), app.right_layout_button.winfo_x())

        app.release_notes_button.invoke()
        window = next(child for child in app.winfo_children()
                      if isinstance(child, tk.Toplevel) and child.title() == 'ChipView · 更新记录')
        app.update()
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


if __name__ == '__main__':
    unittest.main()
