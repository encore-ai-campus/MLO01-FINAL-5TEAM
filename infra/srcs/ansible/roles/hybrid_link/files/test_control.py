"""Exercise the VM-side lease with a fake systemd service."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


class Controller(unittest.TestCase):
    def setUp(self):
        import control
        self.module = control
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.config = dict(instance_id="i-" + "a" * 17, max_minutes=60)
        self.request = dict(instance_id=self.config['instance_id'], owner='a'*64)
        self.unit = self.enterContext(patch.object(control, "unit"))
        self.status = self.enterContext(patch.object(control, "status", return_value=("inactive", "")))
        self.enterContext(patch.object(control, "probe"))

    def send(self, action, **override):
        self.module.apply(self.folder, self.config, self.request | dict(action=action) | override)

    def test_repeat_and_cleanup(self):
        self.send('claim')
        self.status.side_effect = [('inactive',''), ('active','abc'), ('active','abc'),
                                   ('active','abc'), ('inactive','')]
        self.send('open')
        self.send('open')
        self.send('close')
        self.send('close')
        self.assertEqual([c.args[0] for c in self.unit.call_args_list], ['start','stop'])

    def test_manual_tunnel_not_taken(self):
        self.status.return_value = ('active','other')
        with self.assertRaises(RuntimeError):
            self.send('claim')
        self.send('close')
        self.unit.assert_not_called()

    def test_another_run_cannot_stop_this_link(self):
        self.send('claim')
        with self.assertRaises(RuntimeError):
            self.send('close', owner='b' * 64)
        self.unit.assert_not_called()

    def test_manually_reopened_tunnel_protected(self):
        self.send('claim')
        self.status.side_effect = [('inactive',''), ('active','abc'), ('active','other')]
        self.send('open')
        with self.assertRaises(RuntimeError):
            self.send('close')
        self.unit.assert_called_once_with('start')

    def test_disconnected_link_can_be_reopened(self):
        self.send('claim')
        self.status.side_effect = [('inactive',''), ('active','abc'), ('failed',''), ('active','def')]
        self.send('open')
        self.send('open')
        self.assertEqual([c.args[0] for c in self.unit.call_args_list], ['start','start'])

    def test_reject_other_target_and_unknown_verbs(self):
        for overrides in ({'action':'restart'}, {'instance_id':'i-other'}, {'extra':True}, {'owner':'bad'}):
            with self.assertRaises(ValueError):
                self.module.apply(self.folder, self.config, self.request | dict(action='claim') | overrides)
        self.unit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
