"""Optional committed-settings object hosted by the existing system service."""
import threading
from pathlib import Path
from .supply_policy import SupplyLogoPolicy, watch
from .task_validation import TaskError
from .task_service import TaskDbusService
from .dbus_endpoints import SETTINGS_INTERFACE as INTERFACE, SETTINGS_PATH as PATH
from .preview_authorization import PolkitDailyAuthorizer
from .daily_controls import NativeDailyControls
from .daily_tasks import DailyTasks, DailyAudit


class DailyDbusService(TaskDbusService):
    def __init__(self, connection, *, tasks=None, profile_sync=None):
        self._supply_stop = threading.Event()
        self._supply_thread = None
        self.lock_policy = None
        if tasks is None:
            from .lock_logo import LogoLockPolicy, LogindSessions
            directory = Path("/var/lib/mechrevo-control-center/settings")
            audit = DailyAudit(directory)
            self.lock_policy = LogoLockPolicy(directory / "lock-logo.json", LogindSessions(connection))
            tasks = DailyTasks(
                authorizer_factory=lambda action: PolkitDailyAuthorizer(connection, action),
                native=NativeDailyControls(profile_sync=profile_sync, lock_policy=self.lock_policy),
                audit=audit,
            )
        super().__init__(connection, tasks=tasks, path=PATH, interface=INTERFACE)

    def start_background_work(self):
        # Called only after the broker owns its well-known name. A competing
        # service process must not run automation while name acquisition fails.
        if self.lock_policy is not None:
            sender = self.connection.get_unique_name()
            self.lock_policy.start(self.tasks, sender)
            def apply(state):
                if not self.tasks.native.profile_sync.mode_control_ready():
                    return False
                try:
                    self.tasks.submit_supply_mode(sender, state)
                except TaskError as error:
                    if error.code == "busy":
                        return False
                    raise
                return True
            logo = SupplyLogoPolicy(self.tasks, sender, self.lock_policy)
            self._supply_thread = threading.Thread(target=watch, args=("mode", apply, self._supply_stop, logo),
                                                  daemon=True, name="supply-mode")
            self._supply_thread.start()

    def close(self):
        self._supply_stop.set()
        if self._supply_thread:
            self._supply_thread.join(timeout=3)
        if self.lock_policy is not None:
            self.lock_policy.close()
        super().close()
