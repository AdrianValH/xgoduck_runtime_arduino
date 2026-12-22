"""Send Duck to the marker above its charging station when the battery runs low.

Runs in the voice process next to MarkerNavigator, which does the walking and
sits Duck down. Nothing here arms the motors: Duck only leaves by itself when
it is already standing still under balance control.
"""
import json
import os
import threading
import time

from app_paths import DATA

SETTINGS_PATH = DATA / 'go-home.json'
# Automatic trips are off until someone turns them on: Duck may be on a table.
DEFAULTS = dict(auto=False, volts=7.2, marker_id=1)
VOLTS = (6.6, 7.8)          # The controller's own protection sits Duck down at 6.0 V.
RECHARGED_MARGIN_V = .5     # The next automatic trip waits for a real charge.
SETTLE_S = 3.               # Walking pulls the voltage down; let it recover first.
LOW_CONFIRM_S = 10.
MAX_GAP_S = 3.
POLL_S = 1.


def load_settings(path=SETTINGS_PATH):
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        saved = {}
    if not isinstance(saved, dict) or set(saved) - set(DEFAULTS):
        raise ValueError(f'{path.name} has unknown settings.')
    settings = dict(DEFAULTS, **saved)
    if type(settings['auto']) is not bool:
        raise ValueError(f'{path.name}: auto must be true or false.')
    if type(settings['volts']) not in (int, float) or not VOLTS[0] <= settings['volts'] <= VOLTS[1]:
        raise ValueError(f'{path.name}: volts must be {VOLTS[0]} to {VOLTS[1]}.')
    if type(settings['marker_id']) is not int or not 0 <= settings['marker_id'] < 50:
        raise ValueError(f'{path.name}: marker_id must be 0 to 49.')
    return settings


class HomeKeeper:
    def __init__(self, navigator, read_state, *, path=SETTINGS_PATH, tried=False, clock=time.monotonic):
        self.navigator, self.read_state = navigator, read_state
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
            print('[go-home]', exc, flush=True)
        self.volts = None
        self.tried = tried  # Survives chat reconnects, which build a new keeper.
        self._forget()

    def _forget(self):
        self.still_since = self.last_sample = None
        self.low_seconds = 0.

    def status(self):
        with self.lock:
            return dict(auto=self.settings['auto'], go_home_below_v=self.settings['volts'],
                        battery_v=self.volts, already_tried=self.tried, error=self.error)

    def set_auto(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('enabled must be boolean')
        with self.lock:
            settings = dict(self.settings, auto=enabled)
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(settings))
            os.replace(temporary, self.path)
            self.settings, self.error, self.tried = settings, '', False
            self._forget()

    def go(self):
        self.navigator.start(self.settings['marker_id'], sit=True)

    def tick(self):
        """Take one battery sample and leave for home when it stays low."""
        state = self.read_state()
        motion, control = state['motion'], state['control']
        battery = motion.get('battery') or {}
        volts, now = battery.get('voltage_v'), self.clock()
        with self.lock:
            self.volts = volts
            limit = self.settings['volts']
            if volts is not None and volts >= limit + RECHARGED_MARGIN_V:
                self.tried = False
            action = control.get('action') or {}
            still = (self.settings['auto'] and not self.tried and volts is not None and not battery.get('low')
                     and motion['mode'] == 'policy' and control['movement_ready']
                     and control['owner'] not in ('cockpit', 'gamepad') and not self.navigator.active
                     and not any(motion.get('command') or ()) and action.get('state') != 'running'
                     and not control.get('queued_actions'))
            gap = None if self.last_sample is None else now - self.last_sample
            self.last_sample = now
            if not still:
                self.still_since = None  # Keep low_seconds: short walks must not hide a low battery.
                return False
            if self.still_since is None or gap is None or gap > MAX_GAP_S:
                self.still_since = now
                return False
            if now - self.still_since < SETTLE_S:
                return False
            if volts >= limit:
                self.low_seconds = 0.
                return False
            self.low_seconds += gap
            if self.low_seconds < LOW_CONFIRM_S:
                return False
            # One trip per discharge. A failed search must not repeat until the battery is flat.
            self.tried = True
            self._forget()
        print(f'[go-home] battery {volts:.2f} V, walking to the charging station', flush=True)
        self.go()
        return True

    def start(self):
        self.thread = threading.Thread(target=self._run, name='go-home', daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()

    def _run(self):
        logged = ''
        while not self.stop_event.wait(POLL_S):
            try:
                self.tick()
            except Exception as exc:  # Motion restarts are normal; try again next second.
                if str(exc) != logged:
                    logged = str(exc)
                    print('[go-home]', exc, flush=True)
