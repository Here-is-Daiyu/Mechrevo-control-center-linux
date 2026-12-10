"""Timed hardware previews hosted by the system broker."""
from pathlib import Path

from .dbus_endpoints import PREVIEW_INTERFACE as INTERFACE, PREVIEW_PATH as PATH
from .preview_authorization import PolkitPreviewAuthorizer
from .preview_native import NativePreview
from .preview_tasks import PreviewTasks, PreviewAudit
from .task_service import TaskDbusService, task_xml

XML = task_xml(INTERFACE)


class PreviewDbusService(TaskDbusService):
    def __init__(self, connection, *, tasks=None, path=PATH, interface=INTERFACE):
        if tasks is None:
            tasks = PreviewTasks(
                authorizer_factory=lambda action: PolkitPreviewAuthorizer(connection, action),
                native=NativePreview(),
                audit=PreviewAudit(Path("/var/lib/mechrevo-control-center/previews")),
            )
        super().__init__(connection, tasks=tasks, path=path, interface=interface)
