#!/usr/bin/env python3
"""Stage and audit the production read-only D-Bus service installation."""

from __future__ import annotations

import configparser
import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


LINUX = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LINUX / "userspace"))
INSTALLER = LINUX / "install-control-center"
VERSION = (LINUX.parent / "VERSION").read_text(encoding="utf-8").strip()
BUILD_NUMBER = (
    LINUX.parent / "BUILD_NUMBER"
).read_text(encoding="utf-8").strip()
PACKAGE_RELEASE = f"{VERSION}-{BUILD_NUMBER}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keyboard-binary", type=Path)
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mechrevo-service-install-") as directory:
        root = Path(directory)
        command = [sys.executable, str(INSTALLER), "--destdir", str(root)]
        if arguments.keyboard_binary is not None:
            command.extend(["--keyboard-binary", str(arguments.keyboard_binary)])
        subprocess.run(
            command,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        launcher = root / "usr/libexec/mechrevo-control-center-service"
        unit = root / "usr/lib/systemd/system/mechrevo-control-center.service"
        modules_load = root / "usr/lib/modules-load.d/mechrevo-control-center.conf"
        modprobe = root / "usr/lib/modprobe.d/mechrevo-control-center.conf"
        keyboard_daemon = root / "usr/libexec/mechrevo-control-center-keyboardd"
        keyboard_unit = root / "usr/lib/systemd/user/mechrevo-control-center-keyboard.service"
        color_recovery_unit = root / (
            "usr/lib/systemd/user/"
            "mechrevo-control-center-display-color-recovery.service"
        )
        activation = root / "usr/share/dbus-1/system-services/org.mechrevo.ControlCenter1.service"
        policy = root / "usr/share/dbus-1/system.d/org.mechrevo.ControlCenter1.conf"
        udev = root / "usr/lib/udev/rules.d/70-mechrevo-control-center-ite8291.rules"
        backlight_rule = root / "usr/lib/udev/rules.d/99-zz-mechrevo-kbd-backlight.rules"
        cli = root / "usr/lib/mechrevo-control-center/mechrevo-cc"
        package = root / "usr/lib/mechrevo-control-center/userspace/mechrevo_cc"
        gui_package = root / "usr/lib/mechrevo-control-center/gui/mechrevo_cc_gui"
        gui_launcher = root / "usr/bin/mechrevo-control-center"
        activation_helper = root / "usr/bin/mechrevo-control-center-activate"
        desktop = root / "usr/share/applications/org.mechrevo.ControlCenter.desktop"
        documentation = root / "usr/share/doc/mechrevo-control-center/README.md"
        color_profiles = root / "usr/share/color/icc/mechrevo-control-center"
        default_icc = color_profiles / "Default.icm"
        srgb_icc = color_profiles / "sRGB.icm"
        project_license = root / "usr/share/licenses/mechrevo-control-center/LICENSE"
        gousb_license = root / "usr/share/licenses/mechrevo-control-center/gousb-Apache-2.0.txt"
        keymap = root / "usr/share/mechrevo-control-center/keymap_phys.json"
        examples = root / "usr/lib/mechrevo-control-center/examples"
        dkms = root / f"usr/src/mechrevo-control-center-{PACKAGE_RELEASE}"
        required = (
            launcher, unit, keyboard_daemon, keyboard_unit, color_recovery_unit,
            activation, policy,
            udev, backlight_rule, cli, gui_launcher, activation_helper, desktop, documentation,
            default_icc, srgb_icc,
            project_license, gousb_license, keymap, modules_load, modprobe,
            examples / "custom-runtime-default.json",
            examples / "custom-validation-variants.json",
            dkms / "dkms.conf", dkms / "dkms-build", dkms / "Makefile",
            dkms / "mechrevo_canglong16x.c",
            dkms / "mechrevo_canglong16x_uapi.h",
            dkms / "mechrevo_daily_controls.h",
            dkms / "mechrevo_daily_performance.h",
            dkms / "mechrevo_hotkey_dispatch.h",
            dkms / "mechrevo_kbd_backlight.h",
            package / "service.py", package / "status_cache.py",
            package / "profile_sync.py", package / "keyboard_light.py",
            package / "logo_preview.py", package / "preview_authorization.py",
            package / "preview_requests.py", package / "preview_native.py",
            package / "preview_tasks.py", package / "preview_service.py",
            package / "daily_controls.py", package / "daily_tasks.py", package / "daily_service.py",
            gui_package / "daily_client.py", gui_package / "daily_protocol.py",
            gui_package / "preview_client.py", gui_package / "preview_page.py",
            gui_package / "input_sync.py", gui_package / "touchpad.py",
            gui_package / "session_controls.py", gui_package / "session_page.py",
            package / "ui_preferences.py", package / "mode_effect.py",
            gui_package / "application.py", gui_package / "model.py",
            gui_package / "ui_text.py",
        )
        assert all(path.exists() for path in required)
        assert stat.S_IMODE(launcher.stat().st_mode) == 0o755
        assert stat.S_IMODE(keyboard_daemon.stat().st_mode) == 0o755
        assert stat.S_IMODE(gui_launcher.stat().st_mode) == 0o755
        assert stat.S_IMODE(activation_helper.stat().st_mode) == 0o755
        assert stat.S_IMODE(cli.stat().st_mode) == 0o755
        assert stat.S_IMODE((dkms / "dkms-build").stat().st_mode) == 0o755
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o644 for path in (
            unit, keyboard_unit, color_recovery_unit, activation, policy, udev, backlight_rule, desktop,
            documentation, project_license, gousb_license, keymap,
            default_icc, srgb_icc,
            modules_load, modprobe, dkms / "dkms.conf", dkms / "Makefile",
            dkms / "mechrevo_canglong16x.c",
            dkms / "mechrevo_canglong16x_uapi.h",
            dkms / "mechrevo_daily_controls.h",
            dkms / "mechrevo_daily_performance.h",
            dkms / "mechrevo_hotkey_dispatch.h",
            dkms / "mechrevo_kbd_backlight.h",
        ))
        assert project_license.read_bytes() == (LINUX.parent / "LICENSE").read_bytes()
        assert "Apache License" in gousb_license.read_text(encoding="utf-8")
        expected_icc_hashes = {
            default_icc: "499534fa99f50d670e0809113c6b74dc589523a7cacec253f74712da6254c28c",
            srgb_icc: "46f3338a4f7c8cbc09099b2449736514bf0ad949f42db9d9ee24486a28e18b2f",
        }
        assert {
            path: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in expected_icc_hashes
        } == expected_icc_hashes

        service_file = configparser.ConfigParser(interpolation=None)
        service_file.read(activation, encoding="utf-8")
        assert service_file["D-BUS Service"]["Name"] == "org.mechrevo.ControlCenter1"
        assert service_file["D-BUS Service"]["Exec"] == str(Path("/usr/libexec/mechrevo-control-center-service"))
        assert service_file["D-BUS Service"]["SystemdService"] == "mechrevo-control-center.service"

        unit_file = configparser.ConfigParser(interpolation=None, strict=False)
        unit_file.optionxform = str
        unit_file.read(unit, encoding="utf-8")
        assert unit_file["Service"]["Type"] == "dbus"
        assert unit_file["Service"]["BusName"] == "org.mechrevo.ControlCenter1"
        assert unit_file["Service"]["ExecStart"] == "/usr/libexec/mechrevo-control-center-service"
        assert unit_file["Service"]["NoNewPrivileges"] == "yes"
        assert unit_file["Service"]["Restart"] == "on-failure"
        assert unit_file["Service"]["RuntimeDirectory"] == "mechrevo-control-center"
        assert unit_file["Service"]["PrivateDevices"] == "no"
        assert unit_file["Service"]["DevicePolicy"] == "closed"
        assert unit_file["Service"]["DeviceAllow"] == (
            "/dev/mechrevo-canglong16x r"
        )

        keyboard_service = configparser.ConfigParser(interpolation=None, strict=False)
        keyboard_service.optionxform = str
        keyboard_service.read(keyboard_unit, encoding="utf-8")
        assert keyboard_service["Service"]["ExecStart"].startswith(
            "/usr/libexec/mechrevo-control-center-keyboardd "
        )
        assert "--legacy-config=" in keyboard_service["Service"]["ExecStart"]
        assert "--keymap=/usr/share/mechrevo-control-center/keymap_phys.json" in (
            keyboard_service["Service"]["ExecStart"]
        )
        assert keyboard_service["Service"]["RuntimeDirectory"] == "mechrevo-control-center"
        assert keyboard_service["Service"]["RestrictAddressFamilies"] == "AF_UNIX AF_NETLINK"
        assert keyboard_service["Service"]["ProtectHome"] == "read-only"
        color_recovery_service = configparser.ConfigParser(
            interpolation=None, strict=False
        )
        color_recovery_service.optionxform = str
        color_recovery_service.read(color_recovery_unit, encoding="utf-8")
        assert color_recovery_service["Unit"]["ConditionPathExists"] == (
            "%S/mechrevo-control-center/display-color-rollback.json"
        )
        assert color_recovery_service["Service"]["ExecStartPre"] == (
            "/usr/bin/gdbus wait --session --timeout=30 "
            "org.gnome.Mutter.DisplayConfig"
        )
        assert color_recovery_service["Service"]["ExecStart"].endswith(
            "recover-display-color-profile --settle-seconds 15"
        )
        assert color_recovery_service["Service"]["ProtectHome"] == "read-only"
        assert color_recovery_service["Service"]["StateDirectory"] == (
            "mechrevo-control-center"
        )
        activation_helper_text = activation_helper.read_text(encoding="utf-8")
        assert "mechrevo-control-center-keyboard.service" in activation_helper_text
        assert (
            "mechrevo-control-center-display-color-recovery.service"
            in activation_helper_text
        )
        udev_text = udev.read_text(encoding="utf-8")
        assert 'ENV{ID_INPUT_KEYBOARD}=="1"' in udev_text
        assert 'KERNELS=="serio0"' in udev_text
        assert 'ID_INPUT_MOUSE' not in udev_text
        assert 'ID_INPUT_TOUCHPAD' not in udev_text
        assert 'GROUP="input"' not in udev_text
        assert "SetIdleTimer" in (package / "keyboard_light.py").read_text(
            encoding="utf-8"
        )
        assert modules_load.read_text(encoding="utf-8").splitlines()[-1] == (
            "mechrevo_canglong16x"
        )
        modprobe_text = modprobe.read_text(encoding="utf-8")
        assert "allow_unsafe_writes=0" in modprobe_text
        assert "expected_project_id=-1" in modprobe_text
        assert "enable_screen_flip_hotkey=0" in modprobe_text
        assert "screen_flip_validation_seconds=0" in modprobe_text
        dkms_text = (dkms / "dkms.conf").read_text(encoding="utf-8")
        assert f'PACKAGE_VERSION="{PACKAGE_RELEASE}"' in dkms_text
        assert 'AUTOINSTALL="yes"' in dkms_text
        assert "@PACKAGE_RELEASE@" not in dkms_text
        dkms_build_text = (dkms / "dkms-build").read_text(encoding="utf-8")
        assert "CONFIG_CC_IS_CLANG=y" in dkms_build_text
        assert "CONFIG_CC_IS_GCC=y" in dkms_build_text
        assert "LLVM=1" in dkms_build_text

        tree = ET.parse(policy)
        assert tree.getroot().tag == "busconfig"
        assert tree.find(".//allow[@own='org.mechrevo.ControlCenter1']") is not None
        assert tree.find(".//allow[@send_destination='org.mechrevo.ControlCenter1']") is not None

        audited = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (launcher, unit, color_recovery_unit, activation, policy)
        )
        assert "Apply" not in audited
        assert "apply-" not in audited
        # Default packaging includes optional code but never enables preview privileges.
        assert not (root / "usr/share/polkit-1/actions/org.mechrevo.controlcenter.preview-logo.policy").exists()
        assert not (root / "usr/share/polkit-1/actions/org.mechrevo.controlcenter.preview-hardware.policy").exists()
        assert not (root / "usr/share/polkit-1/actions/org.mechrevo.controlcenter.daily-controls.policy").exists()
        assert not (root / "usr/lib/modprobe.d/mechrevo-control-center-daily.conf").exists()
        assert "--enable-daily-controls" not in launcher.read_text(encoding="utf-8")
        assert "--enable-short-previews" not in launcher.read_text(encoding="utf-8")
        assert "CAP_SYS_ADMIN" not in unit.read_text(encoding="utf-8")
        assert "--profile-sync" in launcher.read_text(encoding="utf-8")
        assert ":9877" not in (package / "keyboard_light.py").read_text(encoding="utf-8")
        subprocess.run(
            ["/bin/sh", "-n", str(launcher)],
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["/bin/sh", "-n", str(dkms / "dkms-build")],
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for source in package.glob("*.py"):
            compile(source.read_text(encoding="utf-8"), str(source), "exec")
        for source in gui_package.glob("*.py"):
            compile(source.read_text(encoding="utf-8"), str(source), "exec")
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(package.parent)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        help_result = subprocess.run(
            [sys.executable, "-m", "mechrevo_cc.service", "--help"],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
        )
        assert help_result.returncode == 0, help_result.stderr
        assert "--bus" in help_result.stdout
        cli_help = subprocess.run(
            [sys.executable, "-m", "mechrevo_cc", "--help"],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
        )
        assert cli_help.returncode == 0, cli_help.stderr
        assert "status" in cli_help.stdout
        manifest_path = root / "usr/share/mechrevo-control-center/build-info.json"
        manifest = json.loads(manifest_path.read_text())
        assert manifest["package_release"] == PACKAGE_RELEASE
        assert manifest["component"] == "mechrevo-control-center"
        assert all(hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
                   for name, digest in manifest["files"].items())
        assert set(manifest["files"]) == {
            path.relative_to(root).as_posix() for path in root.rglob("*")
            if path.is_file() and path != manifest_path
        }
        assert manifest["files"][f"usr/src/mechrevo-control-center-{PACKAGE_RELEASE}/mechrevo_canglong16x.c"] == hashlib.sha256(
            (LINUX / "kernel/mechrevo_canglong16x.c").read_bytes()).hexdigest()
        assert not (root / "usr/lib/systemd/system/mechrevo-control-center.service.d").exists()
    with tempfile.TemporaryDirectory(prefix="mechrevo-preview-install-") as directory:
        root = Path(directory)
        subprocess.run([sys.executable, str(INSTALLER), "--destdir", str(root), "--preview-session-only"],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        manifest_path = root / "usr/share/mechrevo-control-center-previews/build-info.json"
        manifest = json.loads(manifest_path.read_text())
        assert manifest["package_release"] == PACKAGE_RELEASE
        assert set(manifest["files"]) == {
            "usr/share/polkit-1/actions/org.mechrevo.controlcenter.preview-logo.policy",
            "usr/share/polkit-1/actions/org.mechrevo.controlcenter.preview-hardware.policy",
            "usr/lib/systemd/system/mechrevo-control-center.service.d/50-short-previews.conf",
            "usr/share/licenses/mechrevo-control-center-previews/LICENSE",
        }
        assert {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()} == (
            set(manifest["files"]) | {manifest_path.relative_to(root).as_posix()})
        actions = []
        for name, digest in manifest["files"].items():
            path = root / name
            assert stat.S_IMODE(path.stat().st_mode) == 0o644
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            if path.suffix == ".policy":
                for action in ET.parse(path).findall("action"):
                    actions.append(action.attrib["id"])
                    assert action.findtext("defaults/allow_active") == "auth_admin"
                    assert action.findtext("defaults/allow_inactive") == "no"
                    assert action.findtext("defaults/allow_any") == "no"
        from mechrevo_cc.preview_requests import POLICY_ACTIONS
        assert set(actions) == set(POLICY_ACTIONS.values())
        dropin = (root / "usr/lib/systemd/system/mechrevo-control-center.service.d/50-short-previews.conf").read_text()
        assert "--enable-short-previews" in dropin and "--profile-sync" not in dropin
        assert "CapabilityBoundingSet=\nCapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_SYS_ADMIN" in dropin
        assert "DeviceAllow=\nDeviceAllow=/dev/mechrevo-canglong16x rw" in dropin
        assert "StateDirectory=mechrevo-control-center/previews" in dropin
        assert "allow_unsafe_writes" not in dropin
        assert "expected_project_id" not in dropin
        refused = subprocess.run([sys.executable, str(INSTALLER), "--preview-session-only"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert refused.returncode != 0 and b"non-root --destdir" in refused.stderr
    with tempfile.TemporaryDirectory(prefix="mechrevo-daily-install-") as directory:
        root = Path(directory)
        subprocess.run([sys.executable, str(INSTALLER), "--destdir", str(root), "--daily-controls-only"],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        manifest = json.loads((root / "usr/share/mechrevo-control-center-controls/build-info.json").read_text())
        assert manifest["package_release"] == PACKAGE_RELEASE
        assert all(hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
                   for name, digest in manifest["files"].items())
        from mechrevo_cc.daily_controls import POLICY_ACTIONS as DAILY_ACTIONS
        policy = root / "usr/share/polkit-1/actions/org.mechrevo.controlcenter.daily-controls.policy"
        actions = ET.parse(policy).findall("action")
        assert {a.attrib["id"] for a in actions} == set(DAILY_ACTIONS.values())
        for action in actions:
            assert action.findtext("defaults/allow_active") == "auth_admin"
            assert action.findtext("defaults/allow_inactive") == "no"
            assert action.findtext("defaults/allow_any") == "no"
        dropin = (root / "usr/lib/systemd/system/mechrevo-control-center.service.d/50-daily-controls.conf").read_text()
        assert "--enable-daily-controls" in dropin and "--profile-sync" in dropin
        assert "--enable-short-previews" not in dropin
        mux_helper = "usr/libexec/mechrevo-control-center-mux"
        assert stat.S_IMODE((root / mux_helper).stat().st_mode) == 0o755
        mux_policy = root / "usr/share/polkit-1/actions/org.mechrevo.controlcenter.mux.policy"
        mux_action, = ET.parse(mux_policy).findall("action")
        assert mux_action.findtext("defaults/allow_active") == "auth_admin"
        assert mux_action.findtext("defaults/allow_inactive") == mux_action.findtext("defaults/allow_any") == "no"
        assert {a.get("key"): a.text for a in mux_action.findall("annotate")} == {
            "org.freedesktop.policykit.exec.path": "/" + mux_helper,
            "org.freedesktop.policykit.exec.argv1": "stage",
        }
        mux_unit = "mechrevo-control-center-mux-verify.service"
        assert f"Wants={mux_unit}" in dropin
        assert f"ExecStart=/{mux_helper} verify-boot" in (root / "usr/lib/systemd/system" / mux_unit).read_text()
        config = (root / "usr/lib/modprobe.d/mechrevo-control-center-daily.conf").read_text()
        assert "enable_daily_controls=1" in config and "allow_unsafe_writes=1" not in config
        refused = subprocess.run([sys.executable, str(INSTALLER), "--daily-controls-only"], capture_output=True)
        assert refused.returncode and b"non-root --destdir" in refused.stderr
        # Direct staging also refuses mixed deployments, before copying permissions.
        refused = subprocess.run([sys.executable, str(INSTALLER), "--preview-session-only", "--destdir", str(root)], capture_output=True)
        assert refused.returncode and b"mutually exclusive" in refused.stderr
    for folder, conflict in (("arch-controls", "mechrevo-control-center-previews"),
                             ("arch-previews", "mechrevo-control-center-controls")):
        srcinfo = (LINUX.parent / "packaging" / folder / ".SRCINFO").read_text()
        assert f"conflicts = {conflict}" in srcinfo
        assert f"depends = mechrevo-control-center={PACKAGE_RELEASE}" in srcinfo
    print("Unified install smoke: PASS (GTK, system broker, profile sync, keyboard owner, color recovery; system D-Bus has no Apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
