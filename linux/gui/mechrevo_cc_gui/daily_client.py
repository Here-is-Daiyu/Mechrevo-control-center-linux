"""Dedicated sender for daily settings; unknown requests are queried, never replayed."""
from .task_client import TaskClient
from .daily_protocol import DailyReplyContract
from mechrevo_cc.dbus_endpoints import SETTINGS_INTERFACE as INTERFACE, SETTINGS_PATH as PATH


class DailyClient(TaskClient):
    def __init__(self, **kwargs):
        super().__init__(path=PATH, interface=INTERFACE, contract=DailyReplyContract(), **kwargs)
