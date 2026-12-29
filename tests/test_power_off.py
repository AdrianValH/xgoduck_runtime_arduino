"""Voice shutdown through the real motion gate, and its host script with stand-in system tools."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python'), str(ROOT / 'python/vendor/luwu_os/apps/voice_chat'), str(ROOT / 'tests')]
import test_voice_motion as voice
from duck_thing import DuckThing
from iot.thing import ThingManager
from local_ipc import JsonServer
from mcp_server import McpServer
from power_off import PowerOff
from voice_application import application_type

SCRIPT = ROOT / 'tools/power-off/xgoduck-power-off.sh'


class PowerOffTest(unittest.TestCase):
    def setUp(self):
        self.robot = voice.VoiceMotionTest()
        self.robot.setUp()
        self.addCleanup(self.robot.doCleanups)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.request = Path(folder.name) / 'power-off/request'
        self.request.parent.mkdir()
        self.on_wait, self.sounds, self.order = None, [], []
        robot = self.robot

        def state():
            return dict(motion=robot.c.status(), control=robot.access.state())

        def dispatch(method, path, body):
            if path == '/action':
                self.order.append(body['kind'])
                return robot.access.start_action(**body)
            return state()

        def wait(seconds):
            robot.advance(seconds)
            if self.on_wait:
                self.on_wait()
            if self.request.exists():
                self.order.append('request')
                self.request.unlink()

        server = JsonServer(0, 'test-token', dispatch)
        server.start()
        self.addCleanup(server.close)
        self.power = PowerOff(state, lambda **body: self.thing.send(**body), self.sounds.append,
                              request=self.request, clock=lambda: robot.now, wait=wait)
        self.navigator = Mock(status=lambda: {}, active=False)
        self.thing = DuckThing(server.server.server_port, 'test-token', session=101, clock=lambda: robot.now,
                               navigator=self.navigator, power=self.power)
        manager = ThingManager()
        manager.add_thing(self.thing)
        self.mcp = McpServer(manager)

    def call(self, name):
        return self.mcp.handle_message({'id': 1, 'method': 'tools/call',
                                        'params': {'name': name, 'arguments': {}}})['result']

    def confirm(self):
        self.power.heard()
        self.assertIn('NOT shutting down', self.call('Duck.ShutDown')['content'][0]['text'])
        self.power.heard()
        self.assertIn('Goodbye', self.call('Duck.ShutDown')['content'][0]['text'])
        self.power.thread.join(20)
        self.assertFalse(self.power.thread.is_alive())

    def test_sits_releases_the_motors_and_only_then_asks_the_host(self):
        self.confirm()
        self.assertEqual(self.order, ['stop', 'sit', 'torque_off', 'request'])
        self.assertEqual(self.robot.c.mode, 'off')
        self.navigator.cancel.assert_called()
        # In this test the App survives the request, so Duck reports the problem.
        self.assertEqual((self.power.status()['state'], self.sounds), ('failed', ['alarm']))

    def test_the_agent_cannot_confirm_for_the_user(self):
        self.power.heard()
        for _ in range(3):
            self.assertIn('NOT shutting down', self.call('Duck.ShutDown')['content'][0]['text'])
        self.assertIsNone(self.power.thread)

    def test_a_late_answer_is_asked_again(self):
        self.call('Duck.ShutDown')
        self.robot.advance(61)
        self.power.heard()
        self.assertIn('NOT shutting down', self.call('Duck.ShutDown')['content'][0]['text'])
        self.assertIsNone(self.power.thread)

    def test_another_command_withdraws_the_question(self):
        self.call('Duck.ShutDown')
        self.call('Duck.Stop')
        self.power.heard()
        self.assertIn('NOT shutting down', self.call('Duck.ShutDown')['content'][0]['text'])

    def test_stop_ends_it_at_any_point_before_the_request(self):
        for state in ('sitting', 'releasing_motors'):
            with self.subTest(state):
                self.setUp()

                def stop():
                    if self.power.status()['state'] == state:
                        self.on_wait = None
                        self.call('Duck.Stop')
                self.on_wait = stop
                self.confirm()
                self.assertEqual(self.power.status()['state'], 'cancelled')
                self.assertNotIn('request', self.order)

    def test_a_duck_that_cannot_sit_keeps_its_motors(self):
        self.robot.c.recovery.phase, self.robot.c.recovery.angle_deg = 'getup', 70
        self.confirm()
        self.assertEqual(self.power.status()['state'], 'failed')
        self.assertIn('Could not sit down', self.power.status()['message'])
        self.assertNotIn('torque_off', self.order)
        self.assertNotIn('request', self.order)

    def test_released_motors_need_no_sit(self):
        self.robot.c.mode, self.robot.c.feedback.enabled = 'off', False
        self.confirm()
        self.assertEqual(self.order, ['torque_off', 'request'])

    def test_refuses_without_the_host_service(self):
        self.request.parent.rmdir()
        self.assertIn('not set up', self.call('Duck.ShutDown')['content'][0]['text'])

    def test_recognized_speech_is_counted(self):
        base = type('Base', (), {'_on_incoming_json': lambda self, data: None})
        app = object.__new__(application_type(base, Mock(power=self.power)))
        app.duck_sounds = Mock()
        app._on_incoming_json({'type': 'stt', 'text': 'yes'})
        app._on_incoming_json({'type': 'tts', 'text': 'Shall I shut down?'})
        self.assertEqual(self.power.heard_count, 1)


class HostScriptTest(unittest.TestCase):
    def run_script(self, *, readonly=True, age=0, request=True):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            log, mounts, path = folder / 'log', folder / 'mounts', folder / 'request'
            mounts.write_text('/dev/root / ext4 %s,relatime 0 0\ntmpfs /run tmpfs rw 0 0\n' % ('ro' if readonly else 'rw'))
            if request:
                path.write_text('power off\n')
                os.utime(path, (path.stat().st_mtime - age,) * 2)
            for tool in ('systemctl', 'journalctl', 'aplay', 'sync', 'sleep'):
                stub = folder / 'bin' / tool
                stub.parent.mkdir(exist_ok=True)
                stub.write_text(f'#!/bin/sh\necho {tool} "$@" >> {log}\n')
                stub.chmod(0o755)
            result = subprocess.run(['bash', str(SCRIPT), str(path)], capture_output=True, text=True, timeout=20,
                env=dict(os.environ, PATH=f'{folder}/bin:' + os.environ['PATH'], MOUNTS=str(mounts), SYSRQ=str(folder / 'sysrq')))
            self.assertFalse(path.exists())
            return result, log.read_text() if log.exists() else ''

    def test_stops_the_app_and_never_powers_off(self):
        result, log = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Safe to switch off', result.stdout)
        self.assertLess(log.index('systemctl stop'), log.index('journalctl'))
        self.assertNotIn('poweroff', log)
        self.assertNotIn('reboot', log)

    def test_halts_instead_of_claiming_safety(self):
        result, log = self.run_script(readonly=False)
        self.assertNotIn('Safe to switch off', result.stdout)
        self.assertIn('systemctl --no-block halt', log)
        self.assertNotIn('reboot', log)

    def test_old_or_missing_requests_do_nothing(self):
        for options in (dict(age=300), dict(request=False)):
            with self.subTest(options):
                self.assertEqual(self.run_script(**options)[1], '')


if __name__ == '__main__':
    unittest.main()
