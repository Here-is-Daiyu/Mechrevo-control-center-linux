import unittest
from unittest.mock import Mock
from gi.repository import Gio
from mechrevo_cc.service import run
from mechrevo_cc.preview_service import PreviewDbusService

class PreviewServiceTests(unittest.TestCase):
    def test_native_service_rejects_session_bus_and_concurrent_profile_sync(self):
        with self.assertRaises(ValueError):
            run(Gio.BusType.SESSION, previews_enabled=True)
        with self.assertRaises(ValueError):
            run(Gio.BusType.SYSTEM, previews_enabled=True, profile_sync_enabled=True)
    def test_close_drains_tasks_even_if_unregister_fails(self):
        service = object.__new__(PreviewDbusService)
        service.registration = 1
        service.subscription = 2
        service.connection = Mock()
        service.connection.unregister_object.side_effect = RuntimeError("fixture")
        service.tasks = Mock()
        with self.assertRaises(RuntimeError): service.close()
        service.tasks.close.assert_called_once_with()
        service.connection.signal_unsubscribe.assert_called_once_with(2)
        self.assertEqual(service.registration, 0)
