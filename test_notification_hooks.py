"""Independent notification hooks never call native transport in tests."""
import contextlib
import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import health_notifications as health


class NotificationHookTests(unittest.TestCase):
    def check(self, health_runner, emotional):
        out = io.StringIO()
        with patch.object(health, 'run', health_runner), patch.dict(sys.modules, {'emotion_alerts': SimpleNamespace(run=emotional)}), contextlib.redirect_stdout(out):
            code = health.main(['--check'])
        return code, json.loads(out.getvalue())

    def test_existing_watchdog_checks_both_components(self):
        emotion = Mock(return_value={'status': 'attention'})
        code, result = self.check(Mock(return_value={'status': 'ok'}), emotion)
        self.assertEqual(code, 0)
        self.assertEqual(result['emotion_alerts_status'], 'attention')
        emotion.assert_called_once_with(root=health.ROOT)

    def test_one_broken_component_does_not_skip_the_other_or_expose_errors(self):
        emotional = Mock(return_value={'status': 'ok'})
        code, result = self.check(Mock(side_effect=RuntimeError('PRIVATE HEALTH ERROR')), emotional)
        self.assertEqual(code, 1)
        emotional.assert_called_once()
        self.assertNotIn('PRIVATE', json.dumps(result))
        code, result = self.check(Mock(return_value={'status': 'ok'}), Mock(side_effect=RuntimeError('PRIVATE EMOTION ERROR')))
        self.assertEqual(code, 1)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['emotion_alerts_status'], 'monitor_error')
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_status_and_diagnostic_toast_do_not_check_business_alerts(self):
        emotional = Mock()
        with patch.dict(sys.modules, {'emotion_alerts': SimpleNamespace(run=emotional)}), patch.object(health, 'load', return_value={'status': 'ok'}), patch.object(health, 'demo', return_value={'status': 'accepted'}), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(health.main(['--status']), 0)
            self.assertEqual(health.main(['--native-demo']), 0)
        emotional.assert_not_called()


if __name__ == '__main__':
    unittest.main()
