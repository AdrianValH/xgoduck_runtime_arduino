"""Going home: the real motion gate, simulated walking and a simulated battery."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python'), str(ROOT / 'tests')]
from go_home import DEFAULTS, HomeKeeper, load_settings
import test_marker_nav as marker
from duck_thing import DuckThing


class SettingsTest(unittest.TestCase):
    def test_automatic_trips_are_off_by_default_and_bad_files_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'go-home.json'
            self.assertIs(load_settings(path)['auto'], False)
            for bad in ('{"auto": 1}', '{"volts": 6.0}', '{"volts": true}', '{"marker_id": 50}', '{"speed": 1}', '[]', '{'):
                path.write_text(bad)
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    load_settings(path)
                self.assertIs(HomeKeeper(None, None, path=path).settings['auto'], False)


class GoHomeTest(marker.GoToMarkerTest):
    # Only the tests below run here; the inherited helpers drive the simulation.
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'go-home.json'
        self.volts, self.low = 8., False

    def begin(self, world, auto=True):
        self.connect(world)
        if auto:
            self.path.write_text(json.dumps(dict(DEFAULTS, auto=True)))
        robot, status = self.robot, self.robot.c.status.side_effect

        def live_status():
            robot.c.rx_time = time.monotonic()  # The controller itself runs on the real clock.
            return dict(status(), command=list(robot.c.twist), battery=dict(voltage_v=self.volts, low=self.low))
        robot.c.status.side_effect = live_status
        self.home = HomeKeeper(self.navigator, self.navigator.read_state, path=self.path, clock=lambda: robot.now)
        self.thing.home = self.home
        thing = DuckThing(self.thing.port, 'test-token', session=101, clock=lambda: robot.now,
                          navigator=self.navigator, home=self.home)
        self.mcp.thing_manager.add_thing(thing)

    def pass_time(self, seconds):
        """Run the once-a-second check; return True when Duck left for home."""
        for _ in range(seconds):
            self.robot.advance(1.)
            if self.home.tick():
                self.navigator.thread.join(50)
                self.assertFalse(self.navigator.thread.is_alive())
                return True
        return False

    def test_low_battery_walks_home_and_sits_once(self):
        self.begin(marker.World((1.5, .2), marker_id=1))
        self.assertFalse(self.pass_time(30))
        self.volts = 7.1
        self.assertTrue(self.pass_time(20))
        self.assertEqual(self.navigator.status()['state'], 'arrived')
        self.assertAlmostEqual(self.world.distance(), .35, delta=.08)
        self.assertEqual(self.robot.c.sitstand_phase, 'sit')
        self.assertEqual(self.sounds, [True])
        self.assertFalse(self.pass_time(60))

    def test_voice_command_goes_home_without_the_automatic_setting(self):
        self.begin(marker.World((1., 0.), marker_id=1), auto=False)
        reply, _ = self.call('Duck.GoHome')
        self.assertFalse(reply['isError'], reply)
        self.navigator.thread.join(50)
        self.assertEqual(self.robot.c.sitstand_phase, 'sit')

    def test_stays_put_unless_enabled_standing_and_free(self):
        for name, prepare in dict(
                off=lambda: setattr(self.home, 'settings', dict(DEFAULTS)),
                protection=lambda: setattr(self, 'low', True),
                unarmed=lambda: setattr(self.robot.c, 'mode', 'off'),
                gamepad=lambda: setattr(self.robot.c, 'input_source', 'gamepad'),
                no_reading=lambda: setattr(self, 'volts', None)).items():
            with self.subTest(name):
                self.robot.setUp()
                self.low, self.volts = False, 7.
                self.begin(marker.World((1., 0.), marker_id=1))
                prepare()
                self.assertFalse(self.pass_time(40))
                self.assertEqual(self.world.x, 0.)

    def test_a_short_dip_is_ignored(self):
        self.begin(marker.World((1., 0.), marker_id=1))
        for _ in range(4):
            self.volts = 7.
            self.assertFalse(self.pass_time(6))
            self.volts = 7.5
            self.assertFalse(self.pass_time(3))

    def test_walking_does_not_count_but_does_not_hide_a_low_battery(self):
        self.begin(marker.World((3., 0.), marker_id=1))
        self.volts = 7.
        for _ in range(3):
            self.call('Duck.Forward', seconds=2)
            left = self.pass_time(8)
            if left:
                break
        self.assertTrue(left)

    def test_failed_search_is_not_repeated_until_recharged(self):
        self.begin(marker.World((1., 0.), marker_id=7))
        self.volts = 7.
        self.assertTrue(self.pass_time(20))
        self.assertEqual(self.navigator.status()['state'], 'not_found')
        self.assertEqual(self.robot.c.sitstand_phase, 'idle')
        self.assertFalse(self.pass_time(60))
        self.volts = 8.2
        self.assertFalse(self.pass_time(5))
        self.volts = 7.
        self.assertTrue(self.pass_time(20))

    def test_stop_before_sitting_prevents_the_sit(self):
        self.begin(marker.World((1., 0.), marker_id=1))

        def stop():
            if self.navigator.status()['state'] == 'sitting':
                self.on_wait = None
                self.call('Duck.Stop')
        self.on_wait = stop
        self.call('Duck.GoHome')
        self.navigator.thread.join(50)
        self.assertEqual(self.navigator.status()['state'], 'cancelled')
        self.assertEqual(self.robot.c.sitstand_phase, 'idle')

    def test_automatic_setting_is_saved(self):
        self.begin(marker.World((1., 0.), marker_id=1), auto=False)
        self.assertTrue(self.call('Duck.SetAutoGoHome', enabled=True)[1]['auto'])
        self.assertIs(load_settings(self.path)['auto'], True)
        self.call('Duck.SetAutoGoHome', enabled=False)
        self.assertIs(load_settings(self.path)['auto'], False)


for name in dir(marker.GoToMarkerTest):
    if name.startswith('test_'):
        setattr(GoHomeTest, name, None)


if __name__ == '__main__':
    unittest.main()
