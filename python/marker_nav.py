"""Walk to a printed ArUco marker: look, take one short step, look again.

Runs in the voice process. Every step is an ordinary bounded voice action, so
the motion process keeps its feedback, standing, battery and ToF checks.
"""
from dataclasses import dataclass, replace
import json
import math
import os
import sys
import threading
import time

import numpy as np

from app_paths import DATA, ROOT

DICTIONARY = 'DICT_4X4_50'
MARKER_IDS = 50
OPENCV_DIR = ROOT / 'python/vendor/opencv'  # Filled by tools/install-marker-navigation.sh.
SETTINGS_PATH = DATA / 'marker-navigation.json'
# focal_px is an estimate for a 60 degree wide 640 px image. See docs/marker-navigation.md.
DEFAULTS = dict(marker_mm=150., focal_px=554., stop_mm=350.)
LIMITS = dict(marker_mm=(30., 500.), focal_px=(200., 2000.), stop_mm=(250., 1500.))

# Recordings of a real Duck: below about .08 m/s the legs do not step at all, and every start
# swings the body 10 to 20 degrees right. The gyro heading hold then brings it back in 2 to 3
# seconds, but only while the turn command is zero. So: few long steps, no steering in them, and
# each one starts slightly left of the marker.
WALK_SPEED = .09           # m/s
STEP_SECONDS = (.6, 2.1)  # Shorter ones may not start the legs at all.
# The app stops a voice walk from full speed to zero at once. With rubber soles that tipped a real
# Duck over forwards. Slowing down first halves the forward lean in a physics simulation.
SLOW_DOWN = ((.07, .3), (.05, .3), (.03, .3))  # m/s, seconds
REAL_SPEED, REAL_EXTRA_MM = .12, 8.  # A stretch with slow-down covers m/s x seconds + mm in that simulation.
AIM_LEFT = math.radians(8)     # Start each stretch this far left of the marker, to end up in front of it.
# Allowed error before the first, second and later turns between two stretches,
# so an inexact turn is not repeated forever.
TURN_ABOVE = tuple(math.radians(d) for d in (10, 16, 24))
TURN_RATE = .5             # rad/s, the default voice turning speed in 0.3.11.
TURN_START_S = .5          # Measured on carpet: the first half second hardly turns,
TURN_REAL_RATE = 1.2       # then the body turns at about this many rad/s.
TURN_LIMIT_S = 1.2
TURN_BACKS = 2             # Turns back to the marker by gyro after it left the picture,
TURN_BACK_ABOVE = math.radians(6)  # when it should be further than this from the middle.
SEARCH_ANGLE = math.radians(24)
SEARCH_TURNS = 18          # More than one circle, because turns differ by floor.
NEAR_MM = 700.             # Never turn in full circles closer than this.
NEAR_TILTS = (-.15, .15)   # Neck angles in rad, tried before turning.
NEAR_TURNS = tuple(math.radians(d) for d in (-25, -25, 30, 30, 30, -30))  # Left first: walking swings to the right.
NEAR_ARRIVED_MM = 150.     # Lost this close to the stopping point counts as arrived.
ARRIVE_MARGIN_MM = 50.    # The shortest stretch covers about 80 mm.
OBSTACLE_MM = 200.
# In front of the marker, step sideways until Duck stands on the line straight out from it.
SIDE_ABOVE_MM = 50.
SIDE_STEPS = 3             # At most this many; each one is measured again by the camera.
SIDE_TWIST = (-.03, .1)    # m/s. Without the small backward part Duck also walks forward (simulation).
SIDE_REAL_SPEED, SIDE_EXTRA_MM = .045, 10.  # A sideways step covers m/s x seconds + mm in that simulation.
SIDE_ROOM_MM = 280.        # Only with this much space in front.
SIDE_SECONDS = (.6, 2.4)
SIDE_SEEN_MM = 600.        # Further away one picture does not show the sideways offset well,
SIDE_AGREE_MM = 40.        # and two pictures must agree this well.
SETTLE_SECONDS = .5        # Let the body and the camera buffer settle,
SETTLE_LIMIT_S = 3.        # and wait up to this long until the lean
SETTLE_SPREAD_DEG = 1.5    # changes less than this within SETTLE_SECONDS.
LOOK_FRAMES = 3
TIME_LIMIT_S = 150.
STAND_WAIT_S = 12.
POLL_S = .1
READY_TRIES = 5


def load_settings(path=SETTINGS_PATH):
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        saved = {}
    if not isinstance(saved, dict) or set(saved) - set(DEFAULTS):
        raise ValueError(f'{path.name} has unknown settings.')
    settings = dict(DEFAULTS, **saved)
    for key, (low, high) in LIMITS.items():
        value = settings[key]
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f'{path.name}: {key} must be {low:g} to {high:g}.')
    return settings


@dataclass(frozen=True)
class Sighting:
    distance_mm: float
    bearing: float  # Radians, positive when the marker is to the right.
    side_mm: float | None = None  # How far Duck stands right of the line straight out from the marker.

    def as_dict(self):
        return dict(distance_cm=round(self.distance_mm / 10), bearing_deg=round(math.degrees(self.bearing)))


class MarkerDetector:
    def __init__(self, settings):
        if OPENCV_DIR.is_dir() and str(OPENCV_DIR) not in sys.path:
            sys.path.append(str(OPENCV_DIR))
        try:
            import cv2
        except ImportError as exc:
            raise ValueError('Marker detection is not installed. Run tools/install-marker-navigation.sh.') from exc
        cv2.setNumThreads(1)  # Leave the other cores to motion control.
        parameters = cv2.aruco.DetectorParameters()
        parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, DICTIONARY))
        self.detector = cv2.aruco.ArucoDetector(dictionary, parameters)
        self.settings = settings

    def find(self, image, marker_id):
        """Return the nearest requested marker in a PIL image, or None."""
        gray = np.asarray(image.convert('L'))
        corners, ids, _ = self.detector.detectMarkers(gray)
        if ids is None:
            return None
        # focal_px describes a 640 px wide frame; scale it if the camera falls back.
        focal = self.settings['focal_px'] * gray.shape[1] / 640
        sightings = []
        for quad, found in zip(corners, ids.flatten()):
            if found != marker_id:
                continue
            points = quad.reshape(4, 2)
            # A marker seen from the side looks narrower but keeps its height.
            height = (np.linalg.norm(points[3] - points[0]) + np.linalg.norm(points[2] - points[1])) / 2
            offset = points[:, 0].mean() - gray.shape[1] / 2
            distance = float(focal * self.settings['marker_mm'] / height)
            side = self._side(points, focal, gray.shape) if distance < SIDE_SEEN_MM else None
            sightings.append(Sighting(distance, math.atan2(float(offset), focal), side))
        return min(sightings, key=lambda s: s.distance_mm, default=None)

    def _side(self, points, focal, shape):
        """The marker's nearer edge looks taller; that shows how far beside its middle line the camera is."""
        import cv2
        half = self.settings['marker_mm'] / 2
        square = np.float32([(-half, half, 0), (half, half, 0), (half, -half, 0), (-half, -half, 0)])
        camera = np.float32([(focal, 0, shape[1] / 2), (0, focal, shape[0] / 2), (0, 0, 1)])
        found, rotation, position = cv2.solvePnP(square, points.astype(np.float32), camera, None,
                                                 flags=cv2.SOLVEPNP_IPPE_SQUARE)
        if not found:
            return None
        side = float(-(cv2.Rodrigues(rotation)[0].T @ position)[0, 0])
        return side if math.isfinite(side) else None


class _Ended(Exception):
    """Carries the final state of a run."""
    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


class MarkerNavigator:
    def __init__(self, capture, act, read_state, read_tof, *, detector=None, settings=None,
                 notify=lambda arrived: None, clock=time.monotonic, wait=None):
        self.capture, self.act = capture, act
        self.read_state, self.read_tof = read_state, read_tof
        self.detector, self.settings = detector, settings
        self.notify, self.clock = notify, clock
        self.stop_event = threading.Event()
        self.wait = wait or (lambda seconds: self.stop_event.wait(seconds))
        self.lock = threading.Lock()
        self.thread = None
        self.active = False
        self.falls = None
        self.progress = dict(state='idle')

    def status(self):
        with self.lock:
            return dict(self.progress)

    def _update(self, **changes):
        with self.lock:
            self.progress.update(changes)

    def _prepare(self, marker_id):
        if type(marker_id) is not int or not 0 <= marker_id < MARKER_IDS:
            raise ValueError(f'marker_id must be a whole number from 0 to {MARKER_IDS - 1}.')
        if self.detector is None:
            settings = load_settings()
            self.detector, self.settings = MarkerDetector(settings), settings

    def look(self, marker_id=0):
        """Report what the camera sees now, without moving."""
        self._prepare(marker_id)
        if self.active:
            raise ValueError('Already walking to a marker. GetStatus shows what it sees.')
        seen = self._look(marker_id)
        return dict(visible=seen is not None, marker_id=marker_id, **(seen.as_dict() if seen else {}))

    def start(self, marker_id=0, sit=False):
        """Walk to a marker; with sit, also sit down in front of it."""
        self._prepare(marker_id)
        with self.lock:
            if self.active:
                raise ValueError('Already walking to a marker. Say stop first.')
            self.active = True
            self.stop_event.clear()
            self.progress = dict(state='starting', marker_id=marker_id)
        self.thread = threading.Thread(target=self.run, args=(marker_id, sit), name='marker-navigation', daemon=True)
        self.thread.start()

    def cancel(self, reason):
        # The lock orders this against _step: after cancel returns, no further
        # step can be sent, so a Stop issued next is always the last command.
        with self.lock:
            if self.active and not self.stop_event.is_set():
                self.stop_event.set()
                self.progress.update(state='cancelled', message=reason)

    def run(self, marker_id, sit=False):
        try:
            # App 0.3.11 runs voice audio at normal priority; image search must not disturb it.
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        try:
            try:
                self._navigate(marker_id)
            except _Ended as end:
                if end.state != 'arrived' or not sit:
                    raise
            self._update(state='sitting')
            self._settle()
            self._check_takeover(self._state())
            self._step(kind='sit')
            raise _Ended('arrived', 'Reached the marker and sat down.')
        except _Ended as end:
            state, message = end.state, str(end)
        except Exception as exc:
            state, message = 'failed', str(exc)
        if state != 'fell':
            try:
                self._state()  # A fall can first show up as another error.
            except _Ended as end:
                state, message = end.state, str(end)
            except Exception:
                pass
        with self.lock:
            if not self.stop_event.is_set():
                self.progress.update(state=state, message=message)
            final = dict(self.progress)
            self.active = False
        print('[marker-navigation]', json.dumps(final, ensure_ascii=False), flush=True)
        if final['state'] != 'cancelled':
            try:
                self.notify(final['state'] == 'arrived')
            except Exception as exc:
                print('[marker-navigation] sound:', exc, flush=True)

    def _navigate(self, marker_id):
        self.falls = None  # Getting up at the start is not a fall.
        self.read_tof()  # The first request wakes the sensor cache.
        self._stand()
        self.began = self.clock()
        self.falls = self._falls(self.read_state())
        self._step(kind='head', head=[0., 0., 0., 0.], duration=.5)
        turns, side = 0, -1.
        self.sweep = self.backs = 0  # Searches since the last stretch; only walking counts as progress.
        self.side_steps = 0
        self.marker_yaw, self.turns = None, 0  # Marker direction in the gyro's frame.
        self.expected_mm = math.inf  # Marker distance after the last step, if that went as planned.
        while True:
            if self.clock() - self.began > TIME_LIMIT_S:
                raise _Ended('failed', 'Took too long to reach the marker.')
            self._settle()
            self._check_takeover(self._state())
            seen = self._look(marker_id)
            if seen is None and self.expected_mm < math.inf and self.sweep < len(NEAR_TURNS):
                # It was in view one step ago, so it can only be just outside the picture.
                away = self._bearing_by_gyro()
                if away is not None and abs(away) > TURN_BACK_ABOVE and not self.sweep and self.backs < TURN_BACKS:
                    self.backs += 1
                    self._update(state='searching')
                    self._turn(away)
                    continue
                seen = self._look_up_and_down(marker_id)
                if seen is None:
                    if self.expected_mm - self.settings['stop_mm'] <= NEAR_ARRIVED_MM:
                        raise _Ended('arrived', 'Reached the marker. It is too close to see completely.')
                    self._update(state='searching')
                    self._turn(NEAR_TURNS[self.sweep])
                    self.sweep += 1
                    continue
            if seen is None and self.expected_mm < NEAR_MM:
                # Full circles this close would only walk Duck into things.
                raise _Ended('lost', f'Lost sight of the marker about {self.expected_mm / 10:.0f} cm away.')
            if seen is None:
                if turns == SEARCH_TURNS:
                    raise _Ended('not_found', 'Looked all around but could not see the marker.')
                turns += 1
                self._update(state='searching')
                self._turn(side * SEARCH_ANGLE)
                continue
            turns = 0
            self.expected_mm = seen.distance_mm
            yaw = self._yaw()
            self.marker_yaw = None if yaw is None else yaw - seen.bearing
            if seen.bearing:
                side = math.copysign(1., seen.bearing)
            self._update(state='walking', **seen.as_dict())
            self._approach(seen)

    def _approach(self, seen):
        stop = self.settings['stop_mm']
        remaining = seen.distance_mm - stop
        front = (self.read_tof().get('front') or {})
        clear = front.get('front_distance_mm') if front.get('available') else None
        self._update(distance_sensor=clear is not None)
        side = seen.side_mm
        print('[marker-navigation] sees', json.dumps(dict(
            seen.as_dict(), side_cm=None if side is None else round(side / 10),
            front_cm=None if clear is None else round(clear / 10))), flush=True)
        # The marker usually hangs on something the distance sensor also sees.
        at_marker = clear is not None and clear <= stop + ARRIVE_MARGIN_MM and remaining < 200
        # A sideways step may end a little further away; that is no reason to walk again.
        arrived = remaining <= ARRIVE_MARGIN_MM or at_marker or self.side_steps and remaining < 200
        off = seen.bearing if arrived else seen.bearing - AIM_LEFT
        if abs(off) > TURN_ABOVE[min(self.turns, len(TURN_ABOVE) - 1)]:
            self._turn(off)
            if not arrived or self._can_step_aside(seen, clear) and self.turns < len(TURN_ABOVE):
                return
        elif arrived and self._can_step_aside(seen, clear):
            self._step_aside(seen)
            return
        if arrived:
            raise _Ended('arrived', 'Reached the marker.')
        self.turns = self.sweep = self.backs = 0
        if clear is not None:
            if clear < OBSTACLE_MM:
                raise _Ended('blocked', f'Something is {clear / 10:.0f} cm ahead.')
            remaining = min(remaining, clear - OBSTACLE_MM / 2)
        seconds = min(STEP_SECONDS[1], max(STEP_SECONDS[0], (remaining - REAL_EXTRA_MM) / 1000 / REAL_SPEED))
        self.path = []
        self._step(kind='move', twist=[WALK_SPEED, 0., 0.], duration=seconds,
                   then=[dict(kind='move', twist=[speed, 0., 0.], duration=slow) for speed, slow in SLOW_DOWN])
        self._expect(seen, REAL_SPEED * seconds * 1000 + REAL_EXTRA_MM)

    def _can_step_aside(self, seen, clear):
        return (seen.side_mm is not None and abs(seen.side_mm) > SIDE_ABOVE_MM
                and self.side_steps < SIDE_STEPS and min(seen.distance_mm, clear or math.inf) >= SIDE_ROOM_MM)

    def _step_aside(self, seen):
        self.side_steps += 1
        self.turns = self.sweep = self.backs = 0
        seconds = min(SIDE_SECONDS[1], max(SIDE_SECONDS[0], (abs(seen.side_mm) - SIDE_EXTRA_MM) / 1000 / SIDE_REAL_SPEED))
        back, side = SIDE_TWIST[0], math.copysign(SIDE_TWIST[1], seen.side_mm)  # Right of the line: step to the left.
        self.path = []
        self._step(kind='move', twist=[back, side, 0.], duration=seconds,
                   then=[dict(kind='move', twist=[back * part, side * part, 0.], duration=.3) for part in (.75, .5, .25)])
        self._expect(seen, 0., math.copysign(SIDE_REAL_SPEED * seconds * 1000 + SIDE_EXTRA_MM, side))

    def _expect(self, seen, walked, left=0.):
        """Work out where the marker should be after a stretch that swung to one side."""
        path = [yaw for age, yaw in self.path if age > TURN_START_S and yaw is not None]
        if self.marker_yaw is None or not path:
            self.expected_mm = seen.distance_mm - walked
            return
        cos, sin = (sum(map(f, path)) / len(path) for f in (math.cos, math.sin))
        x = seen.distance_mm * math.cos(self.marker_yaw) - walked * cos + left * sin
        y = seen.distance_mm * math.sin(self.marker_yaw) - walked * sin - left * cos
        self.expected_mm, self.marker_yaw = math.hypot(x, y), math.atan2(y, x)

    def _turn(self, bearing):
        self.turns += 1
        seconds = min(TURN_LIMIT_S, TURN_START_S + abs(bearing) / TURN_REAL_RATE)
        self._step(kind='turn', twist=[0., 0., -math.copysign(TURN_RATE, bearing)], duration=seconds)

    def _yaw(self, state=None):
        """Gyro heading in radians, positive to the left; None while it is not known."""
        hold = ((state or self._state()).get('motion') or {}).get('heading_hold') or {}
        yaw = hold.get('yaw_deg')
        return math.radians(yaw) if type(yaw) in (int, float) and math.isfinite(yaw) else None

    def _bearing_by_gyro(self):
        """Where the marker should be now, from the walk and turns since it was last seen."""
        yaw = self._yaw()
        if yaw is None or self.marker_yaw is None:
            return None
        away = math.remainder(yaw - self.marker_yaw, 2 * math.pi)
        # The gyro heading restarts at zero after a fall or an interruption.
        return away if abs(away) < math.radians(75) else None

    @staticmethod
    def _falls(state):
        """Falls and recoveries so far, or None while it is not known."""
        return ((state.get('motion') or {}).get('recovery') or {}).get('transitions')

    def _state(self):
        """Read the robot state; a fall since the start of the walk ends the walk."""
        state = self.read_state()
        falls = self._falls(state)
        if self.falls is not None and falls is not None and falls != self.falls:
            raise _Ended('fell', 'Fell over, so the walk was stopped. Check the floor and the feet before trying again.')
        return state

    def _settle(self):
        """Wait until the body has stopped swaying, so the next command cannot add to a sway."""
        began, leans = self.clock(), []
        while True:
            self._pause(POLL_S)
            now = self.clock()
            recovery = (self._state().get('motion') or {}).get('recovery') or {}
            leans = [(at, lean) for at, lean in leans if now - at <= SETTLE_SECONDS]
            leans.append((now, [recovery.get('pitch_deg') or 0., recovery.get('roll_deg') or 0.]))
            still = all(max(axis) - min(axis) <= SETTLE_SPREAD_DEG for axis in zip(*(lean for _, lean in leans)))
            if now - began >= SETTLE_LIMIT_S or now - began >= SETTLE_SECONDS and still:
                return

    def _stand(self):
        if not self.read_state()['control']['movement_ready']:
            self._step(kind='stand')
        self._wait_steady()

    def _wait_steady(self):
        deadline = self.clock() + STAND_WAIT_S
        while True:
            control = self._state()['control']
            if control['movement_ready']:
                return
            if self.clock() > deadline:
                raise _Ended('failed', 'Could not stand steadily. ' + control['movement_block_reason'])
            self._pause(POLL_S)

    def _look(self, marker_id):
        """Two of three frames must agree, so one false match cannot steer."""
        previous = None
        for _ in range(LOOK_FRAMES):
            _, image = self.capture()
            seen = self.detector.find(image, marker_id)
            if seen and previous and abs(seen.bearing - previous.bearing) < math.radians(10):
                if (seen.side_mm is None or previous.side_mm is None
                        or abs(seen.side_mm - previous.side_mm) > SIDE_AGREE_MM):
                    seen = replace(seen, side_mm=None)
                return seen
            previous = seen or previous
        return None

    def _look_up_and_down(self, marker_id):
        seen = None
        for tilt in NEAR_TILTS:
            self._step(kind='head', head=[tilt, 0., 0., 0.], duration=.5)
            self._settle()
            seen = self._look(marker_id)
            if seen:
                break
        self._step(kind='head', head=[0., 0., 0., 0.], duration=.5)
        return seen

    def _check_takeover(self, state):
        control = state['control']
        cancelled = control.get('last_cancel_at')
        if control['owner'] in ('cockpit', 'gamepad') or cancelled is not None and cancelled > self.began:
            raise _Ended('cancelled', 'Stopped because another control took over.')

    def _pause(self, seconds):
        self.wait(seconds)
        if self.stop_event.is_set():
            raise _Ended('cancelled', 'Stopped.')

    def _step(self, then=(), **body):
        """Send one action, and any that follow without a pause, and wait until the last one ended."""
        for tries_left in reversed(range(READY_TRIES)):
            if body['kind'] in ('move', 'turn', 'head'):
                self._wait_steady()
            with self.lock:
                if self.stop_event.is_set():
                    raise _Ended('cancelled', 'Stopped.')
                try:
                    reply = self.act(**body)
                except ValueError as exc:
                    # Duck may sway between the check and the command.
                    if not tries_left or 'Motion not ready' not in str(exc):
                        raise
                else:
                    if reply['status'] not in ('blocked', 'completed'):
                        try:
                            for following in then:
                                reply = self.act(**following)  # The motion process queues these.
                        except Exception as exc:  # Stopping without them is still a stop.
                            print('[marker-navigation] slow-down:', exc, flush=True)
                    break
            self._pause(POLL_S)
        if reply['status'] == 'blocked':
            raise _Ended('blocked', reply['reason'])
        if reply['status'] == 'completed':
            return
        began = self.clock()
        deadline = began + body.get('duration', 0) + sum(part['duration'] for part in then) + STAND_WAIT_S
        while self.clock() < deadline:
            self._pause(POLL_S)
            state = self._state()
            control = state['control']
            if body['kind'] == 'move':
                self.path.append((self.clock() - began, self._yaw(state)))
            jobs = [control.get('action'), *control.get('recent_actions', [])]
            job = next((j for j in jobs if j and j['id'] == reply['action_id']), None)
            if job and job['state'] == 'completed':
                return
            if job and job['state'] in ('blocked', 'cancelled', 'failed'):
                raise _Ended(job['state'], job.get('reason') or 'The step did not finish.')
        raise _Ended('failed', 'The step did not finish in time.')
