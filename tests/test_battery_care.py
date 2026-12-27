"""Battery level, calls, sitting and going home through the real motion gate."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python'), str(ROOT / 'tests')]
from battery_care import CURVE, DEFAULTS, BatteryCare, load_settings, percent
import test_marker_nav as marker
from duck_sound import PHRASES, DuckSoundPlayer, sound_pcm
from duck_thing import DuckThing
from voice_application import application_type

FULL, AT_40, AT_34, AT_25 = 8.3, 7.36, 7.312, 7.215


class LevelTest(unittest.TestCase):
    def test_level_rises_with_voltage_and_stays_in_range(self):
        self.assertEqual((percent(5.), percent(6.6), percent(7.15), percent(9.)), (0, 0, 20, 100))
        levels = [percent(6 + i / 100) for i in range(250)]
        self.assertEqual(levels, sorted(levels))
        for volts, level in CURVE:
            self.assertAlmostEqual(percent(volts), level)

    def test_bad_settings_are_refused_and_never_enable_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'battery.json'
            self.assertIs(load_settings(path)['auto_go_home'], False)
            for bad in ('{"auto_go_home": 1}', '{"offset_v": 2}', '{"offset_v": true}', '{"marker_id": 50}', '{"x": 1}', '[]', '{'):
                path.write_text(bad)
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    load_settings(path)
                self.assertIs(BatteryCare(None, None, None, None, path=path).settings['auto_go_home'], False)

    def test_recorded_calls_are_short_enough_for_the_sound_player(self):
        for name in PHRASES:
            DuckSoundPlayer.validate(name)
            for rate in (16000, 24000, 48000):
                pcm = sound_pcm(name, 'duck', 0, rate, 0)
                self.assertTrue(rate < len(pcm) / 2 < 2 * rate)
                self.assertGreater(max(pcm[1::2]), 20)

    def test_agent_status_includes_the_battery(self):
        base = type('Base', (), {'mcp_get_device_status': lambda self: {'network': {}}})
        app = application_type(base, Mock(battery=Mock(status=lambda: {'level': 42})))
        self.assertEqual(app.mcp_get_device_status(object.__new__(app)), {'network': {}, 'battery': {'level': 42}})


class BatteryCareTest(marker.GoToMarkerTest):
    # Only the tests below run here; the inherited helpers drive the simulation.
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'battery.json'
        self.volts, self.low, self.servos = FULL, False, {}
        self.said = []

    def begin(self, auto=False, world=None):
        self.connect(world or marker.World((1.2, .2), marker_id=1))
        self.path.write_text(json.dumps(dict(DEFAULTS, auto_go_home=auto)))
        robot, status = self.robot, self.robot.c.status.side_effect

        def live_status():
            robot.c.rx_time = time.monotonic()  # The controller itself runs on the real clock.
            return dict(status(), command=list(robot.c.twist), servo_voltage_v=self.servos,
                        battery=dict(voltage_v=self.volts, low=self.low))
        robot.c.status.side_effect = live_status
        self.care = BatteryCare(self.navigator, self.navigator.read_state, lambda **body: self.thing.send(**body),
                                self.said.append, path=self.path, clock=lambda: robot.now)
        self.mcp.thing_manager.add_thing(DuckThing(self.thing.port, 'test-token', session=101,
            clock=lambda: robot.now, navigator=self.navigator, battery=self.care))

    def run_for(self, seconds):
        """Run the once-a-second check and list what Duck did."""
        done = []
        for _ in range(seconds):
            self.robot.advance(1.)
            done.append(self.care.tick())
            if done[-1] == 'home':
                self.navigator.thread.join(50)
                self.assertFalse(self.navigator.thread.is_alive())
        return [name for name in done if name]

    def phase(self):
        return self.robot.c.sitstand_phase

    def test_level_is_reported_after_standing_still(self):
        self.begin()
        self.assertIsNone(self.care.status()['level'])
        self.assertIn('No reading yet', self.care.status()['message'])
        self.volts = 7.42
        self.assertEqual(self.run_for(20), [])
        self.assertAlmostEqual(self.call('Duck.GetStatus')[1]['battery']['level'], 50, delta=1)

    def test_calls_at_35_then_sits_and_asks_at_33_once(self):
        self.begin()
        self.volts = AT_40
        self.assertEqual(self.run_for(60), [])
        self.volts = AT_34
        self.assertEqual(self.run_for(60), ['call'])
        self.assertEqual((self.said, self.phase()), (['need-charge'], 'idle'))
        self.volts = AT_25
        self.assertEqual(self.run_for(60), ['sit', 'beg'])
        self.assertEqual((self.said, self.phase()), (['need-charge', 'charge-me'], 'sit'))
        self.volts = FULL
        self.assertEqual(self.run_for(40), [])
        self.assertEqual(self.care.done, set())

    def test_automatic_trip_walks_home_sits_and_asks(self):
        self.begin(auto=True)
        self.volts = AT_40
        self.assertEqual(self.run_for(60), [])
        self.volts = AT_34
        self.assertEqual(self.run_for(60), ['call', 'home', 'beg'])
        self.assertAlmostEqual(self.world.distance(), .35, delta=.08)
        self.assertEqual(self.phase(), 'sit')
        self.volts = AT_25
        self.assertEqual(self.run_for(60), [])

    def test_reaching_33_during_the_walk_home_does_not_stop_it(self):
        self.begin(auto=True)
        self.volts = AT_34
        during = []

        def low_while_walking():
            self.volts = AT_25
            during.append(self.care.tick())
        self.on_wait = low_while_walking
        self.assertEqual(self.run_for(60), ['call', 'home', 'beg'])
        self.assertGreater(len(during), 20)
        self.assertEqual(set(during), {None})
        self.assertAlmostEqual(self.world.distance(), .35, delta=.08)
        self.assertEqual(self.said, ['need-charge', 'charge-me'])

    def test_both_sentences_keep_their_order_after_a_sudden_drop(self):
        for auto, expected in ((False, ['call', 'sit', 'beg']), (True, ['call', 'home', 'beg'])):
            with self.subTest(auto=auto):
                self.robot.setUp()
                self.said = []
                self.begin(auto=auto)
                self.volts = AT_25
                self.assertEqual(self.run_for(60), expected)
                self.assertEqual(self.said, ['need-charge', 'charge-me'])

    def test_failed_trip_is_not_repeated_and_still_sits_at_33(self):
        self.begin(auto=True, world=marker.World((1., 0.), marker_id=7))
        self.volts = AT_34
        self.assertEqual(self.run_for(60), ['call', 'home'])
        self.assertEqual((self.navigator.status()['state'], self.phase()), ('not_found', 'idle'))
        self.volts = AT_25
        self.assertEqual(self.run_for(60), ['sit', 'beg'])

    def test_go_home_by_voice_needs_no_setting_and_stop_prevents_the_sit(self):
        self.begin()
        self.assertFalse(self.call('Duck.GoHome')[0]['isError'])
        self.navigator.thread.join(50)
        self.assertEqual(self.phase(), 'sit')
        self.robot.setUp()
        self.begin()

        def stop():
            if self.navigator.status()['state'] == 'sitting':
                self.on_wait = None
                self.call('Duck.Stop')
        self.on_wait = stop
        self.call('Duck.GoHome')
        self.navigator.thread.join(50)
        self.assertEqual((self.navigator.status()['state'], self.phase()), ('cancelled', 'idle'))

    def test_only_asks_when_it_may_not_sit(self):
        for name, prepare in dict(unarmed=lambda: setattr(self.robot.c, 'mode', 'off'),
                                  gamepad=lambda: setattr(self.robot.c, 'input_source', 'gamepad')).items():
            with self.subTest(name):
                self.robot.setUp()
                self.said = []
                self.begin(auto=True)
                self.volts = AT_25
                prepare()
                self.assertEqual(self.run_for(40), ['call', 'beg'])
                self.assertEqual((self.phase(), self.world.x), ('idle', 0.))

    def test_leaves_the_controllers_own_protection_alone(self):
        self.begin(auto=True)
        self.volts, self.low = 6.5, True
        self.assertEqual(self.run_for(40), [])

    def test_voltage_while_walking_is_not_used(self):
        self.begin()
        self.run_for(20)
        self.call('Duck.Forward', seconds=8)
        self.volts = 6.7
        self.assertEqual(self.run_for(7), [])
        self.assertEqual(self.care.status()['level'], 99)
        self.volts = FULL
        self.assertEqual(self.run_for(30), [])

    def test_servo_mean_is_finer_than_the_rounded_bus_voltage(self):
        self.begin()
        self.volts, self.servos = 7.1, {str(i): 7.2 if i % 2 else 7.1 for i in range(14)}
        self.run_for(20)
        self.assertAlmostEqual(self.care.level, 20, delta=.1)

    def test_a_busy_speaker_is_retried(self):
        self.begin()
        self.volts = AT_34
        self.care.say = Mock(side_effect=[ValueError('busy'), None])
        with self.assertRaisesRegex(ValueError, 'busy'):
            self.run_for(40)
        self.assertEqual(self.run_for(10), ['call'])

    def test_app_reminder_is_spoken_once_without_waiting_for_a_level(self):
        self.begin()
        self.assertFalse(self.care.remind())  # Without its thread, the App plays its own reminder.
        self.care.thread = Mock()
        self.assertTrue(self.care.remind())
        self.call('Duck.Forward', seconds=3)
        self.run_for(2)
        self.assertEqual(self.said, ['need-charge'])
        self.care.remind()
        self.run_for(2)
        self.assertEqual(self.said, ['need-charge'])
        self.care.close()
        self.assertFalse(self.care.remind())

    def test_reconnecting_does_not_repeat_the_calls(self):
        self.begin()
        self.volts = AT_34
        self.run_for(40)
        previous = self.care
        self.care = BatteryCare(self.navigator, previous.read_state, previous.act, self.said.append,
                                previous=previous, path=self.path, clock=previous.clock)
        self.assertEqual(self.run_for(40), [])

    def test_automatic_setting_is_saved(self):
        self.begin()
        self.assertTrue(self.call('Duck.SetAutoGoHome', enabled=True)[1]['battery']['auto_go_home'])
        self.assertIs(load_settings(self.path)['auto_go_home'], True)
        self.call('Duck.SetAutoGoHome', enabled=False)
        self.assertIs(load_settings(self.path)['auto_go_home'], False)


for name in dir(marker.GoToMarkerTest):
    if name.startswith('test_'):
        setattr(BatteryCareTest, name, None)


if __name__ == '__main__':
    unittest.main()
