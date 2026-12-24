"""Edit a validated user draft based on the captured MRO57 runtime profile."""
import copy
import json
import os
from pathlib import Path
import tempfile

from gi.repository import Adw, Gtk
from .power_settings import apply_setting
from mechrevo_cc.profile import validate_profile
from mechrevo_cc.validation_profiles import EXAMPLES


class CustomEditor(Adw.PreferencesGroup):
    def __init__(self):
        super().__init__(title="Custom 调参草稿", description="编辑并保存在当前用户配置中；草稿不会自动写入硬件。")
        self.path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "mechrevo-control-center/custom.json"
        self.defaults = json.loads((EXAMPLES / "custom-runtime-default.json").read_text())
        self.fields = {}
        for group, name, items in (
            ("cpu", "CPU 功耗与温度", (("spl_w", "持续功耗（W）", 10, 145), ("sppt_w", "慢速 PPT（W）", 10, 145),
                                    ("fppt_w", "快速 PPT（W）", 10, 174), ("tcc_enabled", "启用温度目标", 0, 1),
                                    ("tcc_c", "温度目标（°C）", 75, 98))),
            ("gpu", "GPU 功耗", (("ctgp_control_enabled", "启用 cTGP", 0, 1), ("ctgp_target_w", "cTGP 目标（W）", 65, 115),
                               ("dynamic_boost_enabled", "启用 Dynamic Boost", 0, 1), ("dynamic_boost_w", "最大增量（W）", 5, 25)))):
            exp = Adw.ExpanderRow(title=name)
            for key, title, lo, hi in items:
                row = Adw.SwitchRow(title=title) if hi == 1 else Adw.SpinRow.new_with_range(lo, hi, 1)
                row.set_title(title)
                exp.add_row(row)
                self.fields[group, key] = row
            self.add(exp)
        self.points = {}
        for side in ("cpu", "gpu"):
            exp = Adw.ExpanderRow(title=side.upper() + " 风扇曲线", subtitle="升温点 / 降温点（°C） / 占空比（%）")
            for point in self.defaults["fan"][side]:
                if point["up_c"] == 255:
                    continue
                row = Adw.ActionRow(title=f"点 {point['id'] + 1}")
                for key, maximum in (("up_c", 255), ("down_c", 255), ("duty_percent", 100)):
                    spin = Gtk.SpinButton.new_with_range(0, maximum, 1)
                    spin.set_valign(Gtk.Align.CENTER)
                    spin.set_tooltip_text({"up_c":"升温点", "down_c":"降温点", "duty_percent":"占空比"}[key])
                    row.add_suffix(spin)
                    self.points[side, point["id"], key] = spin
                exp.add_row(row)
            self.add(exp)
        self.result = Adw.ActionRow(title="本地方案", use_markup=False)
        for label, reset in (("重置草稿", True), ("保存草稿", False)):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda _, restore=reset: self.save(restore))
            self.result.add_suffix(button)
        self.add(self.result)
        self.fan_action = Adw.ActionRow(title="恢复当前档位的默认风扇表", subtitle="从本机原厂运行表写入并回读", use_markup=False)
        button = Gtk.Button(label="恢复风扇", valign=Gtk.Align.CENTER)
        button.connect("clicked", self.restore_fan)
        self.fan_action.add_suffix(button)
        self.add(self.fan_action)
        self.load(self.defaults)
        try:
            if self.path.exists():
                profile = json.loads(self.path.read_text())
                validate_profile(profile)
                self.load(profile)
        except (ValueError, OSError) as error:
            self.result.set_subtitle(str(error))

    def restore_fan(self, button):
        button.set_sensitive(False)
        def done(error):
            button.set_sensitive(True)
            self.fan_action.set_subtitle(error or "默认风扇表已写入并回读")
        apply_setting(["restore-fan"], done)

    def load(self, profile):
        self.profile = copy.deepcopy(profile)
        for (group, key), widget in self.fields.items():
            value = profile[group][key]
            if isinstance(widget, Adw.SwitchRow):
                widget.set_active(value)
            else:
                widget.set_value(value)
        for (side, index, key), widget in self.points.items():
            widget.set_value(profile["fan"][side][index][key])

    def save(self, reset):
        profile = copy.deepcopy(self.defaults if reset else self.profile)
        if not reset:
            for (group, key), widget in self.fields.items():
                profile[group][key] = widget.get_active() if isinstance(widget, Adw.SwitchRow) else int(widget.get_value())
            for (side, index, key), widget in self.points.items():
                profile["fan"][side][index][key] = widget.get_value_as_int()
        try:
            validate_profile(profile)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as tmp:
                json.dump(profile, tmp, indent=2)
            os.replace(tmp.name, self.path)
            self.load(profile)
            self.result.set_subtitle("已恢复并保存本机默认草稿" if reset else "已校验并保存草稿")
        except (ValueError, OSError) as error:
            self.result.set_subtitle(str(error))
