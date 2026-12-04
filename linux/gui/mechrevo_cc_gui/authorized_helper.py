"""Launch an installed desktop helper and collect its reply without blocking GTK."""

import os

from gi.repository import Gio


PKEXEC = "/usr/bin/pkexec"


def helper_available(helper):
    return os.access(PKEXEC, os.X_OK) and os.path.isfile(helper) and os.access(helper, os.X_OK)


def start_helper(helper, arguments, callback, *user_data):
    # A transaction already accepted by the helper continues if the window closes.
    process = Gio.Subprocess.new(
        [PKEXEC, "--disable-internal-agent", str(helper), *arguments],
        Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
    )
    process.communicate_utf8_async(None, None, callback, *user_data)


class HelperInterrupted(Exception):
    """An interruption or authentication failure prevented a normal reply."""


def read_reply(process, result):
    _, stdout, stderr = process.communicate_utf8_finish(result)
    if not process.get_if_exited():
        raise HelperInterrupted("操作中断，请核对当前状态。")
    status = process.get_exit_status()
    if status == 126:
        raise HelperInterrupted("已取消管理员认证。")
    if status == 127:
        raise HelperInterrupted("未获得管理员认证，请检查桌面认证服务。")
    return status, (stdout or "").strip(), (stderr or "").strip()
