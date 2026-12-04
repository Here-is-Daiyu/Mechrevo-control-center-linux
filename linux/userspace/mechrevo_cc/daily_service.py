"""Optional committed-settings object hosted by the existing system service."""
from pathlib import Path
from .preview_service import PreviewDbusService
from .preview_authorization import PolkitDailyAuthorizer
from .daily_controls import NativeDailyControls
from .daily_tasks import DailyTasks, DailyAudit

INTERFACE = "org.mechrevo.ControlCenter.Settings1"
PATH = "/org/mechrevo/ControlCenter1/Settings"


class DailyDbusService(PreviewDbusService):
    def __init__(self, connection, *, tasks=None, profile_sync=None):
        self.lock_policy = None
        if tasks is None:
            from .lock_logo import LogoLockPolicy, LogindSessions
            directory = Path("/var/lib/mechrevo-control-center/settings")
            audit = DailyAudit(directory)
            self.lock_policy = LogoLockPolicy(directory / "lock-logo.json", LogindSessions(connection))
        tasks = tasks or DailyTasks(
            authorizer_factory=lambda action: PolkitDailyAuthorizer(connection, action),
            native=NativeDailyControls(profile_sync=profile_sync, lock_policy=self.lock_policy), audit=audit)
        super().__init__(connection, tasks=tasks, path=PATH, interface=INTERFACE)

    def start_background_work(self):
        # Called only after the broker owns its well-known name. A competing
        # service process must not run automation while name acquisition fails.
        if self.lock_policy is not None:
            self.lock_policy.start(self.tasks, self.connection.get_unique_name())

    def close(self):
        if self.lock_policy is not None:
            self.lock_policy.close()
        super().close()
