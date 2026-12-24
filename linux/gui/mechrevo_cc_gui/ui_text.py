"""Chinese presentation metadata for the GTK frontend."""

from __future__ import annotations

from typing import Any


INPUT_GROUPS = (
    ("屏幕与姿态", ("input_screen_rotation_hotkey",)),
    ("设备检测", ("system_wifi_radio", "system_bluetooth_radio", "system_webcam", "input_touchpad")),
    ("其他输入功能", ("input_touchpad_hotkey", "input_copilot_key_lock",
                      "system_function_key_osd", "input_keyboard_remapping")),
)


FEATURE_TITLES = {
    "ac_recovery": "来电自动开机",
    "battery_three_modes": "电池健康模式",
    "candidate_oem_sensors": "原厂传感器候选",
    "custom_cpu_power": "处理器功耗与温度墙",
    "cpu_curve_optimizer": "CPU 逐核降压",
    "custom_fan_curve": "自定义风扇曲线",
    "custom_gate": "自定义模式写入门",
    "custom_gpu_ctgp_dynamic_boost": "显卡功耗与动态加速",
    "deep_sleep": "深度睡眠",
    "display_color_calibration": "内屏色彩配置",
    "fan_boost": "风扇强冷",
    "fixed_oem_modes_ec": "原厂性能模式",
    "fixed_oem_modes_nvidia_tail": "原厂模式温度尾项",
    "nvidia_runtime_pm": "独显自动休眠",
    "igpu_eco": "原厂强制关闭独显",
    "igpu_eco_read": "核显节能回读",
    "igpu_eco_write": "核显节能写入",
    "igpu_eco_write_gate": "核显节能写入门",
    "input_copilot_key_lock": "Copilot 键锁",
    "input_fn_key_lock": "Fn 优先模式",
    "input_keyboard_remapping": "键盘映射",
    "input_screen_rotation_hotkey": "屏幕旋转物理键",
    "input_touchpad": "触摸板",
    "input_touchpad_hotkey": "原厂触摸板热键许可",
    "input_windows_key_lock": "Windows 键锁",
    "keyboard_gaming_palette": "Gaming 四色槽",
    "keyboard_light": "键盘灯",
    "keyboard_light_brightness": "键盘灯亮度",
    "keyboard_light_effect": "键盘灯效果",
    "keyboard_light_speed": "键盘灯速度",
    "lid_logo": "A 面 Logo 灯",
    "lid_logo_brightness": "Logo 灯亮度",
    "lid_logo_effect": "Logo 灯效果",
    "lid_logo_speed": "Logo 固件节奏（不可调）",
    "lighting_idle_timer": "灯光休眠定时器",
    "mux": "显卡输出模式（MUX）",
    "nvidia_clock_offsets": "核心与显存频率偏移",
    "restore_default_fan": "恢复默认风扇策略",
    "shutdown_usb": "关机 USB 供电",
    "software_performance_profile": "Linux 性能配置",
    "standard_hardware_monitoring": "标准硬件监控",
    "system_bluetooth_radio": "蓝牙",
    "system_function_key_osd": "功能键提示",
    "system_webcam": "摄像头",
    "system_wifi_radio": "Wi-Fi",
    "turbo_gpu_oc": "狂暴 OC（核心偏频）",
}


FEATURE_NOTES = {
    "software_performance_profile": "性能键同步正在工作；本页暂只显示实时状态",
    "fixed_oem_modes_ec": "日用控制组件提供本机三档切换",
    "custom_cpu_power": "参数回读已具备；功耗与温度效果仍待长期验收",
    "cpu_curve_optimizer": "性能调校页按需读取、应用和恢复，Linux 稳定性待验证",
    "custom_gpu_ctgp_dynamic_boost": "显示 EC 设定值，实际功耗取决于驱动、供电和负载。",
    "fan_boost": "日用控制组件提供强冷开关；手动切换性能模式时退出强冷",
    "restore_default_fan": "本机默认表已冻结；当前只展示状态",
    "custom_fan_curve": "曲线合同已恢复；动态转速效果仍待验收",
    "mux": "混合输出与独显直连已验证双向重启切换；运行时断电另计",
    "nvidia_runtime_pm": "混合输出下，关闭独显应用并断开独显外屏后观察。短暂唤醒属正常现象。",
    "igpu_eco": "只读固件状态；暂不提供强制关闭",
    "nvidia_clock_offsets": "本机驱动会在多个性能档回读同一核心偏移，暂不提供写入",
    "turbo_gpu_oc": "原厂开关只调整核心偏频，与高能／静音子模式独立",
    "fixed_oem_modes_nvidia_tail": "本机 NVIDIA 驱动当前不可查询该端点",
    "display_color_calibration": (
        "OEM ICC 已部署；当前按安全恢复策略使用原 EDID。"
        "Default 短时往返已通过，sRGB 仍受 MHC2 阻塞"
    ),
    "battery_three_modes": "养护档、循环次数和电池月龄共同影响充电电压。固定电量上限单独设置。",
    "deep_sleep": "缺少固件端点、参数和恢复保护",
    "shutdown_usb": "底层位协议已接受日用；下方提供具名持续设置",
    "ac_recovery": "EC fallback 已接受日用；下方提供具名持续设置，BIOS 分支不适用",
    "system_wifi_radio": "此行为只读设备探测；会话控制见下方“系统无线开关”",
    "system_bluetooth_radio": "此行为只读设备探测；会话控制见下方“系统无线开关”",
    "system_webcam": "内置 RGB 与 IR 共用 EC 隐私开关",
    "input_touchpad": "GNOME 触摸板与 Fn+F5 已可用，原厂许可位另行验证",
    "input_touchpad_hotkey": "原厂固件许可未开放；Fn+F5 已可通过 GNOME 切换会话策略",
    "input_windows_key_lock": "日用控制组件提供本机 Win 键锁定",
    "input_fn_key_lock": "日用控制组件提供 Fn 优先模式；多媒体优先的物理行为仍待验证",
    "input_copilot_key_lock": "固件位不影响 Linux 按键事件，暂按软件功能处理",
    "system_function_key_osd": "原厂全局浮层未接入；Fn / Win 提示设置见下方",
    "input_keyboard_remapping": "键盘映射策略尚未接入",
    "input_screen_rotation_hotkey": (
        "短时 D2 → KEY_ROTATE_DISPLAY → GNOME Wayland 已验证；"
        "常驻 AP/WMI 所有权会截获原厂性能键，因此生产配置固定关闭"
    ),
    "lighting_idle_timer": (
        "用户态内置键盘活动计时已实现；当前仅控制键盘灯，"
        "10 秒实机熄灭、唤醒和恢复验收前保持禁用"
    ),
}


FIRMWARE_EFFECTS = (
    ("呼吸", "breathing"),
    ("波浪", "wave"),
    ("单点亮", "reactive"),
    ("彩虹", "rainbow"),
    ("固件涟漪", "ripple"),
    ("跑马灯", "marquee"),
    ("雨滴", "raindrop"),
    ("极光", "aurora"),
    ("烟火", "spark"),
    ("Gaming", "gaming"),
)

FIRMWARE_COLORS = (
    ("无固定颜色", "none"),
    ("红色", "red"),
    ("橙色", "orange"),
    ("黄色", "yellow"),
    ("绿色", "green"),
    ("蓝色", "blue"),
    ("青色", "teal"),
    ("紫色", "purple"),
    ("随机颜色", "random"),
)

FIRMWARE_DIRECTIONS = (
    ("无方向", "none"),
    ("向右", "right"),
    ("向左", "left"),
    ("向上", "up"),
    ("向下", "down"),
)

RIPPLE_PALETTE = (
    (56, 189, 248),
    (14, 165, 233),
    (45, 212, 191),
    (34, 197, 94),
    (250, 204, 21),
    (249, 115, 22),
    (239, 68, 68),
    (244, 114, 182),
    (255, 255, 255),
)


def feature_title(feature_key: str) -> str:
    return FEATURE_TITLES.get(feature_key, feature_key.replace("_", " "))


def status_text(status: str) -> str:
    value = status.casefold()
    if "daily-commit-kernel-ready" in value:
        return "模块就绪"
    if value == "next-boot-controls-installed":
        return "组件已安装"
    if value.startswith("unavailable") or value == "none":
        return "暂不可用"
    if value.startswith(("read-only", "read_only")):
        return "仅状态"
    if "blocked" in value or "closed" in value or "gated" in value:
        return "已限制"
    if any(marker in value for marker in ("unvalidated", "not-verified", "pending", "deferred")):
        return "等待验收"
    if value == "available" or value.startswith("available-"):
        return "可用"
    if {"validated", "verified"}.intersection(value.split("-")):
        return "已验证"
    if "read-only" in value or "read_only" in value:
        return "仅状态"
    if "detected" in value or "active" in value:
        return "已检测"
    if "unavailable" in value:
        return "暂不可用"
    return "受限"


def maturity_text(maturity: str) -> str:
    return {
        "validated": "已有范围通过验收",
        "validation-pending": "实现或证据仍待验收",
        "blocked": "证据或安全条件阻塞",
        "deferred": "已暂缓",
        "unknown": "未归档",
    }.get(maturity, maturity)


def control_surface_text(surface: str) -> str:
    return {
        "integrated": "已接入产品",
        "guarded-cli": "仅受保护 CLI 短事务",
        "status-only": "仅状态",
        "disabled": "控制关闭",
        "unknown": "入口未知",
    }.get(surface, surface)


def backend_text(backend: str) -> str:
    exact = {
        "machine-scoped named EC lease transaction": "本机白名单具名 EC 租约事务",
        "per-user ITE8291 HID daemon with 0x88 read-back":
            "当前用户 ITE8291 HID daemon（0x88 权威回读）",
        "power-profiles-daemon and amd-pstate EPP":
            "power-profiles-daemon 与 amd-pstate EPP",
        "Linux hwmon and nvidia-smi read-only telemetry":
            "Linux hwmon 与 nvidia-smi 只读遥测",
        "machine-scoped EC read backend": "本机白名单 EC 只读后端",
        "named committed 0x767 bit4 EC setting with Win-trigger exclusion":
            "本机USB持续设置（0x767 bit4，避开Win键触发）",
        "named committed 0x726 bit3 EC fallback; BIOS backend excluded":
            "本机来电开机持续设置（0x726 bit3 EC fallback）",
        "named committed EC profile plus serialized PPD/physical-edge cooperation":
            "本机持续模式事务与系统电源方案/实体键协同",
        "named committed EC Fan Boost switch": "本机风扇强冷持续设置",
        "colord plus compositor color management": "colord 与合成器色彩管理",
        "machine-scoped WMBC selector read": "本机白名单 WMBC selector 回读",
        "per-user keyboard daemon monotonic evdev activity timer":
            "当前用户键盘 daemon 的 evdev 单调时钟活动计时器",
        "NV-CONTROL candidate with incompatible all-P-state scope":
            "作用域不等价的 NV-CONTROL 候选",
        "nvidia-smi capability query": "nvidia-smi 能力查询",
        "validated EFI image reader; writer disabled after failed reboot outcome":
            "已验证 EFI 镜像读取；写入因重启结果失败而关闭",
        "machine-scoped WMBC named transaction": "本机白名单 WMBC 具名事务",
        "kernel write gate plus MUX prerequisite": "内核写入门与 MUX 前置条件",
        "machine-scoped EC enum read-back": "本机白名单 EC 枚举回读",
        "no Linux backend": "没有 Linux 后端",
        "machine-scoped EC off-state read-back": "本机白名单 EC 关闭状态回读",
        "machine-scoped EC fallback read-back; OEM BIOS backend is unsupported":
            "本机白名单 EC fallback 回读；OEM BIOS 后端不支持",
        "Linux netdev and rfkill read-only status": "Linux netdev/rfkill 只读状态",
        "Linux Bluetooth and rfkill read-only status": "Linux Bluetooth/rfkill 只读状态",
        "Linux input-device read-only status": "Linux 输入设备只读状态",
        "Linux V4L2 read-only status": "Linux V4L2 只读状态",
        "no authoritative Linux backend": "没有权威 Linux 后端",
        "no session overlay backend": "没有会话层提示后端",
        "Linux uinput availability probe": "Linux uinput 可用性探测",
        "validated kernel event path with production handler intentionally off":
            "已验证内核事件链；生产处理器按安全策略关闭",
        "P0-scoped NVIDIA kernel or vendor API backend":
            "仅作用于 P0 的 NVIDIA 内核或厂商 API 后端",
        "UserSetDGgpuDirectConnectionSwitch final-hop backend":
            "UserSetDGgpuDirectConnectionSwitch 最后一跳后端",
        "OEM transaction for the 0x7b9 comparison target":
            "设置 0x7b9 比较目标的原厂事务",
        "named ACPI/WMI/EC seconds-aware transaction":
            "带秒数参数的具名 ACPI/WMI/EC 事务",
        "named EC transaction around 0x767 bit4":
            "围绕 0x767 bit4 的具名 EC 事务",
        "named EC fallback transaction around 0x726 bit3":
            "围绕 0x726 bit3 的具名 EC fallback 事务",
        "NetworkManager/rfkill named radio operation":
            "NetworkManager/rfkill 具名无线开关",
        "BlueZ/rfkill named radio operation": "BlueZ/rfkill 具名蓝牙开关",
        "libinput desktop touchpad operation": "libinput 桌面触摸板操作",
        "OEM TriggerTouchpad named transaction": "OEM TriggerTouchpad 具名事务",
        "named OEM PnP/EC camera selector": "OEM PnP/EC 摄像头具名 selector",
        "named OEM touchpad-hotkey permission transaction":
            "OEM 触摸板功能键权限具名事务",
        "shared WMI/AP multi-event dispatcher": "共享 WMI/AP 多事件分发器",
        "unknown": "未知",
    }
    return exact.get(backend, backend)


def reason_text(reason: Any) -> str:
    raw = str(reason or "").strip()
    lowered = raw.casefold()
    if not raw or lowered in ("none", "unavailable"):
        return "无"
    if "kernel backend is not loaded" in lowered:
        return "内核控制模块未加载"
    if "name has no owner" in lowered:
        return "只读 D-Bus 服务未运行"
    if "keyboard daemon unavailable" in lowered:
        return "键盘灯服务未连接"
    if "libusb" in lowered and ("code -99" in lowered or "unknown error" in lowered):
        return "键盘灯服务无法初始化 USB 访问"
    if "nvidia-smi has failed" in lowered:
        return "NVIDIA 驱动当前不可通信"
    color_reasons = {
        "colord has no internal display device": "colord 未发现内置显示器",
        "internal display does not match boe0d55 / ne160qdm-nzl evidence":
            "当前内屏与已验证的 BOE0D55 / NE160QDM-NZL 不匹配",
        "colord default profile read-back is unavailable":
            "无法回读 colord 当前默认配置",
        "verified oem default icc file is not available for explicit local import":
            "未找到经哈希验证的 Default.icm 本地导入文件",
        "verified oem srgb icc file is not available for explicit local import":
            "未找到经哈希验证的 sRGB.icm 本地导入文件",
        "verified oem default icc profile is not associated with the internal display":
            "Default.icm 已部署；当前为验收后恢复状态，未做持久关联",
        "verified oem srgb icc profile is not associated with the internal display":
            "sRGB.icm 已部署；因 MHC2 未应用，已恢复原 EDID 且未保留关联",
        "compositor-applied profile read-back is not exposed to the system service":
            "系统服务无法回读合成器实际应用的色彩配置",
        "default passed a temporary mutter gamma round-trip; persistent lifecycle is not accepted":
            "Default 已通过短时 gamma 往返；持久应用未开放，休眠测试按项目决定不执行",
        "srgb mhc2 matrix/lut was not applied by the current mutter compositor":
            "当前 Mutter 未应用 sRGB 的 MHC2 矩阵与 LUT",
        "read-only control-center d-bus contract exposes no apply method":
            "控制中心只读 D-Bus 不提供 Apply",
        "shared wmi/ap ownership is active and may suppress the oem performance key; disable the screen-rotation handler":
            "检测到共享 WMI/AP 所有权仍在接管；它会抑制原厂性能键，必须关闭旋转处理器",
        "shared wmi/ap ownership suppresses the oem performance key; the production screen-rotation handler is intentionally disabled":
            "常驻共享 WMI/AP 所有权会抑制原厂性能键；生产旋转处理器已按安全策略关闭",
    }
    if lowered in color_reasons:
        return color_reasons[lowered]
    if lowered.startswith("capability state:"):
        return "能力状态：" + raw.split(":", 1)[1].strip()
    if "read-only d-bus contract exposes no apply method" in lowered:
        return "只读 D-Bus 不提供 Apply"
    return raw


def value_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "暂无数据"
    exact = {
        "unsafe-shared-wmi-owner-active": "危险：共享 WMI 所有权仍在接管",
        "disabled-shared-wmi-owner-conflict": "已关闭（保留原厂性能键）",
        "unavailable-screen-rotation-handler-state": "不可用（处理器状态未知）",
        "balanced": "平衡",
        "performance": "性能",
        "power-saver": "节能",
        "balance_performance": "平衡偏性能",
        "balance_power": "平衡偏节能",
        "dgpu": "独显直连",
        "hybrid": "混合输出",
        "firmware": "固件灯效",
        "custom": "按键涟漪",
        "wave": "波浪",
        "ripple": "涟漪",
    }
    if text in exact:
        return exact[text]
    if "nvidia-smi has failed" in text.casefold():
        return "NVIDIA 驱动当前不可通信"
    replacements = (
        ("Unavailable", "暂无数据"),
        ("Not detected", "未检测到"),
        ("No authoritative read-back endpoint", "无权威回读端点"),
        ("No authoritative read-back exposed", "未提供权威回读"),
        ("Offset read-back unavailable", "频偏回读不可用"),
        ("NVIDIA query unavailable", "NVIDIA 查询不可用"),
        ("Target-temperature endpoint unavailable", "目标温度端点不可用"),
        ("OEM target P0 only", "原厂仅作用于 P0"),
        ("Active compositor color profile read-back unavailable", "当前合成器色彩配置无法回读"),
        ("Idle timeout read-back unavailable", "休眠定时器无法回读"),
        ("Gaming palette read-back unavailable", "Gaming 色槽无法回读"),
        ("Firmware-paced; speed is not adjustable", "节奏由固件决定，速度不可调"),
        ("Firmware-paced; no speed read-back", "由固件控制速度，无法回读"),
        ("running", "运行中"),
        ("stopped", "已停止"),
        ("balance_performance", "平衡偏性能"),
        ("balance_power", "平衡偏节能"),
        ("balanced", "平衡"),
        ("power-saver", "节能"),
        ("blocked", "已阻止"),
        ("unblocked", "未阻止"),
        ("rfkill unknown", "rfkill 状态未知"),
        ("Locked", "已锁定"),
        ("Unlocked", "未锁定"),
        ("Multimedia first (pending verification)", "多媒体优先（Fn 触发 F 键，待实测）"),
        ("F keys first (Fn for multimedia)", "F 键优先（Fn 触发多媒体）"),
        ("enabled", "已启用"),
        ("disabled", "未启用"),
        ("On", "开启"),
        ("Off", "关闭"),
        ("firmware dgpu", "固件：独显直连"),
        ("firmware hybrid", "固件：混合输出"),
        ("boot VGA", "启动显卡"),
        ("dGPU power", "独显电源状态"),
        ("firmware support", "固件支持"),
        ("write gate", "写入门"),
        ("yes", "是"),
        ("no", "否"),
        ("open", "开启"),
        ("closed", "关闭"),
        ("power profile", "性能配置"),
        ("key sync", "性能键同步"),
        ("mode", "模式"),
        ("curve switch", "曲线开关"),
        ("independent outputs", "独立输出"),
        ("brightness", "亮度"),
    )
    for source, target in replacements:
        text = text.replace(source, target)
    return text


def telemetry_source_text(source: str) -> str:
    exact = {
        "oem-ec:0x043e": "原厂同源 OEM EC 只读值 · 0x043e",
        "oem-ec:0x044f": "原厂同源 OEM EC 只读值 · 0x044f",
        "oem-ec:0x0464-0x0465": "原厂同源 OEM EC 只读值 · 0x0464/0x0465",
        "oem-ec:0x046c-0x046d": "原厂同源 OEM EC 只读值 · 0x046c/0x046d",
        "nvidia-smi": "标准 NVIDIA 驱动只读查询",
        "oem-backend-required": "等待 OEM EC 只读模块；不使用推算转速",
        "unavailable": "当前没有可用的只读数据源",
    }
    if source in exact:
        return exact[source]
    if source.startswith("hwmon:"):
        parts = source.split(":", 2)
        chip = {
            "k10temp": "AMD 处理器",
            "zenpower": "AMD 处理器",
            "coretemp": "Intel 处理器",
            "acpitz": "ACPI 温区",
            "amdgpu": "AMD 显卡",
            "nouveau": "NVIDIA 开源驱动",
            "nvidia": "NVIDIA 显卡",
        }.get(parts[1], parts[1])
        label = parts[2] if len(parts) > 2 else "温度"
        return f"标准 Linux hwmon · {chip} · {label}"
    return "只读状态来源未知"


def capability_detail_zh(view: Any) -> str:
    current = value_text(view.value)
    state = status_text(str(view.status))
    note = FEATURE_NOTES.get(view.feature_key)
    blockers = tuple(str(item) for item in view.blockers)
    if any(item.startswith("D-Bus service unavailable") for item in blockers):
        note = "只读服务离线，当前显示本地恢复状态"
    elif any(item.startswith("Exact machine") for item in blockers):
        note = "机器型号或 BIOS 未通过精确匹配"
    elif any(item.startswith("Kernel read backend unavailable") for item in blockers):
        note = "内核控制模块未加载；标准 Linux 状态仍可查看"
    elif view.feature_key.startswith("keyboard_light_") and view.status == "available":
        note = "每次操作均由键盘 daemon 完成 HID 0x88 回读确认"
    elif view.feature_key == "input_screen_rotation_hotkey" and view.value in ("F13", "F19"):
        note = f"按下实体键发送 {view.value}；桌面动作由用户自行绑定"
    elif view.feature_key == "input_screen_rotation_hotkey" and view.active is True:
        note = "处理器已启用；新版宏键模式发送 KEY_F13，性能键由共享分发器处理"
    elif view.feature_key == "input_screen_rotation_hotkey":
        note = (
            "已验证旋转键与性能键同窗分发；"
            "生产配置固定关闭，GUI 不会临时加载"
        )
    elif note is None:
        note = "控制端点或恢复条件尚未通过验收"
    meaningful = [
        item for item in blockers
        if not item.startswith("Capability state:")
    ]
    blocker = reason_text(meaningful[0]) if meaningful else "无"
    maturity = maturity_text(str(view.maturity))
    surface = control_surface_text(str(view.control_surface))
    backend = backend_text(str(view.backend))
    lines = [
        f"当前：{current}",
        f"状态：{state} · {note}",
        f"成熟度：{maturity} · {surface}",
        f"后端：{backend}",
    ]
    candidates = tuple(
        backend_text(str(item.get("backend", "unknown")))
        for item in view.lower_level_candidates
        if item.get("backend")
    )
    if candidates:
        lines.append(f"候选底层（待证据）：{'；'.join(candidates)}")
    lines.append(f"阻塞：{blocker}")
    return "\n".join(lines)


def capability_subtitle_zh(view: Any) -> str:
    """One line for daily use; raw capability evidence stays in diagnostics."""
    if view.feature_key == "input_touchpad_hotkey":
        return "原厂许可位缺少可靠回读；Fn+F5 可在系统快捷键中适配"
    if view.feature_key == "input_copilot_key_lock":
        state = {True: "固件锁位置位", False: "固件锁位清除"}.get(view.active, "固件锁位未知")
        return state + " · 尚未确认能拦截 Linux 按键"
    if view.feature_key == "system_function_key_osd":
        return "支持 Fn / Win 状态变化通知；原厂全局浮层未接入"
    if view.feature_key == "input_keyboard_remapping":
        if view.value.endswith("uinput unavailable"):
            return "当前未检测到 uinput；键盘映射未接入"
        if view.value.endswith("uinput available"):
            return "已检测到 uinput；键盘映射未接入"
        return "uinput 状态未知；键盘映射未接入"
    if view.feature_key == "input_screen_rotation_hotkey":
        if view.value in ("F13", "F19"):
            return f"按下发送 {view.value}"
        if view.active is True:
            return "短时验证处理器已启用"
        if view.active is False:
            return "保留原厂性能键 · 旋转快捷键已停用"
        return "旋转处理器状态未知"
    value = value_text(view.value).replace("\n", " · ")
    return value if len(value) <= 96 else value[:93] + "…"
