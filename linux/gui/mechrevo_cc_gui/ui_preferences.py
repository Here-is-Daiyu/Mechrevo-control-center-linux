"""Small per-user notification preferences, saved only on explicit changes."""
import json
import os
from pathlib import Path
import tempfile

DEFAULTS = {"state_notifications": True, "desktop_notifications": False}
MODE_STYLES = {"diamond": "中心双菱形扩散", "circle": "中心圆环扩散", "legacy": "旋转键双环扩散"}
OPTIONAL_DEFAULTS = {"mode_effects": False, "mode_style": "diamond"}


def _valid(key, value):
    if key == "mode_style":
        return isinstance(value, str) and value in MODE_STYLES
    return key in {*DEFAULTS, *OPTIONAL_DEFAULTS} and type(value) is bool


class UiPreferences:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path(
            os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "mechrevo-control-center/ui.json"
        self.values = dict(DEFAULTS)
        self.values.update(OPTIONAL_DEFAULTS)
        self.error = None
        try:
            stored = json.loads(self.path.read_text())
            if (not isinstance(stored, dict) or stored.get("schema_version") != 1 or
                    any(key not in {"schema_version", *DEFAULTS, *OPTIONAL_DEFAULTS} for key in stored) or
                    any(type(stored.get(key)) is not bool for key in DEFAULTS) or
                    any(key in stored and not _valid(key, stored[key]) for key in OPTIONAL_DEFAULTS)):
                raise ValueError("提示配置格式不受支持，请检查配置文件")
            self.values.update({key: stored[key] for key in DEFAULTS})
            self.values.update({key: stored.get(key, value) for key, value in OPTIONAL_DEFAULTS.items()})
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            self.error = str(error)

    def set(self, key, enabled):
        if not _valid(key, enabled):
            raise ValueError("未知提示设置或目标类型")
        if self.error:
            raise RuntimeError("无法安全覆盖提示配置：" + self.error)
        next_values = dict(self.values, **{key: enabled})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".ui-", delete=False) as output:
                temporary = Path(output.name)
                json.dump(dict(schema_version=1, **next_values), output, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
            self.values = next_values
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
