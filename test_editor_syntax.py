from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from chip_view import editor_pattern_for


class EditorSyntaxTest(unittest.TestCase):
    def test_supported_source_families_get_keyword_and_literal_colors(self):
        examples = {
            'sample.cxx': ('int', 'keyword'),
            'sample.rs': ('fn', 'keyword'),
            'sample.go': ('func', 'keyword'),
            'sample.java': ('class', 'keyword'),
            'sample.ts': ('const', 'keyword'),
            'sample.ps1': ('param', 'keyword'),
            'sample.json': ('true', 'keyword'),
            'sample.yaml': ('true', 'keyword'),
            'sample.sql': ('SELECT', 'keyword'),
            'sample.html': ('<div', 'preprocessor'),
            'sample.css': ('important', 'keyword'),
            'sample.md': ('# Header', 'preprocessor'),
            'startup.s': ('push', 'keyword'),
            'device.vhd': ('entity', 'keyword'),
        }
        for filename, (text, expected_tag) in examples.items():
            with self.subTest(filename=filename):
                pattern = editor_pattern_for(Path(filename))
                self.assertIsNotNone(pattern)
                match = pattern.search(text)
                self.assertIsNotNone(match)
                self.assertEqual(match.lastgroup, expected_tag)

    def test_python_variants_and_config_formats_are_supported(self):
        self.assertEqual(editor_pattern_for(Path('module.pyi')), editor_pattern_for(Path('module.py')))
        self.assertIsNotNone(editor_pattern_for(Path('settings.toml')))
        self.assertIsNotNone(editor_pattern_for(Path('CMakeLists.txt')))
        self.assertIsNotNone(editor_pattern_for(Path('Makefile')))
        self.assertIsNone(editor_pattern_for(Path('image.png')))

    def test_default_font_size_loads_and_saves_in_appearance_settings(self):
        from chip_view import ChipView
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / 'appearance.json'
            settings.write_text(json.dumps({'editor_font_size': 17}), encoding='utf-8')
            with patch('chip_view.APPEARANCE_PATH', settings), patch.object(ChipView, 'refresh_probes'):
                app = ChipView(enable_agent=False)
                app.withdraw()
                try:
                    self.assertEqual(app.editor_default_font_size, 17)
                    app.show_appearance()
                    app.editor_font_size_var.set('19')
                    app.change_appearance()
                    self.assertEqual(json.loads(settings.read_text(encoding='utf-8'))['editor_font_size'], 19)
                finally:
                    app.worker.submit('close')
                    app.worker.join(3)
                    app.destroy()


if __name__ == '__main__':
    unittest.main()
