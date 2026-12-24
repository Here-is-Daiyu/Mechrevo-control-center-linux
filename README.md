# 机械革命苍龙 16X Pro Linux 控制中心

给**机械革命苍龙 16X Pro**（固件基线 MRO57）做的 Linux 控制中心：图形界面 + 系统服务 + 内核驱动，装完就能在桌面管理这台机器的功耗、风扇、显卡、键盘灯和电池。本仓库是产品开发与发布的主仓库。

## 能做什么

界面按模块划分（GTK4 / libadwaita，中文）：

| 模块 | 说明 |
|------|------|
| 概览 | 性能、电池、固件版本等状态汇总 |
| 性能调校 | 三档性能模式、强冷、自定义功耗与风扇曲线、逐核 CO |
| 显卡与显示 | 独显直连（MUX）切换、核显节能、屏幕色彩配置（ICC） |
| 灯光 | 系统键盘背光、Fn 亮度步进、ITE8291 RGB 灯效、涟漪、开机欢迎动画 |
| 设备与快捷键 | 触摸板、Fn / Win / Copilot 键锁定、快捷键 |
| 电池与电源 | 充电上限（40–99%）、插电/电池分别记住不同的性能档和键盘亮度 |
| 诊断与测试 | 独显挂起修复、音频唤醒修复、硬件预览权限 |

也有命令行入口 `mechrevo-cc`，提供 `status` 和各类 `plan-* / preflight-* / apply-*` 子命令，用于查询、预检和写入。

## 它是怎么工作的

- **图形界面**（`linux/gui/`）：GTK4 / libadwaita 应用，由 `/usr/bin/mechrevo-control-center` 启动。
- **系统服务**（`linux/userspace/`）：Python 写的 D-Bus 服务，以 root 运行。界面通过它读取状态、修改系统设置。
- **内核模块**（`linux/kernel/mechrevo_canglong16x`，DKMS）：负责性能档位、快捷键派发、电池限充这些底层操作，暴露设备节点和 UAPI 头。
- **键盘灯守护进程**（`linux/keyboardd/`，Go）：独占 ITE8291 键盘 USB 设备。界面通过私有 Unix socket 向它提交灯效操作。
- **CO / PBO**（`linux/co/`）：内置 ryzenadj 源码，用于逐核 CO 调节。

## 仓库结构

```
.
├── assets/icc/            # OEM 显示色彩配置（本机文件，不入库）
├── linux/
│   ├── kernel/            # 内核模块（DKMS）+ UAPI 头
│   ├── userspace/         # Python 系统服务与 CLI
│   ├── gui/               # GTK4 / libadwaita 图形界面
│   ├── keyboardd/         # Go 键盘灯守护进程
│   ├── co/                # 内置 ryzenadj
│   ├── packaging/         # systemd 单元、udev 规则、polkit 等模板
│   ├── examples/          # 自定义配置样例 JSON
│   ├── tests/             # Python / C 测试与硬件探针
│   ├── install-control-center   # 打包 / 安装暂存脚本
│   └── mechrevo-cc        # CLI 启动器
├── packaging/
│   ├── arch/              # 主包 PKGBUILD
│   ├── arch-controls/     # 日用控制子包 PKGBUILD
│   └── arch-previews/     # 硬件预览权限子包 PKGBUILD
├── VERSION / BUILD_NUMBER
└── LICENSE
```

## 构建打包

在 `packaging/arch/` 下运行 `makepkg`，版本号自动取仓库根的 `VERSION` 和 `BUILD_NUMBER`：

```sh
cd packaging/arch && makepkg
```

产出三个包：

- **主包** `mechrevo-control-center`：GUI、系统服务、CLI、内核模块、keyboardd、单元与策略文件，全在里面。
- **日用控制子包** `mechrevo-control-center-controls`：日常输入 / 灯效 / 性能 / 电源控制，依赖主包同版本。
- **预览子包** `mechrevo-control-center-previews`：可选的五秒硬件预览权限，与日用控制包互斥。

主要依赖：`gtk4`、`libadwaita`、`python-gobject`、`dkms`、`libusb`、`colord`、`power-profiles-daemon`、`systemd`；构建还需要 `go`、`pkgconf`。完整清单见各 `PKGBUILD`。

## 安装

装好主包后，在**桌面用户会话**里跑一次启用命令（不要用 root）：

```sh
mechrevo-control-center-activate
```

它会启用键盘灯服务和显示色彩恢复、配置会话快捷键，并启用系统服务。之后从应用菜单启动「Mechrevo Control Center」，或直接运行 `mechrevo-control-center`。

## 常用功能说明

### 充电上限

内核模块给 BAT0 提供标准属性 `charge_control_end_threshold`，支持 40–99%，写 100 解除：

```sh
cat /sys/class/power_supply/BAT0/charge_control_end_threshold
echo 89  | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
echo 100 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
```

想每次开机都应用（比如固定 89%），往 `/etc/modprobe.d/mechrevo-charge.conf` 写：

```conf
options mechrevo_canglong16x boot_charge_end_threshold=89
```

这个参数只在电池注册时应用一次；取消就删掉配置文件再写 100。也可以直接在界面的「电池与电源 → 充电上限」里操作。

### 独显自动休眠与挂起修复

混合输出时，独显应用退出、独显外屏断开后，GPU 和同槽音频应能回到 `suspended / D3cold`。切换性能档或插拔电源后短暂唤醒属正常现象。「独显自动休眠」显示 PCI 状态与累计休眠时间，能读取运行表时也会提示已识别的 DSDT 通知补丁。观察时避免运行 `nvidia-smi` 等主动查询工具。

主包自带 `dgpu-no-pciehp.service`，开机和睡前解绑独显根端口的 pciehp，解决挂起相关故障。在「诊断与测试 → 日常控制」里可以查看状态、启用或卸载；卸载的选择升级后会保留。

### 音频唤醒修复

「诊断与测试 → 音频唤醒修复」显示本次启动的 CPMACPV4 修订和下次启动配置，安装或卸载需要管理员认证。若主内核启动异常，从 GRUB 选 LTS 启动后执行：

```sh
sudo /usr/libexec/mechrevo-control-center-power-settings audio-remove
```

以重建主内核镜像。

### 供电偏好与 Custom 调参

「电池与电源 → 供电偏好」可分别设置插电和电池下的性能档、键盘亮度，也可选「保持现状」。保存需要管理员认证，配置在 `/etc/mechrevo-control-center/supply.json`。电源状态稳定 8 秒后自动切换。

如果拔电后 A 面 Logo 灯变暗，先在灯光页点「重新应用」。也可在电池一列勾选「重新应用 Logo 灯」，默认关闭。切换到勾选的供电方式并稳定后，服务会在本地图形会话已解锁时按当前非零配置重发一次，可能更新该侧亮度记忆。回读显示配置档，实际发光需目视确认。

「性能调校 → Custom 调参草稿」可编辑 CPU 功耗、温度目标、GPU cTGP、Dynamic Boost 和两组风扇曲线，保存时校验数值合法性，文件在 `~/.config/mechrevo-control-center/custom.json`。「恢复风扇」按钮会把本机默认风扇表写回硬件。

### 键盘亮度与开机欢迎灯效

日常灯效、按键涟漪、开机欢迎和供电偏好的键盘亮度都可选 0–100 的整数。0 表示熄灭。亮度使用键盘的原始数值，选择 100 不保证比 80 更亮。日常灯效和涟漪会核对设备回读，回读不符时尝试恢复之前的灯效。

切换供电后的 30 秒内，如果灯效未变、亮度意外归零或降到 40、80，内置键盘活动可恢复已核对的亮度。非零降档每次切换最多恢复一次。手动设置与供电偏好优先。未接管的硬件 Fn 调光和固件换档可能产生相同的读数。

登录桌面后，`keyboardd` 独占 USB。加载配套驱动并启动用户服务后，可在「灯光 → 键盘灯状态」查看系统背光设备 `mechrevo::kbd_backlight`。GNOME 通过 UPower 调节亮度和显示按键 OSD。第三方工具也可以通过标准 LED 接口读写，写入权限由发行版的 logind 或设备规则控制。

```sh
brightnessctl -c leds -d 'mechrevo::kbd_backlight' get
brightnessctl -c leds -d 'mechrevo::kbd_backlight' set 60
```

安装日用控制组件并启用「设备与快捷键 → 接管 EC 快捷键消息」后，Fn+F6 减亮，Fn+F7 加亮。在「灯光 → 日常灯效 → Fn 亮度步进」输入 1–100 并保存，关闭窗口后仍生效。默认每档 20，依次为 0、20、40、60、80、100。从 25 加亮到 40，减亮到 20。关闭接管后由固件选档，系统滑块仍可用。

「灯光 → 开机欢迎灯效」中可选「试播 3 秒」沿用现有配色预览，也可选「HID 试写」发送欢迎方案。指定颜色会写入前 1–7 个固件色槽，可能同时改变日常灯色。功能限苍龙 MRO57 与 048d:600b rev 0.03。试写不改 EFI，欢迎配置能否保留需要完整关机后在 Linux 加载前目视确认。

## 测试

```sh
# Python 后端
python -m unittest discover -s linux/tests -v

# GUI
PYTHONPATH="linux/gui:linux/userspace" python -m unittest discover -s linux/gui/tests -p 'test_*.py' -v

# 键盘守护进程
cd linux/keyboardd && go test ./...
```

`linux/tests/` 里还有 C 语言 harness 与硬件探针（如 `daily_controls_harness.c`、`wmi_flip_probe/`）。

## 参考资料

本项目在开发过程中参考了以下项目与逆向分析记录。

- [LiangyuLu-lly / L-Mechrevo](https://github.com/LiangyuLu-lly/L-Mechrevo)
- [faintonce / open-revo](https://github.com/faintonce/open-revo)
- [w568w 的机械革命无界 14XA 逆向分析记录](https://gist.github.com/w568w/b2fc5f9d1f4dff13efe751abec27b396)
- [ss12wzh / mechrevo-linux-control](https://github.com/ss12wzh/mechrevo-linux-control)
- [xjyzs / mechrevo-jiaoling-16-pro-2025-Linux-fix](https://github.com/xjyzs/mechrevo-jiaoling-16-pro-2025-Linux-fix)

## 许可证

- 原创代码：[GPL-3.0-only](LICENSE)。已有独立许可声明的文件沿用各自许可。
- keyboardd 集成的 `github.com/google/gousb v1.1.3`：Apache License 2.0，文本随包提供为 `gousb-Apache-2.0.txt`。
- 内置的 `linux/co/ryzenadj`：沿用其原始许可。

`assets/icc/` 下的 `Default.icm` 与 `sRGB.icm` 是机器专属的 OEM 显示配置，内嵌版权声明 `Copyright X-Rite, Inc.`，所有权归权利人所有。这两个文件**不在 git 仓库中分发**（已在 `.gitignore` 排除），打包前需自行放置到该目录，收录不构成任何许可授予。SHA-256：

| 文件 | SHA-256 |
|------|---------|
| `Default.icm` | `499534fa99f50d670e0809113c6b74dc589523a7cacec253f74712da6254c28c` |
| `sRGB.icm` | `46f3338a4f7c8cbc09099b2449736514bf0ad949f42db9d9ee24486a28e18b2f` |
