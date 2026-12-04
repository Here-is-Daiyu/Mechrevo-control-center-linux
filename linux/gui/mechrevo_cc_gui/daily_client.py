"""Dedicated sender for daily settings; unknown requests are queried, never replayed."""
from .preview_client import PreviewClient
from .daily_protocol import DailyReplyContract
from mechrevo_cc.daily_service import INTERFACE, PATH


class DailyClient(PreviewClient):
    def __init__(self, **kwargs):
        super().__init__(path=PATH, interface=INTERFACE, contract=DailyReplyContract(), **kwargs)
