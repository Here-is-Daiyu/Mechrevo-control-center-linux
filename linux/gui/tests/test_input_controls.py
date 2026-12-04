import unittest
from mechrevo_cc_gui.input_sync import InputStateSync
from mechrevo_cc_gui.touchpad import TouchpadControl

class ObservableSettings:
    def __init__(self):
        self.value = "enabled"
        self.writable = True
        self.accept = True
        self.readback = True
        self.updates = 0
        self.handlers = {}
        self.sequence = 0
    def get_string(self, key): return self.value
    def is_writable(self, key): return self.writable
    def set_string(self, key, value):
        self.updates += 1
        if self.accept and self.readback:
            self.value = value
            self.emit("changed::send-events")
        return self.accept
    def connect(self, name, callback):
        self.sequence += 1
        self.handlers[self.sequence] = (name, callback)
        return self.sequence
    def disconnect(self, identifier): del self.handlers[identifier]
    def emit(self, name):
        for signal, callback in list(self.handlers.values()):
            if signal == name: callback(self, "send-events")

class InputControlTests(unittest.TestCase):
    def test_policy_and_writable_subscription_cleanup(self):
        settings = ObservableSettings()
        control = TouchpadControl(settings)
        events = []
        unsubscribe = control.subscribe(events.append)
        settings.value = "disabled"
        settings.emit("changed::send-events")
        settings.writable = False
        settings.emit("writable-changed::send-events")
        self.assertEqual([event["mode"] for event in events], ["disabled", "disabled"])
        self.assertFalse(events[-1]["writable"])
        self.assertEqual(settings.updates, 0)
        unsubscribe()
        unsubscribe()
        settings.emit("changed::send-events")
        self.assertEqual(len(events), 2)
        self.assertEqual(settings.handlers, {})

    def test_touchpad_rejects_success_without_matching_readback(self):
        settings = ObservableSettings()
        settings.readback = False
        with self.assertRaisesRegex(RuntimeError, "回读"):
            TouchpadControl(settings).apply("disabled")

    def test_debounce_distinct_generations_no_initial_or_duplicate_osd(self):
        sync = InputStateSync()
        def sample(value, generation, fresh=True, source="bus"):
            return sync.observe({"win": value}, source=source, generation=generation, fresh=fresh)
        self.assertEqual(sample(False, 1), [])
        self.assertEqual(sample(True, 2), [])
        self.assertEqual(sample(True, 2), [])
        self.assertEqual(sample(True, 3), [("win", True)])
        self.assertEqual(sample(True, 4), [])
        self.assertEqual(sample(False, 5), [])
        self.assertEqual(sample(False, 6, False), [])
        self.assertEqual(sample(False, 7), [])
        self.assertEqual(sample(False, 8), [("win", False)])
        self.assertEqual(sample(True, 1, source="recovery"), [])
    def test_unknown_observation_breaks_pending_transition(self):
        sync = InputStateSync()
        for i, value in enumerate((False, True, None, True)):
            self.assertEqual(sync.observe({"fn": value}, source="bus", generation=i, fresh=True), [])
        self.assertEqual(sync.stable["fn"], False)
    def test_touchpad_checks_writable_and_readback(self):
        class Settings:
            value = "enabled"
            writable = True
            accept = True
            updates = 0
            def get_string(self, key): return self.value
            def is_writable(self, key): return self.writable
            def set_string(self, key, value):
                self.updates += 1
                if self.accept: self.value = value
                return self.accept
        settings = Settings()
        control = TouchpadControl(settings)
        self.assertEqual(settings.updates, 0)
        result = control.apply("disabled-on-external-mouse")
        self.assertFalse(result["ec_synchronized"])
        self.assertFalse(result["input_suppression_verified"])
        self.assertEqual(result["mode"], "disabled-on-external-mouse")
        settings.writable = False
        with self.assertRaises(RuntimeError): control.apply("disabled")
        self.assertEqual(settings.updates, 1)
        settings.writable = True
        settings.accept = False
        with self.assertRaises(RuntimeError): control.apply("disabled")
        with self.assertRaises(ValueError): control.apply("toggle")
    def test_non_gnome_session_never_offers_write(self):
        control = TouchpadControl(desktop="KDE")
        self.assertFalse(control.status()["writable"])
        with self.assertRaises(RuntimeError): control.apply("disabled")
