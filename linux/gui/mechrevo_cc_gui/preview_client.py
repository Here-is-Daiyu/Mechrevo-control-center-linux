"""Client for timed hardware previews."""
from mechrevo_cc.dbus_endpoints import PREVIEW_INTERFACE as INTERFACE, PREVIEW_PATH as PATH
from .preview_protocol import PreviewReplyContract
from .task_client import TaskClient


class PreviewClient(TaskClient):
    def __init__(self, *, path=PATH, interface=INTERFACE, contract=None, **kwargs):
        if contract is None:
            contract = PreviewReplyContract()
        super().__init__(path=path, interface=interface, contract=contract, **kwargs)
