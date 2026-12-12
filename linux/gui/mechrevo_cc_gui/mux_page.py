"""GTK entry for the installed next-boot display-mode transaction."""
from __future__ import annotations

import json

from .model import connect_visible
from gi.repository import Adw, GLib, Gtk

from mechrevo_cc.backend import SUPPORT_MUX_WAKE_DGPU
from mechrevo_cc.mux_control import boot_id, read_state
from .authorized_helper import HelperInterrupted, helper_available, read_reply, start_helper

HELPER = '/usr/libexec/mechrevo-control-center-mux'
NAMES = {'hybrid': '混合输出', 'dgpu': '独显直连'}


class MuxGroup(Adw.PreferencesGroup):
    def __init__(self, model, window):
        super().__init__(title='显卡输出模式', description='接电或使用电池均可更改，下次重启生效。')
        self.model, self.window = model, window
        self.busy = False
        self.message = ''
        self.row = Adw.ActionRow(title='当前输出配置')
        self.row.set_use_markup(False)
        self.action = Gtk.Button(label='切换…', valign=Gtk.Align.CENTER)
        self.action.set_name('change-mux-mode')
        self.action.connect('clicked', self.confirm)
        self.row.add_suffix(self.action)
        self.add(self.row)
        connect_visible(self, model, lambda _summary: self.refresh())
        self.refresh()

    def refresh(self):
        payload = self.model.payload
        mode = (payload.get('oem_firmware') or {}).get('mux', {}).get('mode')
        support = ((payload.get('backend') or {}).get('snapshot') or {}).get('supported')
        exact = (payload.get('machine') or {}).get('exact_match') is True
        self.target = {'hybrid': 'dgpu', 'dgpu': 'hybrid'}.get(mode)
        enabled = bool(helper_available(HELPER) and exact and self.target
                       and isinstance(support, int) and support & SUPPORT_MUX_WAKE_DGPU)
        self.row.set_title('下次启动配置：' + NAMES.get(mode, '未知'))
        self.action.set_label(f'切换到{NAMES[self.target]}…' if self.target else '切换…')
        detail = ''
        try:
            state = read_state()
            phase = state.get('state')
            target_name = NAMES.get(state.get('target'), '未知模式')
            if phase == 'pending-reboot':
                enabled = False
                self.row.set_title('下次启动配置：' + target_name)
                detail = (f'已保存{target_name}。请保存工作后从系统菜单正常重启。'
                          if state['boot_id'] == boot_id() else f'已重启，等待核对{target_name}的实际显示路线。')
            elif phase == 'review-required':
                enabled = False
                detail = f'上次切换需检查，暂不能再次切换。记录：{state["case"]}'
            elif phase == 'running':
                enabled = False
                detail = f'正在切换，若上次已中断，请检查记录：{state["case"]}'
            elif phase == 'verified' and state.get('target') == mode and state.get('verified_boot_id') == boot_id():
                detail = f'已确认本次启动的{target_name}路线。'
        except (OSError, ValueError, RuntimeError):
            enabled = False
            detail = '无法读取上次切换的记录，暂不能切换。'
        if self.busy:
            detail = '正在等待认证或保存配置，请稍候。'
        elif self.message:
            detail = f'{detail}\n{self.message}' if detail else self.message
        elif not detail and not enabled:
            detail = '需要本机兼容的驱动和已安装的日用控制组件。'
        self.action.set_sensitive(enabled and not self.busy)
        self.row.set_subtitle(detail)

    def confirm(self, _button):
        self.refresh()
        if not self.action.get_sensitive():
            return
        target = self.target
        self.busy, self.message = True, ''
        self.refresh()
        dialog = Adw.MessageDialog(transient_for=self.window, modal=True,
            heading=f'下次启动使用{NAMES[target]}？',
            body='保存配置需要管理员认证，期间部分后台服务会暂停。请保存工作后从系统菜单重启。')
        dialog.add_response('cancel', '取消')
        dialog.add_response('stage', '保存配置')
        dialog.set_close_response('cancel')
        dialog.set_default_response('cancel')
        dialog.set_response_appearance('stage', Adw.ResponseAppearance.SUGGESTED)
        dialog.connect('response', self.respond, target)
        dialog.present()

    def respond(self, _dialog, response, target):
        if response != 'stage':
            self.busy = False
            self.refresh()
            return
        try:
            start_helper(HELPER, ['stage', target], self.finished, target)
        except GLib.Error as error:
            self.busy = False
            self.message = f'无法启动授权助手：{error.message}'
            self.refresh()

    def finished(self, process, result, target):
        self.busy = False
        try:
            status, stdout, stderr = read_reply(process, result)
            data = json.loads(stdout) if stdout else {}
            if status or data.get('state') != 'pending-reboot' or data.get('target') != target:
                self.message = f'未完成：{data.get("error") or stderr or "请检查切换记录。"}'
        except HelperInterrupted as error:
            self.message = str(error)
        except (GLib.Error, ValueError, AttributeError):
            self.message = '无法确认切换结果，请检查记录后再操作。'
        self.refresh()
        self.model.refresh_async(GLib.idle_add, queue_if_busy=True)
