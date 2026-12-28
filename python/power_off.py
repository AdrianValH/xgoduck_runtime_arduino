"""Get Duck ready for its power switch by voice: ask first, sit, release the motors, close the storage.

Runs in the voice process inside the App container, which cannot close the
board's storage. It leaves a request file for the small host service that
tools/install-power-off.sh adds. Without that service, nothing starts.
"""
import json
import threading
import time

from app_paths import DATA

REQUEST = DATA / 'power-off/request'  # The installer creates the folder and watches this file.
CONFIRM_S = 60.
SIT_WAIT_S = 12.
SIT_SETTLE_S = 1.5      # Same pause as the controller's own low-battery sit.
GOODBYE_S = 6.          # Let the voice agent finish its sentence before the App stops.
HOST_WAIT_S = 60.
POLL_S = .2


class _Ended(Exception):
    pass


class PowerOff:
    def __init__(self, read_state, act, say, *, request=REQUEST, clock=time.monotonic, wait=None):
        self.read_state, self.act, self.say = read_state, act, say
        self.request, self.clock = request, clock
        self.stop_event = threading.Event()
        self.wait = wait or self.stop_event.wait
        self.lock = threading.Lock()
        self.heard_count = 0
        self.asked = None       # (utterances heard, time) when Duck asked for confirmation.
        self.active = False
        self.thread = None
        self.progress = dict(state='idle')

    def status(self):
        with self.lock:
            return dict(self.progress)

    def heard(self):
        """Count what people say, so that the agent cannot answer its own question."""
        with self.lock:
            self.heard_count += 1

    def shut_down(self):
        """The first call only asks. A second one, after the user spoke again, starts it."""
        with self.lock:
            if self.active:
                return dict(self.progress, message='Already shutting down.')
            if not self.request.parent.is_dir():
                raise ValueError('Shutdown by voice is not set up on this Duck. Run tools/install-power-off.sh once.')
            now = self.clock()
            if self.asked is None or now - self.asked[1] > CONFIRM_S:
                self.asked = None
            if self.asked is None or self.heard_count == self.asked[0]:
                self.asked = self.asked or (self.heard_count, now)
                return dict(state='confirm', message='NOT shutting down yet. Ask the user "Shall I shut down?" and wait. '
                                                     'Call ShutDown again only if they say yes.')
            self.asked = None
            self.active = True
            self.stop_event.clear()
            self.progress = dict(state='starting')
        self.thread = threading.Thread(target=self.run, name='power-off', daemon=True)
        self.thread.start()
        return dict(state='starting', message='Shutting down now. Say only: "Goodbye. Wait until I say that you can '
                                              'switch me off."')

    def cancel(self, reason='Stopped.'):
        # The lock orders this against the request file: after cancel returns,
        # either shutdown was already requested or it never will be.
        with self.lock:
            self.asked = None
            if self.active and self.progress['state'] != 'closing_storage':
                self.stop_event.set()
                self.progress = dict(state='cancelled', message=reason)

    def run(self):
        try:
            self._sit()
            self._update('releasing_motors')
            self._act(kind='torque_off')
            self._pause(GOODBYE_S)
            with self.lock:
                if self.stop_event.is_set():
                    raise _Ended('Stopped.')
                self.request.write_text('power off\n')
                self.progress = dict(state='closing_storage')
            print('[power-off] requested', flush=True)
            deadline = self.clock() + HOST_WAIT_S
            while self.clock() < deadline:
                self.wait(1.)
            self.request.unlink(missing_ok=True)
            raise _Ended('The storage was not closed, so do not switch Duck off yet. Restart the board and try again.')
        except Exception as exc:
            with self.lock:
                if not self.stop_event.is_set():
                    self.progress = dict(state='failed', message=str(exc))
                final = dict(self.progress)
                self.active = False
        print('[power-off]', json.dumps(final), flush=True)
        if final['state'] == 'failed':
            try:
                self.say('alarm')
            except Exception as exc:
                print('[power-off] sound:', exc, flush=True)

    def _update(self, state):
        with self.lock:
            if self.stop_event.is_set():
                raise _Ended('Stopped.')
            self.progress = dict(state=state)

    def _pause(self, seconds):
        self.wait(seconds)
        if self.stop_event.is_set():
            raise _Ended('Stopped.')

    def _act(self, **body):
        with self.lock:
            if self.stop_event.is_set():
                raise _Ended('Stopped.')
            return self.act(**body)

    def _sit(self):
        """Released motors let a standing Duck fall, so go on only when it sits or is already loose."""
        def seated(motion):
            return (motion.get('sitstand') or {}).get('phase') == 'sit'
        motion = self.read_state()['motion']
        if not motion.get('enabled'):
            return
        self._update('sitting')
        help_text = ' Hold Duck, say "release the motors", then ask to shut down again.'
        if not seated(motion):
            try:
                self._act(kind='stop')
                self._act(kind='sit')
            except ValueError as exc:
                raise _Ended(f'Could not sit down: {exc}{help_text}') from exc
            deadline = self.clock() + SIT_WAIT_S
            while not seated(motion):
                if self.clock() > deadline:
                    raise _Ended('Could not sit down.' + help_text)
                self._pause(POLL_S)
                motion = self.read_state()['motion']
        self._pause(SIT_SETTLE_S)
        motion = self.read_state()['motion']
        if motion.get('enabled') and not seated(motion):
            raise _Ended('Could not stay seated.' + help_text)
