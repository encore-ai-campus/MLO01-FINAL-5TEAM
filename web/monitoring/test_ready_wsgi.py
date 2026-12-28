import unittest
from unittest.mock import Mock, patch

from monitoring import ready_wsgi


class GateTests(unittest.TestCase):
    def test_missing_or_stale_heartbeat_blocks_requests(self):
        for error, stamp in [(FileNotFoundError(), 0), (None, 98), (None, 101)]:
            with patch.object(ready_wsgi, "MARKER") as marker, patch.object(ready_wsgi, "time", return_value=100):
                marker.stat.side_effect = error
                marker.stat.return_value.st_mtime = stamp
                reply = Mock()
                self.assertEqual(ready_wsgi.application({}, reply), [b'{"status":"warming"}'])
                self.assertEqual(reply.call_args.args[0], "503 Service Unavailable")

    def test_fresh_heartbeat(self):
        with patch.object(ready_wsgi, "MARKER") as marker, patch.object(ready_wsgi, "time", return_value=100):
            marker.stat.return_value.st_mtime = 99
            self.assertTrue(ready_wsgi.ready())
