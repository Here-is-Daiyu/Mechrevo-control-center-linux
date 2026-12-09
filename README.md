# 机械革命苍龙 16X Pro Linux 控制中心

本仓是后续产品开发和发布的主仓库。

本机固件基线为 MRO57。产品源码位于 linux/，Arch 构建入口为 packaging/arch/PKGBUILD；在该目录运行 `makepkg`。可选的日用控制与预览包分别位于 packaging/arch-controls/ 和 packaging/arch-previews/。固件分析、原始报告与实机诊断脚本由相邻 Mechrevo 仓库维护。

## BAT0 日用限充

从 0.2.0-44 起，安装主包与同版本 controls 包并加载新版模块后，MRO57 的 BAT0 提供标准属性 `charge_control_end_threshold`。支持 40–99% 的目标，写入 100 解除。实际停充与解除后复充已在 89% 验证。

```sh
cat /sys/class/power_supply/BAT0/charge_control_end_threshold
echo 89 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
echo 100 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
```

如需每次启动都使用 89%，在 `/etc/modprobe.d/mechrevo-charge.conf` 加入：

```conf
options mechrevo_canglong16x boot_charge_end_threshold=89
```

此项仅在电池注册时应用一次；默认保留固件现值。修改 sysfs 对当前会话立即生效。取消固定开机目标时，删除此配置文件并向标准属性写入 100。如果桌面电源管理器负责保存上限，可由它单独管理。未提供独立复充下限。

## 许可证

本项目原创代码采用 [GNU GPL 3.0](LICENSE)（SPDX：`GPL-3.0-only`）。已有独立许可声明的文件沿用各自许可。

Third-party components retain their own licenses. The packaged keyboard
daemon incorporates github.com/google/gousb v1.1.3, which is distributed
under the Apache License 2.0. Its license text is shipped separately as
gousb-Apache-2.0.txt.

The package also distributes the machine-specific OEM display profiles
Default.icm and sRGB.icm at the user's explicit direction. Both files carry
the embedded notice `Copyright X-Rite, Inc.` and remain the property of their
respective rightsholder. Their inclusion and this provenance notice does not
represent a license grant or a claim that redistribution permission has been
independently confirmed. See OEM_COLOR_PROFILES.md in the installed
documentation for exact hashes and collection provenance.

## 独显根端口挂起修复

从 0.2.0-45 起主包在匹配的 MRO57 上安装并启用 `dgpu-no-pciehp.service`，在开机及睡前按需解绑指定独显根端口的 pciehp。控制中心「诊断与测试 → 日常控制」显示单元、启用链接与实际绑定状态，可卸载或重装。卸载后升级会保留选择，当前已解绑的端口在重启后恢复默认绑定。重装后下次挂起或开机时应用。自定义同名单元由管理员管理。

## 电池与音频设置

「电池与电源 → 充电上限」显示 BAT0 实际值。选择 40–99%，可选开机应用，然后点击应用。解除上限恢复 100% 并清除控制中心管理的开机偏好。

「诊断与测试 → 音频唤醒修复」分别显示本次启动的 CPMACPV4 修订和下次启动配置。安装或卸载需要管理员认证，成功后重启进入普通 CachyOS 主内核。驱动模块和音频表均针对 MRO57。若主内核启动异常，可从 GRUB 选择 LTS，再执行 `sudo /usr/libexec/mechrevo-control-center-power-settings audio-remove` 重建主内核镜像。
