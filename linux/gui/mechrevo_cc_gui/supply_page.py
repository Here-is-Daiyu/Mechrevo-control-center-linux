import json

from gi.repository import Adw, Gtk
from mechrevo_cc.supply_policy import MODES, SOURCES, read_config
from .power_settings import apply_setting


class SupplyGroup(Adw.PreferencesGroup):
    def __init__(self):
        super().__init__(title="供电偏好", description="供电状态稳定 8 秒后应用一次；保持现状会保留当前设置。")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, column_homogeneous=True)
        self.rows = {}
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
            bright = Gtk.DropDown.new_from_strings(["保持现状"] + [str(i) for i in range(51)])
            value = config[source]["brightness"]
            bright.set_selected(0 if value is None else value + 1)
            for widget, label in ((mode, "性能档"), (bright, "键盘亮度")):
                box.append(Gtk.Label(label=label, xalign=0))
                box.append(widget)
            grid.attach(box, col, 0, 1, 1)
            self.rows[source] = mode, bright
        self.add(grid)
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
        self.set_sensitive(False)
        def done(error):
            self.set_sensitive(True)
            self.result.set_subtitle(error or "已保存")
        apply_setting(["supply", json.dumps(data)], done)
