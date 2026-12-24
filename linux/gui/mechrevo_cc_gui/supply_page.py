import json

from gi.repository import Adw, Gtk
from mechrevo_cc.battery_eco import OWNED
from mechrevo_cc.keyboard_light import MAX_BRIGHTNESS
from mechrevo_cc.supply_policy import MODES, SOURCES, read_config
from .power_settings import apply_setting


class SupplyGroup(Adw.PreferencesGroup):
    def __init__(self):
        super().__init__(title="供电偏好", description="供电状态稳定 8 秒后应用一次；保持现状会保留当前设置。")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, column_homogeneous=True)
        self.rows = {}
        self.reapply_logo = {}
        try:
            config = read_config()
        except (ValueError, OSError) as error:
            self.add(Adw.ActionRow(title="无法读取偏好", subtitle=str(error), use_markup=False))
            return
        for col, (source, title) in enumerate(zip(SOURCES, ("插电", "电池"))):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.append(Gtk.Label(label=title, css_classes=["heading"]))
            mode = Gtk.DropDown.new_from_strings(["保持现状", "办公", "平衡", "狂暴"])
            mode.set_selected(MODES.index(config[source]["mode"]))
            bright = Gtk.DropDown.new_from_strings(["保持现状"] + [str(i) for i in range(MAX_BRIGHTNESS + 1)])
            bright.set_enable_search(True)
            value = config[source]["brightness"]
            bright.set_selected(0 if value is None else value + 1)
            for widget, label in ((mode, "性能档"), (bright, "键盘亮度")):
                box.append(Gtk.Label(label=label, xalign=0))
                box.append(widget)
            logo = Gtk.CheckButton(label="重新应用 Logo 灯", active=config[source].get("reapply_logo", False))
            self.reapply_logo[source] = logo
            box.append(logo)
            grid.attach(box, col, 0, 1, 1)
            self.rows[source] = mode, bright
        self.add(grid)
        self.add(Adw.ActionRow(title="切换供电后 Logo 灯变暗或熄灭时可启用",
                               subtitle="解锁状态下按当前配置重发一次。已关灯时跳过，可能更新对应供电下的亮度记忆。"))
        eco = Adw.ActionRow(title="电池供电时关闭独显", subtitle="混合输出下，等待独显程序退出、外接屏断开。")
        self.eco = Gtk.Switch(active=config["battery"].get("eco", False), valign=Gtk.Align.CENTER)
        if not OWNED.is_file() and not self.eco.get_active():
            self.eco.set_sensitive(False)
            eco.set_subtitle("需要配套内核驱动。")
        eco.add_suffix(self.eco)
        eco.set_activatable_widget(self.eco)
        self.add(eco)
        self.result = Adw.ActionRow(title="自动切换", use_markup=False)
        button = Gtk.Button(label="保存偏好", valign=Gtk.Align.CENTER)
        button.connect("clicked", self.save)
        self.result.add_suffix(button)
        self.add(self.result)

    def save(self, _button):
        data = {}
        for source, (mode, bright) in self.rows.items():
            level = bright.get_selected()
            data[source] = {"mode": MODES[mode.get_selected()], "brightness": level - 1 if level else None}
            data[source]["reapply_logo"] = self.reapply_logo[source].get_active()
        data["battery"]["eco"] = self.eco.get_active()
        self.set_sensitive(False)
        def done(error):
            self.set_sensitive(True)
            self.result.set_subtitle(error or "已保存")
        apply_setting(["supply", json.dumps(data)], done)
