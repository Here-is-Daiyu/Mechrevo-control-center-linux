# 机械革命苍龙 16X Pro Linux 控制中心

面向**机械革命苍龙 16X Pro**（固件基线 MRO57）的 Linux 统一控制中心，覆盖固件调校、性能与功耗、显卡与显示、键盘灯效、输入设备以及电池管理。本仓是后续产品开发与发布的主仓库。

整套方案由图形界面、系统 D-Bus 服务、DKMS 内核驱动、键盘灯守护进程与 Ryzen 曲线优化组成，通过 `packaging/` 下的 Arch 包发布。固件分析、原始报告与实机诊断脚本由相邻的 Mechrevo 仓库维护，本仓不再保留分析产物。

## 功能总览

图形界面按以下模块组织（GTK4 / libadwaita，中文界面）：

| 模块 | 内容 |
|------|------|
| 概览 | 性能遥测、电池、固件版本等状态汇总 |
| 性能调校 | 三档性能、强冷、Custom 功耗与双扇曲线草稿、本机默认风扇表恢复、逐核 CO；NVIDIA 频偏保留实验边界 |
| 显卡与显示 | MUX 独显直连切换、iGPU 节能、显示色彩管理（ICC 配置） |
| 灯光 | ITE8291 键盘灯效、涟漪、开机欢迎动画（MRO57 实验功能） |
| 设备与快捷键 | 触摸板、输入键锁（Fn / Win / Copilot）、原生快捷键 |
| 电池与电源 | BAT0 限充（目标 40–99%）、按插电／电池分别选择性能档与键盘亮度 |
| 诊断与测试 | 日常控制（独显根端口挂起修复）、音频唤醒修复、硬件预览权限 |

命令行入口 `mechrevo-cc` 提供 `status` 及各类 `plan-* / preflight-* / apply-*` 子命令，用于只读查询、预检与受控写入。

## 架构

```
┌───────────────────────────────┐
│  GUI  mechrevo_cc_gui          │  用户会话，GTK4 / libadwaita
│  (org.mechrevo.ControlCenter)  │  只读状态走 D-Bus，写入走受控协议
└───────────────┬───────────────┘
                │ system D-Bus: org.mechrevo.ControlCenter1
┌───────────────▼───────────────┐
│  系统服务 mechrevo-control-center.service (root) │
│  python -m mechrevo_cc.service --bus system      │
└───┬───────────────┬───────────────┬─────────────┘
    │               │               │
┌───▼────────┐ ┌────▼─────────┐ ┌───▼──────────────┐
│ 内核模块    │ │ keyboardd    │ │ ryzenadj (CO)    │
│ /dev + uapi │ │ ITE8291 键盘灯│ │ PBO / 曲线优化   │
└────────────┘ └──────────────┘ └──────────────────┘
```

- **GUI**：`linux/gui/mechrevo_cc_gui`，由 `/usr/bin/mechrevo-control-center` 启动，桌面条目 `org.mechrevo.ControlCenter.desktop`。
- **系统服务**：`linux/userspace/mechrevo_cc`，以 root 运行，提供只读状态与日用控制的 D-Bus 接口。
- **内核模块**：`linux/kernel/mechrevo_canglong16x`（DKMS），暴露设备节点与 UAPI 头，承载日用控制、性能档位、快捷键派发与电池限充。
- **键盘灯守护进程**：`linux/keyboardd`（Go），独占 ITE8291 键盘 USB 设备。
- **CO / PBO**：`linux/co`，内置 ryzenadj 源码。

## 仓库结构

```
.
├── assets/icc/            # OEM 显示色彩配置（Default.icm, sRGB.icm）
├── linux/                 # 产品源码
│   ├── kernel/            # 内核模块 mechrevo_canglong16x（DKMS）+ UAPI 头
│   ├── userspace/         # Python 系统服务与 CLI（mechrevo_cc）
│   ├── gui/               # GTK4 / libadwaita 图形界面（mechrevo_cc_gui）
│   ├── keyboardd/         # Go 键盘灯守护进程（ITE8291）
│   ├── co/                # 内置 ryzenadj（CO / PBO）
│   ├── packaging/         # systemd 单元、udev 规则、polkit、桌面条目等模板
│   ├── examples/          # 自定义配置样例 JSON
│   ├── tests/             # Python / C 测试与硬件探针
│   ├── install-control-center   # 打包 / 安装暂存脚本
│   └── mechrevo-cc        # CLI 启动器
├── packaging/             # Arch 打包
│   ├── arch/              # 主包 PKGBUILD
│   ├── arch-controls/     # 日用控制子包 PKGBUILD
│   └── arch-previews/     # 可选硬件预览权限子包 PKGBUILD
├── VERSION / BUILD_NUMBER
├── LICENSE
└── README.md
```

## 构建与打包

构建入口为 `packaging/arch/PKGBUILD`，`pkgver` / `pkgrel` 分别读取仓库根的 `VERSION` 与 `BUILD_NUMBER`。在该目录运行 `makepkg`：

```sh
cd packaging/arch && makepkg
```

- **主包** `mechrevo-control-center`：GUI、系统服务、CLI、DKMS 内核模块、keyboardd、单元与策略文件。
- **日用控制子包** `mechrevo-control-center-controls`（`packaging/arch-controls/`）：依赖主包同版本，提供日常输入 / 灯效 / 性能 / 电源控制。
- **预览子包** `mechrevo-control-center-previews`（`packaging/arch-previews/`）：可选的五秒硬件预览权限，与日用控制包互斥。

主要运行时依赖：`gtk4`、`libadwaita`、`python` + `python-gobject`、`dkms`、`libusb`、`colord`、`power-profiles-daemon`、`systemd`；构建额外需要 `go`、`pkgconf`。完整清单见各 `PKGBUILD` 的 `depends` / `makedepends`。

## 安装与启用

安装主包后，在**目标桌面用户会话**中执行一次启用命令（不要在 root 下运行）：

```sh
mechrevo-control-center-activate
```

它会启用用户级键盘灯与显示色彩恢复服务、配置会话快捷键，并通过 `pkexec` 迁移 / 启用系统服务。之后可从应用菜单启动「Mechrevo Control Center」，或运行 `mechrevo-control-center`。

## 关键功能说明

### BAT0 日用限充

从 `0.2.0-44` 起，安装主包与同版本 controls 包并加载新版模块后，MRO57 的 BAT0 提供标准属性 `charge_control_end_threshold`。支持 40–99% 的目标，写入 100 解除。实际停充与解除后复充已在 89% 验证。

```sh
cat /sys/class/power_supply/BAT0/charge_control_end_threshold
echo 89  | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
echo 100 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
```

如需每次启动都使用 89%，在 `/etc/modprobe.d/mechrevo-charge.conf` 加入：

```conf
options mechrevo_canglong16x boot_charge_end_threshold=89
```

此项仅在电池注册时应用一次；默认保留固件现值。修改 sysfs 对当前会话立即生效。取消固定开机目标时，删除此配置文件并向标准属性写入 100。如果桌面电源管理器负责保存上限，可由它单独管理。未提供独立复充下限。

> 也可在「电池与电源 → 充电上限」中操作：显示 BAT0 实际值，选择 40–99%，可选开机应用后点击应用；解除上限恢复 100% 并清除控制中心管理的开机偏好。

### 独显根端口挂起修复

从 `0.2.0-45` 起主包在匹配的 MRO57 上安装并启用 `dgpu-no-pciehp.service`，在开机及睡前按需解绑指定独显根端口的 pciehp。控制中心「诊断与测试 → 日常控制」显示单元、启用链接与实际绑定状态，可卸载或重装。卸载后升级会保留选择，当前已解绑的端口在重启后恢复默认绑定；重装后下次挂起或开机时应用。自定义同名单元由管理员管理。

### 音频唤醒修复

「诊断与测试 → 音频唤醒修复」分别显示本次启动的 CPMACPV4 修订和下次启动配置。安装或卸载需要管理员认证，成功后重启进入普通 CachyOS 主内核。驱动模块和音频表均针对 MRO57。若主内核启动异常，可从 GRUB 选择 LTS，再执行：

```sh
sudo /usr/libexec/mechrevo-control-center-power-settings audio-remove
```

以重建主内核镜像。

## 测试

```sh
# Python 后端测试
python -m unittest discover -s linux/tests -v

# GUI 测试
PYTHONPATH="linux/gui:linux/userspace" python -m unittest discover -s linux/gui/tests -p 'test_*.py' -v

# 键盘守护进程测试
cd linux/keyboardd && go test ./...
```

`linux/tests` 中另有 C 语言 harness 与硬件探针（如 `daily_controls_harness.c`、`wmi_flip_probe/`）。

## 许可证

本项目原创代码采用 [GNU GPL 3.0](LICENSE)（SPDX：`GPL-3.0-only`）。已有独立许可声明的文件沿用各自许可。

打包的键盘守护进程集成 `github.com/google/gousb v1.1.3`，以 Apache License 2.0 分发，许可证文本随包单独提供为 `gousb-Apache-2.0.txt`。内置的 `linux/co/ryzenadj` 保留其原始许可。

本包按用户明确要求分发机器专属的 OEM 显示配置 `Default.icm` 与 `sRGB.icm`。两份文件均含内嵌声明 `Copyright X-Rite, Inc.`，所有权归各自权利人所有。随包收录及此出处说明**不构成任何许可授予**，也不代表已独立确认再分发授权。文件清单与校验值如下：

| 文件 | SHA-256 |
|------|---------|
| `Default.icm` | `499534fa99f50d670e0809113c6b74dc589523a7cacec253f74712da6254c28c` |
| `sRGB.icm` | `46f3338a4f7c8cbc09099b2449736514bf0ad949f42db9d9ee24486a28e18b2f` |

对应 SPDX 许可标识为 `LicenseRef-OEM-Color-Profiles`。

## 供电偏好与 Custom 调参

「电池与电源 → 供电偏好」的两列分别对应插电与电池。性能档与键盘亮度都可以选择“保持现状”；首次安装四项均保持现状。保存需管理员认证，配置位于 `/etc/mechrevo-control-center/supply.json`。匹配电源连续稳定 8 秒后，日用 broker 通过现有具名事务切档，图形会话通过 keyboardd 调整亮度。进入同一供电状态后手动调整会保留到下一次有效切换。升级后重启用户键盘服务或重新登录以加载亮度观察器。

「性能调校 → Custom 调参草稿」可编辑 CPU 三段功耗、温度开关及目标、GPU cTGP、Dynamic Boost 和两组风扇曲线。保存时检查功耗顺序、曲线单调性和编码边界；文件位于 `$XDG_CONFIG_HOME/mechrevo-control-center/custom.json`（默认在 `~/.config`）。重置草稿会保存采自本机原厂运行时的默认值。另一个“恢复风扇”按钮经授权向当前硬件档写入默认表并回读，需要 48 版日用模块。任意草稿应用到硬件仍待负载验证。

### 开机欢迎灯效

在「灯光 → 开机欢迎灯效」选择动画后点「写入欢迎灯效」。页面显示的是编辑值。首次建议沿用现有配色，选择与原欢迎明显不同的动画。需要指定颜色时，可写入前 1–7 个固件色槽。它们可能与日常灯效共用，旧槽色无法从键盘回读。

功能限苍龙 MRO57 与 048d:600b rev 0.03。keyboardd 按顺序发送颜色、欢迎效果和保存指令，再恢复日常灯效并核对 HID 0x88。欢迎配置的持久化需完整关机、按电源键，在 Linux 加载前目视确认。传输详情可在 keyboardd 的用户服务日志中查看。当前已完成软件验证，本机冷启动待验。[HID 协议来源](https://github.com/LiangyuLu-lly/L-Mechrevo/blob/2f019b93d38962a5f3256e305fe9915ddd179326/source/MechrevoLite.Hardware/KeyboardRgb.cs#L1330)
