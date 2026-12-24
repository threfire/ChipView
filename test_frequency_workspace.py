"""使用合成信号验证监视页的频域显示。"""
import math
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from analysis_tools import SessionWriter, spectrum
from chip_view import ChipView
from symbols import manual_variable


class FrequencyWorkspaceTest(unittest.TestCase):
    SAMPLE_HZ = 256

    def setUp(self):
        probes = patch.object(ChipView, 'refresh_probes')
        probes.start()
        self.addCleanup(probes.stop)
        self.app = ChipView(enable_agent=False)
        self.addCleanup(self.close_app)
        self.app.show_workspace('monitor')
        self.app.geometry('1320x810')
        self.app.seconds_var.set('1')
        self.app.update()
        self.assertTrue(self.app.canvas.winfo_ismapped())

    def close_app(self):
        self.app.worker.submit('close')
        self.app.worker.join(3)
        self.app.destroy()

    def add_channels(self, count=1):
        nodes = [manual_variable(0x20000000 + index * 4, 'float') for index in range(count)]
        self.app._add_watch(nodes, sync_worker=False)
        self.app._set_wave_visible(True, nodes)
        return [node.expression for node in nodes]

    def feed_tones(self, tones, start=0, count=SAMPLE_HZ):
        self.app._accept_samples([
            (100 + i / self.SAMPLE_HZ,
             {name: amplitude * math.sin(2 * math.pi * frequency * i / self.SAMPLE_HZ)
              for name, (frequency, amplitude) in tones.items()}, 4 * len(tones), .001)
            for i in range(start, start + count)
        ])
        self.app.draw_wave()

    def pump_until(self, predicate, message):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.app.update()
            self.app._poll_once()
            if value := predicate():
                return value
            time.sleep(.01)
        self.fail(message)

    def wait_for_spectrum(self, peak, amplitude, count=None):
        def matches():
            result = self.app.spectrum_result
            if (result is not None and abs(result['peak_hz'] - peak) < .05
                    and (count is None or result['count'] == count)):
                return result

        result = self.pump_until(matches, f'未得到 {peak} Hz 的频谱峰值')
        self.assertAlmostEqual(result['peak_amplitude'], amplitude, delta=.03)
        self.assertAlmostEqual(result['sample_hz'], self.SAMPLE_HZ, places=3)
        self.assertAlmostEqual(result['points'][-1][0], self.SAMPLE_HZ / 2, places=3)
        return result

    def test_select_frequency_view_and_switch_channels(self):
        app = self.app
        first, second = self.add_channels(2)
        self.feed_tones({first: (32, 2.0), second: (48, 3.0)})
        self.assertEqual(app.wave_domain_var.get(), '时域')
        self.assertTrue(app.canvas.find_withtag('wave'))

        app.wave_toolbar.domain_buttons['频域'].invoke()
        self.assertEqual(app.spectrum_channel_var.get(), first)
        self.wait_for_spectrum(32, 2.0)
        self.assertTrue(app.canvas.find_withtag('spectrum_curve'))
        self.assertTrue(app.canvas.find_withtag('spectrum_peak'))
        self.assertFalse(app.canvas.find_withtag('wave_layer'))

        app.spectrum_channel_var.set(second)
        app.draw_wave()
        self.wait_for_spectrum(48, 3.0)
        left, top, right, bottom, max_hz, _ = app.canvas._spectrum_geometry
        x = round(left + (right - left) * 48 / max_hz)
        app.canvas.event_generate('<Motion>', x=x, y=(top + bottom) // 2)
        self.assertTrue(app.canvas.find_withtag('spectrum_crosshair'))
        self.assertAlmostEqual(app.canvas._spectrum_bin[0], 48, delta=.6)
        self.assertAlmostEqual(app.canvas._spectrum_bin[1], 3.0, delta=.03)
        app.canvas.event_generate('<Leave>')
        self.assertFalse(app.canvas.find_withtag('spectrum_crosshair'))
        app.wave_toolbar.domain_buttons['时域'].invoke()
        self.assertFalse(app.canvas.find_withtag('spectrum_curve'))
        self.assertTrue(app.canvas.find_withtag('wave'))

    def test_late_result_from_previous_channel_is_not_drawn(self):
        app = self.app
        first, second = self.add_channels(2)
        self.feed_tones({first: (32, 2.0), second: (48, 3.0)})
        started = [threading.Event(), threading.Event()]
        released = [threading.Event(), threading.Event()]
        calls = []

        def calculate(points, size):
            index = len(calls)
            calls.append(points)
            if index < len(started):
                started[index].set()
                if not released[index].wait(8):
                    raise TimeoutError('测试未释放频谱计算')
            return spectrum(points, size)

        with patch('workbench.spectrum', side_effect=calculate):
            try:
                app.set_wave_domain('频域')
                self.assertTrue(started[0].wait(3), '首个通道未开始计算')
                app.spectrum_channel_var.set(second)
                app.draw_wave()
                released[0].set()
                self.pump_until(started[1].is_set, '第二个通道未开始计算')
                self.assertIsNone(app.spectrum_result)
                self.assertFalse(app.canvas.find_withtag('spectrum_curve'))
                released[1].set()
                self.wait_for_spectrum(48, 3.0)
            finally:
                for event in released:
                    event.set()

    def test_selected_fft_size_controls_resolution_and_requires_enough_samples(self):
        app = self.app
        name, = self.add_channels()
        app.seconds_var.set('2')
        self.feed_tones({name: (48, 3.0)}, count=self.SAMPLE_HZ * 2)
        app.set_wave_domain('频域')
        self.wait_for_spectrum(48, 3.0, count=512)

        app.spectrum_size_var.set('256')
        app.draw_wave()
        result = self.wait_for_spectrum(48, 3.0, count=256)
        self.assertAlmostEqual(result['points'][1][0], 1.0)

        app.spectrum_size_var.set('1024')
        app.draw_wave()
        self.pump_until(lambda: '1024' in app.spectrum_note, '未提示固定 FFT 点数超出有效样本')
        self.assertIsNone(app.spectrum_result)
        self.assertFalse(app.canvas.find_withtag('spectrum_curve'))

    def test_frequency_view_tracks_new_samples_after_follow_resumes(self):
        app = self.app
        name, = self.add_channels()
        self.feed_tones({name: (24, 1.5)})
        app.set_wave_domain('频域')
        first = self.wait_for_spectrum(24, 1.5)
        app.toggle_plot_follow()
        held_end = app.plot_end
        self.assertIsNotNone(held_end)
        app.sampling = True
        self.feed_tones({name: (56, 4.0)}, start=self.SAMPLE_HZ)
        still_held = self.wait_for_spectrum(24, 1.5)
        self.assertEqual(app.plot_end, held_end)
        self.assertEqual(still_held['end'], first['end'])
        self.assertTrue(app.sampling)

        app.toggle_plot_follow()
        self.assertIsNone(app.plot_end)
        latest = self.wait_for_spectrum(56, 4.0)
        self.assertGreater(latest['begin'], first['end'])
        self.assertTrue(app.sampling)

    def test_empty_or_insufficient_samples_do_not_create_a_spectrum_curve(self):
        app = self.app
        app.set_wave_domain('频域')
        app.update()
        self.assertIsNone(app.spectrum_result)
        self.assertFalse(app.canvas.find_withtag('spectrum_curve'))
        self.assertTrue(app.canvas.find_withtag('spectrum_note'))

        name, = self.add_channels()
        self.feed_tones({name: (32, 2.0)}, count=8)
        app._poll_once()
        self.assertIsNone(app.spectrum_result)
        self.assertFalse(app.canvas.find_withtag('spectrum_curve'))
        self.assertTrue(app.canvas.find_withtag('spectrum_note'))

        self.feed_tones({name: (32, 2.0)}, start=8, count=self.SAMPLE_HZ - 8)
        self.wait_for_spectrum(32, 2.0)
        self.assertTrue(app.canvas.find_withtag('spectrum_curve'))

    def test_expanded_window_shares_frequency_view_and_channel(self):
        app = self.app
        name, = self.add_channels()
        self.feed_tones({name: (32, 2.0)})
        app.set_wave_domain('频域')
        self.wait_for_spectrum(32, 2.0)
        app.open_wave_window()
        app.update()
        app.draw_wave()
        self.assertEqual(app.wave_domain_var.get(), '频域')
        self.assertEqual(app.spectrum_channel_var.get(), name)
        self.assertTrue(app.wave_canvas.find_withtag('spectrum_curve'))
        self.assertTrue(app.expanded_wave_toolbar.spectrum_channels.winfo_ismapped())
        app.expanded_wave_toolbar.domain_buttons['时域'].invoke()
        self.assertTrue(app.wave_canvas.find_withtag('wave'))
        self.assertFalse(app.expanded_wave_toolbar.spectrum_channels.winfo_ismapped())
        app.close_wave_window()
        self.assertTrue(app.canvas.find_withtag('wave'))

    def test_frequency_view_uses_replay_samples(self):
        app = self.app
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'frequency.cvsession'
            writer = SessionWriter(path)
            try:
                for i in range(self.SAMPLE_HZ):
                    t = i / self.SAMPLE_HZ
                    writer.append(t, {'replay_tone': 2.5 * math.sin(2 * math.pi * 64 * t)})
            finally:
                writer.close()
            app.load_replay(path)
            try:
                app.set_wave_domain('频域')
                self.assertEqual(app.spectrum_channel_var.get(), 'replay_tone')
                self.wait_for_spectrum(64, 2.5)
                self.assertTrue(app.canvas.find_withtag('spectrum_curve'))
            finally:
                app.close_replay()


if __name__ == '__main__':
    unittest.main()
