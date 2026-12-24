"""波形界面的离线回归，数据全部由测试生成。"""
import math
from pathlib import Path
import tempfile
import time
from tkinter import ttk
import unittest
from unittest.mock import patch

from chip_view import ChipView
from symbols import manual_variable


class TraceRenderingTest(unittest.TestCase):
    def test_off_scale_samples_leave_no_false_line_on_the_axis(self):
        from advanced_plot import _clip_trace

        segments = list(_clip_trace([(0, 5), (10, 15), (20, 15), (30, 5)], 0, 10))
        self.assertEqual(segments, [[(0, 5), (5, 10)], [(25, 10), (30, 5)]])


class WaveWorkspaceTest(unittest.TestCase):
    def setUp(self):
        with patch.object(ChipView, 'refresh_probes'):
            self.app = ChipView(enable_agent=False)
        self.addCleanup(self.close_app)
        self.app.show_workspace('monitor')
        self.app.update()
        self.canvas = self.app.canvas
        self.assertTrue(self.canvas.winfo_ismapped())

    def close_app(self):
        self.app.worker.submit('close')
        self.app.worker.join(3)
        self.app.destroy()

    def feed_channels(self, count=2):
        nodes = [manual_variable(0x20000000 + index * 4, 'float') for index in range(count)]
        self.app._add_watch(nodes, sync_worker=False)
        self.app._set_wave_visible(True, nodes)
        self.app._accept_samples([
            (100 + index / 10, {node.expression: (10 ** n) * math.sin(index / 12)
                                for n, node in enumerate(nodes)}, 4 * count, .001)
            for index in range(181)
        ])
        self.app.draw_wave()
        return [node.expression for node in nodes]

    def test_hold_view_keeps_sampling_and_returns_to_latest(self):
        app = self.app
        names = self.feed_channels()
        app.sampling = True
        with patch.object(app.worker, 'submit') as submit:
            app.toggle_plot_follow()
            held_time = app.plot_end
            self.assertEqual(held_time, 118)
            app._accept_samples([(119.0, dict.fromkeys(names, 27.0), 8, .001)])
            app.draw_wave()
            self.assertEqual(self.canvas._plot_geometry[5], held_time)
            self.assertEqual(app.last_values[names[0]], 27)
            self.assertTrue(app.sampling)

            app.toggle_plot_follow()
            self.assertIsNone(app.plot_end)
            self.assertEqual(self.canvas._plot_geometry[5], 119)
            self.assertTrue(app.sampling)
            submit.assert_not_called()

    def test_fit_history_displays_old_and_new_samples(self):
        names = self.feed_channels()
        self.app.seconds_var.set('2')
        self.app.draw_wave()
        self.assertGreater(self.canvas._plot_series[names[0]][0][0], 100)

        self.app.fit_plot_history()
        leftmost = self.canvas._plot_series[names[0]][0][0]
        rightmost = self.canvas._plot_series[names[0]][-1][0]
        self.assertEqual((leftmost, rightmost), (100, 118))

    def test_replay_shows_curves_and_playing_does_not_unpin_view(self):
        from analysis_tools import SessionWriter

        app = self.app
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'capture.cvsession'
            writer = SessionWriter(path)
            for i in range(31):
                writer.append(i, {'position': i, 'command': i * 2})
            writer.close()
            app.load_replay(path)
            try:
                app.update()
                self.assertIn('position', self.canvas._plot_series)
                app.toggle_plot_follow()
                held = app.plot_end
                app.replay_playing = True
                app._replay_tick_time = time.monotonic() - 60
                app._replay_tick()
                self.assertEqual(app.replay_position.get(), 30)
                self.assertEqual(self.canvas._plot_geometry[5], held)
            finally:
                app.close_replay()

    def test_stacked_channels_share_time_and_have_independent_ranges(self):
        names = self.feed_channels()
        self.app.axis_mode.set('分轨显示')
        self.app.draw_wave()
        first, second = [self.canvas._plot_lanes[name] for name in names]
        self.assertGreater(first[1], first[0])
        self.assertGreater(second[1], second[0])
        self.assertLessEqual(first[1], second[0])
        first_range, second_range = [self.canvas._plot_ranges[name] for name in names]
        self.assertGreater(second_range[1] - second_range[0], first_range[1] - first_range[0])
        self.assertEqual([t for t, _ in self.canvas._plot_series[names[0]]],
                         [t for t, _ in self.canvas._plot_series[names[1]]])

    def test_legend_toggles_immediately_while_view_is_held(self):
        name = self.feed_channels(count=1)[0]
        self.app.toggle_plot_follow()
        x1, x2, _ = next(button for button in self.canvas._plot_buttons if button[-1] == name)

        for visible in (False, True):
            self.canvas.event_generate('<ButtonPress-1>', x=(x1 + x2) // 2, y=17)
            self.canvas.event_generate('<ButtonRelease-1>', x=(x1 + x2) // 2, y=17)
            self.app.update()
            self.assertEqual(name in self.canvas._plot_series, visible)
            self.assertIn(name, self.app.wave_colors)

    def test_legend_paging_wraps_from_short_last_page(self):
        self.feed_channels(count=13)
        canvas = self.canvas
        page_count = canvas._plot_page_count
        self.assertGreater(page_count, 1)
        self.assertEqual(canvas._plot_page, 0)

        def select_page(direction):
            x1, x2, _ = next(button for button in canvas._plot_buttons if button[-1] == direction)
            canvas.event_generate('<ButtonPress-1>', x=(x1 + x2) // 2, y=17)
            canvas.event_generate('<ButtonRelease-1>', x=(x1 + x2) // 2, y=17)
            self.app.update()

        select_page(-1)
        self.assertEqual(canvas._plot_page, page_count - 1)
        select_page(1)
        self.assertEqual(canvas._plot_page, 0)

    def test_timeline_drags_from_latest_toward_history(self):
        self.feed_channels()
        self.app.seconds_var.set('2')
        self.app.draw_wave()
        left, top, right, bottom, oldest, latest = self.canvas._plot_timeline
        self.assertEqual((oldest, latest), (100, 118))
        y = (top + bottom) // 2
        x = (left + right) // 2
        self.canvas.event_generate('<ButtonPress-1>', x=right - 4, y=y)
        self.canvas.event_generate('<B1-Motion>', x=x, y=y)
        self.canvas.event_generate('<ButtonRelease-1>', x=x, y=y)
        self.app.update()
        self.assertTrue(oldest + 2 <= self.app.plot_end < latest)
        self.assertAlmostEqual(self.canvas._plot_geometry[5] - self.canvas._plot_geometry[4], 2)

    def test_hover_crosshair_keeps_same_wave_image(self):
        self.feed_channels()
        left, top, right, bottom, *_ = self.canvas._plot_geometry
        image = self.canvas._plot_image
        self.canvas.event_generate('<Motion>', x=(left + right) // 2, y=(top + bottom) // 2)
        self.assertTrue(self.canvas.find_withtag('crosshair'))
        self.assertIs(self.canvas._plot_image, image)

        self.canvas.event_generate('<Leave>')
        self.assertFalse(self.canvas.find_withtag('crosshair'))
        self.assertIs(self.canvas._plot_image, image)

    def test_main_and_expanded_tools_share_axis_and_time(self):
        self.feed_channels()

        def visible_combos(root):
            for child in root.winfo_children():
                if child.winfo_toplevel() is not root.winfo_toplevel() or not child.winfo_ismapped():
                    continue
                if isinstance(child, ttk.Combobox):
                    yield child
                yield from visible_combos(child)

        variables = (self.app.axis_mode, self.app.seconds_var)
        main = {str(combo.cget('textvariable')): combo for combo in visible_combos(self.app)}
        self.app.open_wave_window()
        self.app.update()
        expanded = {str(combo.cget('textvariable')): combo for combo in visible_combos(self.app.wave_window)}
        for var in variables:
            with self.subTest(variable=str(var)):
                self.assertIn(str(var), main)
                self.assertIn(str(var), expanded)
        self.app.axis_mode.set('分轨显示')
        self.app.seconds_var.set('5')
        self.assertEqual(main[str(self.app.axis_mode)].get(), expanded[str(self.app.axis_mode)].get())
        self.assertEqual(main[str(self.app.seconds_var)].get(), expanded[str(self.app.seconds_var)].get())
        self.app.draw_wave()
        self.assertEqual(len(self.app.wave_canvas._plot_lanes), 2)

    def test_wave_canvas_fills_monitor_width_with_right_sidebar_open_or_closed(self):
        app, canvas = self.app, self.canvas
        app.geometry('1400x800')
        app.update()
        self.feed_channels()
        monitor = app.workspace_pages['monitor']
        widths = []

        def right_edge(widget):
            return widget.winfo_rootx() + widget.winfo_width()

        for sidebar_visible in (True, False):
            with self.subTest(sidebar_visible=sidebar_visible):
                if app.right_sidebar_visible != sidebar_visible:
                    app.toggle_right_sidebar()
                app.update()
                app.draw_wave()
                widths.append(canvas.winfo_width())
                self.assertEqual(right_edge(app.wave_toolbar), right_edge(canvas))
                self.assertLessEqual(right_edge(monitor) - right_edge(canvas), 10)
                if sidebar_visible:
                    self.assertLessEqual(right_edge(canvas), app.right_dock_shell.winfo_rootx())
                plot_right, history_right = canvas._plot_geometry[2], canvas._plot_timeline[2]
                self.assertEqual(plot_right, history_right)
                self.assertLessEqual(canvas.winfo_width() - plot_right, 16)

        self.assertGreater(widths[1], widths[0])

    def test_toolbar_groups_fit_small_windows_with_sidebars_open(self):
        app = self.app
        app.geometry('1040x700')
        if app.active_panel is None:
            app.toggle_left_sidebar()
        self.assertIsNotNone(app.active_panel)
        self.assertTrue(app.right_sidebar_visible)
        app.update()

        def verify_bounds(toolbar):
            groups = [group for group in toolbar.winfo_children() if group.winfo_ismapped()]
            self.assertGreaterEqual(len(groups), 3)
            for group in groups:
                self.assertTrue(group.winfo_ismapped())
                self.assertLessEqual(group.winfo_x() + group.winfo_width(), toolbar.winfo_width())
                self.assertLessEqual(group.winfo_y() + group.winfo_height(), toolbar.winfo_height())
                for control in group.winfo_children():
                    self.assertTrue(control.winfo_ismapped())
                    self.assertLessEqual(control.winfo_x() + control.winfo_width(), group.winfo_width())

        verify_bounds(app.wave_toolbar)
        app.set_wave_domain('频域')
        app.update()
        self.assertTrue(app.wave_toolbar.spectrum_channels.winfo_ismapped())
        verify_bounds(app.wave_toolbar)
        app.open_wave_window()
        app.wave_window.state('normal')
        app.wave_window.geometry('1050x450')
        app.update()
        verify_bounds(app.expanded_wave_toolbar)
        app.set_wave_domain('时域')
        app.update()
        verify_bounds(app.expanded_wave_toolbar)


if __name__ == '__main__':
    unittest.main()
