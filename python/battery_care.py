"""Estimate the battery level, ask for a charge, and sit down or go home in time.

Runs in the voice process. Nothing here arms the motors: Duck only sits or
leaves by itself when it is already standing still under balance control. The
controller's own protection (6.6 V in app 0.3.10) stays in charge below all of this.
"""
from collections import deque
import json
import os
import threading
import time

from app_paths import DATA

SETTINGS_PATH = DATA / 'battery.json'
# Automatic trips are off until someone turns them on: Duck may be on a table.
DEFAULTS = dict(auto_go_home=False, marker_id=1, offset_v=0.)
CALL_PERCENT, SIT_PERCENT = 20, 15
HOME_PERCENT = 30           # Walking sags the voltage: leave well before the 6.6 V protection can stop the trip.
RECHARGED_PERCENT = 50      # Far above 20 so that a resting battery cannot repeat the calls.
# Two typical 18650 cells in series under a light load, with 0 % where the app
# releases the motors. Real packs differ; the
# servos also report voltage in 0.1 V steps, so treat the result as about +-10 %.
CURVE = ((6.6, 0), (6.88, 10), (7.15, 20), (7.28, 30), (7.36, 40), (7.42, 50),
         (7.5, 60), (7.6, 70), (7.84, 80), (8.09, 90), (8.33, 100))
MOTORS_OFF_RISE_V = .1      # Without servo load the same battery reads higher.
SETTLE_S = 3.               # Walking pulls the voltage down; let it recover first.
WINDOW_S = 30.
MIN_SAMPLES = 10
MAX_GAP_S = 3.
POLL_S = 1.


def percent(volts):
    if volts <= CURVE[0][0]:
        return 0.
    for (low_v, low), (high_v, high) in zip(CURVE, CURVE[1:]):
        if volts <= high_v:
            return low + (high - low) * (volts - low_v) / (high_v - low_v)
    return 100.


def load_settings(path=SETTINGS_PATH):
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        saved = {}
    if not isinstance(saved, dict) or set(saved) - set(DEFAULTS):
        raise ValueError(f'{path.name} has unknown settings.')
    settings = dict(DEFAULTS, **saved)
    if type(settings['auto_go_home']) is not bool:
        raise ValueError(f'{path.name}: auto_go_home must be true or false.')
    if type(settings['offset_v']) not in (int, float) or not -.5 <= settings['offset_v'] <= .5:
        raise ValueError(f'{path.name}: offset_v must be -0.5 to 0.5.')
    if type(settings['marker_id']) is not int or not 0 <= settings['marker_id'] < 50:
        raise ValueError(f'{path.name}: marker_id must be 0 to 49.')
    return settings


class BatteryCare:
    def __init__(self, navigator, read_state, act, say, *, previous=None, path=SETTINGS_PATH, clock=time.monotonic):
        self.navigator, self.read_state, self.act, self.say = navigator, read_state, act, say
        self.path, self.clock = path, clock
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.error = ''
        try:
            self.settings = load_settings(path)
        except (OSError, ValueError) as exc:
            # A damaged file must not stop voice chat, and must not start a walk.
            self.settings, self.error = dict(DEFAULTS), str(exc)
            print('[battery]', exc, flush=True)
        # What was already done on this discharge: call, home, sit, beg. It
        # survives chat reconnects, which build a new BatteryCare.
        self.done = set(previous.done) if previous is not None else set()
        self.volts = self.level = None
        self.samples = deque()
        self.still_since = self.last_tick = None
        self.going_home = self.reminded = False

    def status(self):
        """Battery part of the replies that the voice agent reads."""
        with self.lock:
            level = self.level
            result = dict(level=None if level is None else round(level), estimated=True, unit='percent',
                          voltage_v=None if self.volts is None else round(self.volts, 1),
                          auto_go_home=self.settings['auto_go_home'])
            if level is None:
                result['message'] = 'No reading yet. It needs about 15 seconds of standing or sitting still.'
            if self.error:
                result['error'] = self.error
            return result

    def set_auto(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('enabled must be boolean')
        with self.lock:
            settings = dict(self.settings, auto_go_home=enabled)
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(settings))
            os.replace(temporary, self.path)
            self.settings, self.error = settings, ''
            self.done.discard('home')

    def go_home(self):
        self.navigator.start(self.settings['marker_id'], sit=True)

    def remind(self):
        """Take over the app's own charge reminder, whose playback ends the chat and any walk."""
        if self.thread is None or not self.thread.is_alive() or self.stop_event.is_set():
            return False
        self.reminded = True
        return True

    def _sample(self, motion, moving):
        battery, now = motion.get('battery') or {}, self.clock()
        volts = battery.get('voltage_v')
        gap = None if self.last_tick is None else now - self.last_tick
        self.last_tick = now
        self.volts = volts
        if moving or volts is None:
            self.still_since = None
            return
        if self.still_since is None or gap is None or gap > MAX_GAP_S:
            self.still_since = now
        if now - self.still_since < SETTLE_S:
            return
        # Every servo rounds to 0.1 V on its own, so their mean is finer than the bus median.
        servos = list((motion.get('servo_voltage_v') or {}).values())
        value = sum(servos) / len(servos) if len(servos) >= 5 else volts
        self.samples.append((now, value + self.settings['offset_v'] - (0 if motion.get('enabled') else MOTORS_OFF_RISE_V)))
        while now - self.samples[0][0] > WINDOW_S:
            self.samples.popleft()
        if len(self.samples) >= MIN_SAMPLES:
            self.level = percent(sum(v for _, v in self.samples) / len(self.samples))

    def tick(self):
        """Take one reading and do at most one thing about it. Returns what was done."""
        state = self.read_state()
        motion, control = state['motion'], state['control']
        busy = ((control.get('action') or {}).get('state') == 'running' or bool(control.get('queued_actions'))
                or self.navigator.active)
        with self.lock:
            self._sample(motion, busy or any(motion.get('command') or ()))
            level, auto = self.level, self.settings['auto_go_home']
            if level is not None and level >= RECHARGED_PERCENT:
                self.done.clear()
        # In protection the controller plays its own warning, sits and releases the motors.
        if (motion.get('battery') or {}).get('low'):
            return None
        if self.reminded:
            if not self.done & {'call', 'beg'}:
                self._speak('call', 'need-charge')
            self.reminded = False
        if level is None or busy:
            return None
        if self.going_home:
            self.going_home = False
            if self.navigator.status()['state'] == 'arrived':
                self.done.add('sit')
                return self._speak('beg', 'charge-me')
        if level > (HOME_PERCENT if auto else CALL_PERCENT):
            return None
        if 'call' not in self.done:
            return self._speak('call', 'need-charge')
        free = (motion['mode'] == 'policy' and control['movement_ready'] and not any(motion.get('command') or ())
                and control['owner'] not in ('cockpit', 'gamepad'))
        if auto and free and not self.done & {'home', 'sit'}:
            self.done.add('home')  # One trip per discharge: a failed search must not repeat until flat.
            self.going_home = True
            print(f'[battery] about {level:.0f} %, walking to the charging station', flush=True)
            self.go_home()
            return 'home'
        if level > SIT_PERCENT:
            return None
        if free and 'sit' not in self.done:
            self.act(kind='sit')
            self.done.add('sit')
            print(f'[battery] about {level:.0f} %, sitting down', flush=True)
            return 'sit'
        if 'beg' not in self.done:
            return self._speak('beg', 'charge-me')
        return None

    def _speak(self, name, clip):
        self.say(clip)  # Raises while the speaker is busy; the next tick tries again.
        self.done.add(name)
        return name

    def start(self):
        self.thread = threading.Thread(target=self._run, name='battery-care', daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()

    def _run(self):
        logged = ''
        while not self.stop_event.wait(POLL_S):
            try:
                self.tick()
            except Exception as exc:  # Motion restarts and a busy speaker are normal; try again next second.
                if str(exc) != logged:
                    logged = str(exc)
                    print('[battery]', exc, flush=True)
