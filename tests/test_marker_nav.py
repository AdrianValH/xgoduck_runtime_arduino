"""Real marker detection on rendered camera images, through the real motion gate."""
import json
import math
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python'), str(ROOT / 'python/vendor/luwu_os/apps/voice_chat'), str(ROOT / 'tests')]
import marker_nav
from marker_nav import DEFAULTS, MarkerDetector, MarkerNavigator, load_settings

try:
    import cv2
    import numpy as np
    from PIL import Image
except ImportError as exc:
    raise unittest.SkipTest('Marker tests need opencv-python-headless and Pillow') from exc
import test_voice_motion as voice
from duck_thing import DuckThing
from iot.thing import ThingManager
from local_ipc import JsonServer
from mcp_server import McpServer


class World:
    """A flat room seen by a 60 degree camera. x is forward and y is left, in metres."""
    def __init__(self, marker, marker_id=0, facing=None):
        self.x = self.y = self.yaw = 0.
        self.marker, self.marker_id = marker, marker_id
        self.facing = facing  # Direction the marker looks; None means straight at the start.
        self.front_mm = None
        self.turn_gain, self.drift = 2.4, 0.
        self.swing = 0.  # Radians the body turns at every start, until the gyro heading hold brings it back.
        self.moving, self.start_yaw = 0., 0.
        self.side_gain = 1.
        self.visible = True
        self.focal, self.above, self.neck = 554, 0., 0.  # Marker centre above the camera, and neck angle.

    def move(self, twist, seconds):
        """Like the recorded duck: the legs need half a second to start, and do nothing below .08 m/s."""
        if not any(twist):
            self.moving, self.start_yaw = 0., self.yaw
            return
        if not self.moving > .5 and 0 < max(abs(twist[0]), abs(twist[1])) < .08:
            return  # Too slow to start stepping; once it walks, it can slow down.
        self.moving += seconds
        if self.moving <= .5:
            return
        vx, vy, wz = (1.2 * twist[0], .6 * self.side_gain * twist[1], twist[2])  # It walks slightly faster than commanded.
        vx += .36 * abs(twist[1])  # Stepping sideways also moves it forward in the physics simulation.
        self.yaw += (wz * self.turn_gain + (self.drift if vx else 0.)) * seconds
        if vx and self.moving <= 1.:
            self.yaw += self.swing * seconds / .5
        elif (vx or vy) and not wz:
            back = self.start_yaw - self.yaw
            self.yaw += max(-.15, min(.15, back)) * seconds
        self.x += (vx * math.cos(self.yaw) - vy * math.sin(self.yaw)) * seconds
        self.y += (vx * math.sin(self.yaw) + vy * math.cos(self.yaw)) * seconds

    def distance(self):
        return math.hypot(self.marker[0] - self.x, self.marker[1] - self.y)

    def image(self):
        frame = np.full((480, 640), 170, np.uint8)
        mx, my = self.marker
        facing = math.atan2(-my, -mx) if self.facing is None else self.facing
        # Printed left to right as seen by someone in front of the marker.
        across = (-math.sin(facing), math.cos(facing))
        half, border = .075, .075 * 8 / 6
        corners = []
        for u, v in ((-border, border), (border, border), (border, -border), (-border, -border)):
            dx, dy = mx + across[0] * u - self.x, my + across[1] * u - self.y
            depth = dx * math.cos(self.yaw) + dy * math.sin(self.yaw)
            left = -dx * math.sin(self.yaw) + dy * math.cos(self.yaw)
            if depth < .05:
                return self.photo(frame)
            tilt = math.atan2(v + self.above, depth) - self.neck
            corners.append((320 - self.focal * left / depth, 240 - self.focal * math.tan(tilt)))
        if self.visible:
            code = cv2.aruco.generateImageMarker(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), self.marker_id, 600)
            tile = cv2.copyMakeBorder(code, 100, 100, 100, 100, cv2.BORDER_CONSTANT, value=255)
            warp = cv2.getPerspectiveTransform(np.float32([(0, 0), (800, 0), (800, 800), (0, 800)]), np.float32(corners))
            size = (640, 480)
            mask = cv2.warpPerspective(np.full_like(tile, 255), warp, size, flags=cv2.INTER_AREA)
            frame = np.where(mask > 127, cv2.warpPerspective(tile, warp, size, flags=cv2.INTER_AREA), frame)
        return self.photo(frame.astype(np.uint8))

    @staticmethod
    def photo(gray):
        noise = np.random.default_rng(1).normal(0, 4, gray.shape)
        gray = np.clip(cv2.GaussianBlur(gray, (3, 3), 0) + noise, 0, 255).astype(np.uint8)
        _, jpeg = cv2.imencode('.jpg', gray, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return Image.fromarray(cv2.imdecode(jpeg, cv2.IMREAD_GRAYSCALE)).convert('RGB')


class MarkerDetectorTest(unittest.TestCase):
    def setUp(self):
        self.detector = MarkerDetector(DEFAULTS)

    def test_distance_and_direction(self):
        for forward, left in ((.35, 0.), (1., .3), (2., -.6), (3., 0.)):
            with self.subTest(forward=forward, left=left):
                seen = self.detector.find(World((forward, left)).image(), 0)
                self.assertAlmostEqual(seen.distance_mm / 1000, math.hypot(forward, left), delta=.1 * forward)
                self.assertAlmostEqual(seen.bearing, -math.atan2(left, forward), delta=.03)

    def test_shows_how_far_beside_the_marker_it_stands(self):
        for right in (-.15, -.05, 0., .08, .15):
            with self.subTest(right=right):
                world = World((.42, right), facing=math.pi)  # The marker is to the left when Duck stands right of it.
                world.focal, world.yaw = 667, math.atan2(right, .42)
                detector = MarkerDetector(dict(DEFAULTS, focal_px=667.))
                self.assertAlmostEqual(detector.find(world.image(), 0).side_mm / 1000, right, delta=.02)
        self.assertIsNone(self.detector.find(World((1., 0.)).image(), 0).side_mm)

    def test_marker_seen_from_the_side_keeps_its_distance(self):
        world = World((1.5, 0.), facing=math.pi + math.radians(45))
        self.assertAlmostEqual(self.detector.find(world.image(), 0).distance_mm, 1500, delta=150)

    def test_ignores_other_markers_and_empty_rooms(self):
        self.assertIsNone(self.detector.find(World((1., 0.), marker_id=3).image(), 0))
        world = World((1., 0.))
        world.visible = False
        self.assertIsNone(self.detector.find(world.image(), 0))


class SettingsTest(unittest.TestCase):
    def test_saved_values_override_defaults_and_bad_ones_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'marker-navigation.json'
            self.assertEqual(load_settings(path), DEFAULTS)
            path.write_text('{"focal_px": 600}')
            self.assertEqual(load_settings(path)['focal_px'], 600)
            for bad in ('{"focal_px": 5}', '{"focal_px": true}', '{"speed": 1}', '[]'):
                path.write_text(bad)
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    load_settings(path)


class GoToMarkerTest(unittest.TestCase):
    def setUp(self):
        self.robot = voice.VoiceMotionTest()
        self.robot.setUp()
        self.addCleanup(self.robot.doCleanups)
        self.sounds, self.on_wait, self.gyro = [], None, True

    def connect(self, world):
        self.world = world
        robot = self.robot

        def tof():
            front = dict(available=world.front_mm is not None, front_distance_mm=world.front_mm)
            return dict(front=front, sensor={})

        def state():
            motion = robot.c.status()
            if self.gyro:
                motion['heading_hold'] = dict(yaw_deg=math.degrees(world.yaw))
            return dict(motion=motion, control=robot.access.state())

        def dispatch(method, path, body):
            if path == '/action':
                return robot.access.start_action(**body)
            if path == '/state':
                return state()
            return tof()

        def wait(seconds):
            # Simulated time: the real motion gate decides what the duck does.
            end = robot.now + seconds
            while robot.now < end - 1e-9:
                step = min(.05, end - robot.now)
                world.move(robot.c.twist, step)
                world.neck = robot.c.head[0]
                robot.advance(step)
            if self.on_wait:
                self.on_wait()

        server = JsonServer(0, 'test-token', dispatch)
        server.start()
        self.addCleanup(server.close)
        self.navigator = MarkerNavigator(
            lambda: (b'', world.image()), lambda **body: self.thing.send(**body),
            lambda: dispatch('GET', '/state', None), tof, detector=MarkerDetector(DEFAULTS),
            settings=DEFAULTS, notify=self.sounds.append, clock=lambda: robot.now, wait=wait)
        self.thing = DuckThing(server.server.server_port, 'test-token', session=101,
                               clock=lambda: robot.now, navigator=self.navigator)
        manager = ThingManager()
        manager.add_thing(self.thing)
        self.mcp = McpServer(manager)

    def call(self, name, **arguments):
        reply = self.mcp.handle_message({'id': 1, 'method': 'tools/call',
                                        'params': {'name': name, 'arguments': arguments}})['result']
        return reply, json.loads(reply['content'][0]['text'])

    def go(self, **arguments):
        reply, _ = self.call('Duck.GoToMarker', **arguments)
        self.assertFalse(reply['isError'], reply)
        self.navigator.thread.join(50)
        self.assertFalse(self.navigator.thread.is_alive())
        return self.call('Duck.GetStatus')[1]['marker_navigation']

    def assert_standing_still(self):
        self.assertEqual(self.robot.c.twist, [0., 0., 0.])
        self.assertFalse(self.robot.access.pending)

    def test_walks_to_a_marker_ahead_and_stops_in_front_of_it(self):
        self.connect(World((2., .3)))
        began = self.robot.now
        result = self.go()
        self.assertEqual(result['state'], 'arrived', result)
        self.assertAlmostEqual(self.world.distance(), .35, delta=.08)
        self.assertLess(self.robot.now - began, 60)
        self.assertEqual(self.sounds, [True])
        self.assert_standing_still()

    def test_finds_a_marker_behind_it_with_weak_turns_and_a_curved_walk(self):
        self.connect(World((-1.2, -.5)))
        self.world.turn_gain, self.world.drift = 1.4, .12
        self.assertEqual(self.go()['state'], 'arrived')
        self.assertAlmostEqual(self.world.distance(), .35, delta=.08)

    def test_gives_up_after_looking_all_around(self):
        self.connect(World((2., 0.), marker_id=7))
        self.assertEqual(self.go()['state'], 'not_found')
        self.assertLess(math.hypot(self.world.x, self.world.y), .01)
        self.assertEqual(self.sounds, [False])
        self.assert_standing_still()

    def test_marker_that_leaves_the_picture_up_close_never_causes_a_full_turn(self):
        # The camera on the duck needs focal_px 667, so a marker hung too high or low disappears before the stop.
        for above, hidden, state, stop in ((.09, False, 'arrived', .35), (-.09, False, 'arrived', .35),
                                           (.2, False, 'arrived', .35), (0., True, 'lost', .6)):
            with self.subTest(above=above, hidden=hidden):
                self.robot.setUp()
                self.connect(World((1., 0.)))
                self.world.focal, self.world.above, self.world.drift = 667, above, -.1
                self.navigator.detector.settings = dict(DEFAULTS, focal_px=667.)
                turned = []

                def watch():
                    turned.append(abs(self.world.yaw))
                    if hidden and self.world.x > .1:
                        self.world.visible = False
                self.on_wait = watch
                self.world.marker = (.87, 0.) if hidden else (1., 0.)
                result = self.go()
                self.assertEqual(result['state'], state, result)
                self.assertAlmostEqual(self.world.distance(), stop, delta=.15)
                self.assertLess(max(turned), math.radians(75))
                self.assert_standing_still()

    def test_swing_at_every_start_ends_near_the_marker_and_facing_it(self):
        for swing in (-10, -20, -35):
            for start in ((1., 0.), (1.5, -.5)):
                with self.subTest(swing=swing, start=start):
                    self.robot.setUp()
                    self.connect(World(start))
                    self.world.focal, self.world.swing = 667, math.radians(swing)
                    self.navigator.detector.settings = dict(DEFAULTS, focal_px=667.)
                    began = self.robot.now
                    result = self.go()
                    self.assertEqual(result['state'], 'arrived', result)
                    self.assertAlmostEqual(self.world.distance(), .35, delta=.1)
                    off = self.world.yaw - math.atan2(start[1] - self.world.y, start[0] - self.world.x)
                    self.assertLess(abs(off), math.radians(20))
                    self.assertLess(self.robot.now - began, 45)

    def test_steps_sideways_onto_the_line_in_front_of_the_marker(self):
        for start, gain in (((.6, .2), 1.), ((.6, -.2), 1.), ((.6, .2), 1.6), ((.6, -.2), .5)):
            with self.subTest(start=start, gain=gain):
                self.robot.setUp()
                self.connect(World(start, facing=math.pi))
                self.world.focal, self.world.side_gain = 667, gain
                self.navigator.detector.settings = dict(DEFAULTS, focal_px=667.)
                closest = []
                self.on_wait = lambda: closest.append(self.world.distance())
                result = self.go()
                self.assertEqual(result['state'], 'arrived', result)
                self.assertLess(abs(self.world.y - start[1]), .07)
                self.assertGreater(min(closest), .2)
                off = self.world.yaw - math.atan2(start[1] - self.world.y, start[0] - self.world.x)
                self.assertLess(abs(off), math.radians(20))
                self.assert_standing_still()

    def test_sideways_steps_are_limited_and_keep_clear_of_the_wall(self):
        for front, steps in ((None, 3), (230., 0)):
            with self.subTest(front=front):
                self.robot.setUp()
                self.connect(World((.4, .15), facing=math.pi))
                self.world.focal, self.world.side_gain, self.world.front_mm = 667, 0., front
                self.navigator.detector.settings = dict(DEFAULTS, focal_px=667.)
                aside, send = [], self.thing.send

                def count(**body):
                    if body['kind'] == 'move' and abs(body['twist'][1]) == .1:
                        aside.append(body)
                    return send(**body)
                self.thing.send = count
                self.assertEqual(self.go()['state'], 'arrived')
                self.assertEqual(len(aside), steps)

    def test_turns_back_by_gyro_when_the_last_step_swung_the_marker_out_of_view(self):
        self.connect(World((.62, 0.)))
        self.world.focal, self.world.swing = 667, math.radians(-50)
        self.navigator.detector.settings = dict(DEFAULTS, focal_px=667.)
        self.assertEqual(self.go()['state'], 'arrived')
        self.assertLess(abs(self.world.yaw - math.atan2(-self.world.y, .62 - self.world.x)), math.radians(20))

    def test_still_arrives_without_a_gyro_heading(self):
        self.gyro = False
        self.connect(World((1., 0.)))
        self.world.swing = math.radians(-20)
        self.assertEqual(self.go()['state'], 'arrived')

    def test_every_stretch_ends_with_a_gradual_slow_down(self):
        self.connect(World((1.5, 0.)))
        speeds = []
        self.on_wait = lambda: speeds.append(self.robot.c.twist[0])
        self.assertEqual(self.go()['state'], 'arrived')
        stops = [before for before, now in zip(speeds, speeds[1:]) if before and not now]
        self.assertGreater(len(stops), 2)
        self.assertEqual(set(stops), {.03})
        self.assertLessEqual(max(before - now for before, now in zip(speeds, speeds[1:])), .031)

    def test_still_arrives_when_the_slow_down_is_refused(self):
        self.connect(World((1., 0.)))
        send = self.thing.send

        def refuse(**body):
            if body['kind'] == 'move' and body['twist'][0] < .09:
                raise ValueError('Voice action queue is full.')
            return send(**body)
        self.thing.send = refuse
        self.assertEqual(self.go()['state'], 'arrived')

    def test_waits_until_the_body_has_stopped_swaying(self):
        self.connect(World((1., 0.)))
        recovery, swayed_until = self.robot.c.recovery, self.robot.now + 1.5

        def sway():
            swaying = self.robot.now < swayed_until
            recovery.pitch_deg = 6. * math.sin(self.robot.now * 9) if swaying else 0.
            recovery.roll_deg = 0.
        self.on_wait = sway
        self.navigator._settle()
        self.assertGreaterEqual(self.robot.now, swayed_until)
        self.assertLess(self.robot.now, swayed_until + 1.)

    def test_a_fall_ends_the_walk_without_any_further_command(self):
        for sit in (False, True):
            with self.subTest(sit=sit):
                self.robot.setUp()
                self.sounds.clear()
                self.connect(World((1., 0.)))
                fallen, sent, send = [], [], self.thing.send
                self.thing.send = lambda **body: (sent.append((self.robot.now, body['kind'])), send(**body))[1]

                def fall():
                    if self.world.x > .2 and not fallen and not self.robot.access._action_running():
                        fallen.append(self.robot.now)
                        self.robot.c.recovery.phase = 'getup'
                        self.robot.c.recovery.transitions += 1
                    elif fallen and self.robot.now > fallen[0] + 1.8 and self.robot.c.recovery.phase == 'getup':
                        self.robot.c.recovery.phase = 'walk'
                        self.robot.c.recovery.transitions += 1
                self.on_wait = fall
                self.navigator.start(0, sit=sit)
                self.navigator.thread.join(50)
                self.assertEqual(self.navigator.status()['state'], 'fell', self.navigator.status())
                self.assertFalse([kind for at, kind in sent if at > fallen[0]])
                self.assertEqual(self.sounds, [False])

    def test_waits_when_the_duck_sways_before_a_turn(self):
        self.connect(World((1., -.6)))
        send, refused = self.thing.send, []

        def sway(**body):
            if body['kind'] == 'turn' and len(refused) < 3:
                refused.append(body)
                raise ValueError('Motion not ready. Wait a second.')
            return send(**body)
        self.thing.send = sway
        self.assertEqual(self.go()['state'], 'arrived')
        self.assertEqual(len(refused), 3)

    def test_goes_to_the_requested_marker_number(self):
        self.connect(World((1., 0.), marker_id=7))
        self.assertEqual(self.go(marker_id=7.0)['state'], 'arrived')

    def test_obstacle_before_the_marker_ends_the_walk(self):
        self.connect(World((2., 0.)))
        self.on_wait = lambda: setattr(self.world, 'front_mm', (1. - self.world.x) * 1000)
        self.assertEqual(self.go()['state'], 'blocked')
        self.assertLess(self.world.x, .9)
        self.assert_standing_still()

    def test_wall_behind_the_marker_counts_as_arrival(self):
        self.connect(World((1.5, 0.)))
        self.on_wait = lambda: setattr(self.world, 'front_mm', (1.45 - self.world.x) * 1000)
        self.assertEqual(self.go()['state'], 'arrived')

    def test_stop_at_any_moment_prevents_every_later_step(self):
        for waits in (1, 8, 12, 17, 25):
            with self.subTest(waits=waits):
                self.robot.setUp()
                self.sounds.clear()
                self.connect(World((3., 0.)))
                count = 0

                def stop():
                    nonlocal count
                    count += 1
                    if count == waits:
                        self.call('Duck.Stop')
                self.on_wait = stop
                self.assertEqual(self.go()['state'], 'cancelled')
                stopped_at = self.world.x
                self.assert_standing_still()
                self.robot.advance(3.)
                self.assertEqual(self.world.x, stopped_at)
                self.assertEqual(self.sounds, [])

    def test_web_stop_between_steps_ends_the_walk(self):
        self.connect(World((3., 0.)))
        done = []

        def stop():
            if self.world.x > .1 and not self.robot.access._action_running() and not done:
                done.append(self.world.x)
                self.robot.access._stop_motion('stopped in cockpit')
        self.on_wait = stop
        self.assertEqual(self.go()['state'], 'cancelled')
        self.assertEqual(self.world.x, done[0])

    def test_another_command_replaces_the_walk(self):
        self.connect(World((3., 0.)))
        sent = []

        def turn():
            if self.world.x > .1 and not sent:
                sent.append(self.call('Duck.Turn', yaw_rate=.5, seconds=1)[1])
        self.on_wait = turn
        self.assertEqual(self.go()['state'], 'cancelled')
        self.assertEqual(sent[0]['status'], 'success')

    def test_camera_failure_is_reported_and_stops(self):
        self.connect(World((3., 0.)))
        self.navigator.capture = lambda: (_ for _ in ()).throw(ValueError('USB camera did not produce a fresh frame.'))
        result = self.go()
        self.assertEqual((result['state'], result['message']), ('failed', 'USB camera did not produce a fresh frame.'))
        self.assert_standing_still()

    def test_looking_does_not_move_and_bad_numbers_are_refused(self):
        self.connect(World((1., 0.)))
        with patch.object(self.robot.access, 'start_action') as action:
            reply, seen = self.call('Duck.LookForMarker')
            self.assertFalse(reply['isError'])
            self.assertTrue(seen['visible'])
            self.assertAlmostEqual(seen['distance_cm'], 100, delta=10)
            self.assertFalse(self.call('Duck.LookForMarker', marker_id=4)[1]['visible'])
            for bad in (-1, 50, 1.5, 'one', True):
                with self.subTest(bad=bad):
                    self.assertTrue(self.call('Duck.GoToMarker', marker_id=bad)[0]['isError'])
            action.assert_not_called()

    def test_missing_opencv_names_the_installer(self):
        with patch.dict(sys.modules, cv2=None), self.assertRaisesRegex(ValueError, 'install-marker-navigation'):
            MarkerDetector(DEFAULTS)


if __name__ == '__main__':
    unittest.main()
