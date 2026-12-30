"""Use synthetic mailboxes and a spawned Python callback. No solver is required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from baram_mcp.native import Refused
from baram_mcp.resident import Mailbox, ResidentHost, doc, lock, save
from baram_mcp.supervisor import ResidentSupervisor, _child


def _synthetic_point(angle, speed, cancelled):
    return dict(ok=not cancelled(), solver_converged=True, last_step=7)


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sup = ResidentSupervisor(self.root, dict)
        self.state = dict(ResidentHost(self.root, dict).state, timestamp=time.time())
        self.record = self.root/'host.json'

    def failed(self, attempt, stop, interval):
        save(self.record, dict(self.state, supervisor_attempt=attempt))
        return 1

    def test_child_shutdown_records_offline(self):
        stop = threading.Event()
        stop.set()
        _child(self.root, dict, 'first', stop, .05)
        self.assertEqual(doc(self.record)['phase'], 'offline')
        self.assertEqual(doc(self.record)['supervisor_attempt'], 'first')

    def test_normal_stop_and_duplicate(self):
        with patch.object(self.sup, '_watch', return_value=0) as watch:
            for name in ('supervisor.lock', 'owner.lock', 'client.lock'):
                with lock(self.root/name), self.assertRaises(Refused):
                    self.sup.serve()
            self.sup.serve()
            watch.assert_called_once()

    def test_idle_retry_limit(self):
        with patch('baram_mcp.supervisor._BACKOFF', (0, 0, 0)), patch.object(
                self.sup, '_watch', side_effect=self.failed) as watch:
            with self.assertRaises(Refused):
                self.sup.serve()
            self.assertEqual(watch.call_count, 4)
            self.assertEqual(len({call.args[0] for call in watch.call_args_list}), 4)

    def test_no_retry_for_unverified_or_active(self):
        for fields in (dict(active='a'*24), dict(phase='running'), dict(timestamp=0),
                       dict(phase='offline'), dict(supervisor_attempt='other'),
                       dict(last_request='a'*24), dict(probe=dict(ready=False))):
            self.record.unlink(missing_ok=True)
            def failed(attempt, stop, interval):
                state = dict(self.state, supervisor_attempt=attempt)
                state.update(fields)
                save(self.record, state)
                return 1
            with self.subTest(fields=fields), patch.object(self.sup, '_watch', side_effect=failed) as watch:
                with self.assertRaises(Refused):
                    self.sup.serve()
                watch.assert_called_once()

    def test_last_receipt_must_be_settled(self):
        key = 'c'*24
        self.state['last_request'] = key
        for phase in ('running', 'needs_review'):
            self.record.unlink(missing_ok=True)
            save(self.root/(key+'.json'), dict(request_id=key, session=self.state['session'], phase=phase))
            with self.subTest(phase=phase), patch.object(self.sup, '_watch', side_effect=self.failed) as watch:
                with self.assertRaises(Refused):
                    self.sup.serve()
                watch.assert_called_once()

    def test_no_replay_while_waiting(self):
        stop = threading.Event()
        request = self.root/'request.json'
        def pending(delay):
            save(request, dict(pending=True))
            return False
        with patch.object(self.sup, '_watch', side_effect=self.failed) as watch, patch.object(
                stop, 'wait', side_effect=pending):
            with self.assertRaises(Refused):
                self.sup.serve(stop)
            watch.assert_called_once()
            self.assertEqual(doc(request), dict(pending=True))

    def test_stop_during_backoff(self):
        stop = threading.Event()
        with patch.object(self.sup, '_watch', side_effect=self.failed) as watch, patch.object(
                stop, 'wait', return_value=True) as wait:
            self.sup.serve(stop)
            watch.assert_called_once()
            wait.assert_called_once_with(1)

    def test_no_launch_when_pending(self):
        for name in ('request.json', 'cancel.json', 'stop.json'):
            path = self.root/name
            save(path, dict(pending=True))
            with self.subTest(name=name), patch.object(self.sup, '_watch') as watch:
                with self.assertRaises(Refused):
                    self.sup.serve()
                watch.assert_not_called()
                self.assertEqual(doc(path), dict(pending=True))
            path.unlink()

    def test_spawn_request_and_stop(self):
        supervisor = ResidentSupervisor(self.root, _synthetic_point)
        stop = threading.Event()
        mail = Mailbox(self.root)
        errors = []

        def serve():
            try:
                supervisor.serve(stop, interval=.05)
            except Exception as exc:
                errors.append(exc)

        def wait_for(predicate):
            deadline = time.monotonic() + 20
            while not predicate():
                self.assertTrue(thread.is_alive(), errors)
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.05)

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            wait_for(lambda: mail.status()['ready'])
            key = mail.submit([0], [12], True)['request_id']
            wait_for(lambda: mail.receipt(key)['phase'] == 'completed')
            self.assertEqual(mail.receipt(key)['points'][0]['last_step'], 7)
        finally:
            stop.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(mail.status()['health'], 'offline')
