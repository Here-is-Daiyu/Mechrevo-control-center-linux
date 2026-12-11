from __future__ import annotations

import re
import unittest
from pathlib import Path

KERNEL_SOURCE = (
    Path(__file__).resolve().parents[1]
    / "kernel"
    / "mechrevo_canglong16x.c"
).read_text(encoding="utf-8")


def function_body(name: str) -> str:
    match = re.search(
        rf"static [^\n]+\b{re.escape(name)}\([^;{{]+\)\n\{{",
        KERNEL_SOURCE,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"kernel function not found: {name}")

    start = match.end()
    depth = 1
    for index in range(start, len(KERNEL_SOURCE)):
        if KERNEL_SOURCE[index] == "{":
            depth += 1
        elif KERNEL_SOURCE[index] == "}":
            depth -= 1
            if depth == 0:
                return KERNEL_SOURCE[start:index]
    raise AssertionError(f"unterminated kernel function: {name}")


def assert_order(test: unittest.TestCase, text: str, tokens: list[str]) -> None:
    positions = [text.index(token) for token in tokens]
    test.assertEqual(positions, sorted(positions), tokens)


class KernelContractTests(unittest.TestCase):
    def test_fan_write_order_matches_userspace_plan(self) -> None:
        body = function_body("mcc_write_fan_table")
        assert_order(self, body, [
            "EC_CPU_UP_BASE",
            "EC_CPU_DOWN_BASE",
            "EC_CPU_DUTY_BASE",
            "EC_GPU_UP_BASE",
            "EC_GPU_DOWN_BASE",
            "EC_GPU_DUTY_BASE",
        ])

    def test_custom_transaction_disables_table_before_write(self) -> None:
        body = function_body("mcc_apply_custom_profile")
        assert_order(self, body, [
            "mcc_read_raw_state",
            "mcc_raw_state_fan_command",
            "GPU_CTGP_CONTROL_BIT",
            "GPU_DB_CONTROL_BIT",
            "GPU_DB_ENABLE_BIT",
            "EC_CUSTOM_STATUS",
            "CUSTOM_STATUS_BIT",
            "EC_FAN_MODE",
            "EC_CUSTOM_COMMAND",
            "before.ram_fan_control & ~RAM_FAN_CONTROL_BIT",
            "mcc_write_fan_table",
            "mcc_verify_fan_table",
            "EC_FAN_RESPECTIVE",
            "before.ram_fan_control | RAM_FAN_CONTROL_BIT",
            "EC_CPU_SPL",
            "MCC_CUSTOM_CTGP_CONTROL_ENABLED",
            "EC_GPU_CTGP_DELTA",
            "EC_GPU_DB_TPP",
            "EC_FAN_SWITCH",
            "mcc_transaction_wait_mode",
        ])
        self.assertIn("pre-profile-gpu-controls", body)
        self.assertIn("fan-table-committed", body)
        self.assertIn("cpu-profile-committed", body)
        self.assertIn("gpu-profile-committed", body)
        self.assertIn("before-authoritative-wait", body)

    def test_fan_table_has_a_second_complete_readback_pass(self) -> None:
        body = function_body("mcc_verify_fan_table")
        for token in (
            "EC_CPU_UP_BASE", "EC_CPU_DOWN_BASE", "EC_CPU_DUTY_BASE",
            "EC_GPU_UP_BASE", "EC_GPU_DOWN_BASE", "EC_GPU_DUTY_BASE",
        ):
            self.assertIn(token, body)
        self.assertIn("profile->cpu_duty[i] * 2", body)
        self.assertIn("profile->gpu_duty[i] * 2", body)

    def test_restore_keeps_automatic_policy_on_partial_failure(self) -> None:
        body = function_body("mcc_write_raw_state")
        self.assertIn("if (!first_error)", body)
        assert_order(self, body, [
            "state->ram_fan_control & ~RAM_FAN_CONTROL_BIT",
            "EC_CPU_UP_BASE",
            "EC_GPU_DUTY_BASE",
            "if (!first_error)",
            "MCC_RESTORE(EC_RAM_FAN_CONTROL, state->ram_fan_control)",
        ])

    def test_restore_preserves_persistent_bits_in_shared_registers(self) -> None:
        body = function_body("mcc_write_raw_state")
        self.assertIn(
            "MCC_RESTORE_BITS(EC_CUSTOM_COMMAND, CUSTOM_COMMAND_BIT",
            body,
        )
        self.assertIn(
            "MCC_RESTORE_BITS(EC_LOGO_MODE, LOGO_MIX_BIT",
            body,
        )
        self.assertNotIn(
            "MCC_RESTORE(EC_CUSTOM_COMMAND, state->custom_command)",
            body,
        )
        self.assertNotIn(
            "MCC_RESTORE(EC_LOGO_MODE, state->logo_mode)",
            body,
        )
        self.assertIn("current_logo_mode & LOGO_MIX_BIT", body)

    def test_failed_rollback_retains_original_lease(self) -> None:
        failure = function_body("mcc_transaction_failure")
        ioctl = function_body("mcc_ioctl")
        self.assertIn("return -EUCLEAN", failure)
        self.assertIn("if (ret == -EUCLEAN)", ioctl)
        self.assertIn("if (!session->restore_valid)", ioctl)
        self.assertIn("session->restore = initial", ioctl)
        self.assertIn("session->restore_forced = true", ioctl)
        self.assertIn("ret = -EUCLEAN;\n\t\tgoto unlock;", ioctl)
        self.assertIn("ret == -EUCLEAN && session->restore_valid", ioctl)
        self.assertIn("mod_delayed_work(system_wq, &mdev->lease_work, 0)", ioctl)

    def test_new_lease_requires_reconstructable_original_mode(self) -> None:
        ioctl = function_body("mcc_ioctl")
        assert_order(self, ioctl, [
            "mcc_read_raw_state(mdev, &initial)",
            "mcc_raw_state_fan_command(&initial",
            "switch (operation)",
        ])

    def test_uapi_does_not_expose_raw_firmware_access(self) -> None:
        uapi = (
            Path(__file__).resolve().parents[1]
            / "kernel"
            / "mechrevo_canglong16x_uapi.h"
        ).read_text(encoding="utf-8")
        self.assertNotRegex(uapi, r"(?i)read_ec|write_ec|raw_ec|acpi_method")
        self.assertIn("MCC_IOC_END_LEASE", uapi)
        self.assertIn("MCC_IOC_SET_INPUT_KEY_STATE", uapi)
        self.assertIn("MCC_CUSTOM_CTGP_CONTROL_ENABLED", uapi)
        self.assertIn("MCC_SUPPORT_FULL_FAN_TABLE_VERIFY", uapi)
        self.assertIn("MCC_SUPPORT_INPUT_KEY_STATE", uapi)
        self.assertIn("MCC_SUPPORT_INPUT_KEY_WRITE", uapi)

    def test_input_key_writes_are_named_masked_and_authoritatively_read(self) -> None:
        setter = function_body("mcc_set_input_key_state")
        waiter = function_body("mcc_wait_input_key_state")
        ioctl = function_body("mcc_ioctl")
        self.assertIn("MCC_IOC_SET_INPUT_KEY_STATE", ioctl)
        self.assertIn("MCC_INPUT_WIN_KEY_LOCKED", setter)
        self.assertIn("EC_LOGO_MODE", setter)
        self.assertIn("WIN_KEY_TRIGGER_BIT", setter)
        self.assertIn("MCC_INPUT_FN_KEY_ENABLED", setter)
        self.assertIn("FN_KEY_ENABLED_BIT", setter)
        self.assertIn("MCC_INPUT_COPILOT_KEY_LOCKED", setter)
        self.assertIn("COPILOT_KEY_LOCKED_BIT", setter)
        self.assertGreaterEqual(setter.count("mcc_ec_update_bits_verified"), 2)
        self.assertIn("mcc_read_input_key_state", waiter)
        self.assertIn("-ETIMEDOUT", waiter)
        self.assertNotRegex(
            Path(__file__).resolve().parents[1]
            .joinpath("kernel", "mechrevo_canglong16x_uapi.h")
            .read_text(encoding="utf-8"),
            r"(?i)(offset|mask).*mcc_input_key_request",
        )

    def test_input_key_lease_restores_one_named_state(self) -> None:
        ioctl = function_body("mcc_ioctl")
        restore = function_body("mcc_restore_session")
        self.assertIn("session->input_restore", restore)
        self.assertIn("mcc_set_input_key_state", restore)
        self.assertIn("mcc_write_raw_state", restore)
        self.assertIn("One input write per lease", ioctl)
        self.assertIn("session->input_restore_selector", ioctl)
        self.assertIn("session->input_restore_value", ioctl)
        self.assertIn("operation == MCC_WRITE_INPUT_KEY_STATE", ioctl)
        self.assertIn("mcc_restore_session(mdev, session)", ioctl)

    def test_explicit_lease_end_is_synchronous_and_retryable(self) -> None:
        ioctl = function_body("mcc_ioctl")
        lease = function_body("mcc_lease_work")
        release = function_body("mcc_release")
        self.assertIn("command == MCC_IOC_END_LEASE", ioctl)
        self.assertIn("mcc_restore_session(mdev, session)", ioctl)
        self.assertIn("if (!ret)", ioctl)
        self.assertIn("session->restore_valid = false", ioctl)
        self.assertIn("session->restore_forced = true", ioctl)
        self.assertIn("session->restore_forced", ioctl)
        self.assertIn("owner->restore_forced = true", lease)
        self.assertIn("mod_delayed_work", lease)
        self.assertIn("retrying in background", release)
        self.assertIn("session->detached = true", release)
        self.assertIn("__module_get(THIS_MODULE)", release)
        opened = function_body("mcc_open")
        self.assertIn("mdev->recovery_pin_held && !mdev->owner", opened)
        self.assertIn("module_put(THIS_MODULE)", opened)
        lease_state = function_body("lease_state_show")
        self.assertIn('"rollback-pending"', lease_state)
        self.assertIn('"active"', lease_state)
        self.assertIn('"idle"', lease_state)

    def test_recovery_pin_is_single_held_across_detached_rollbacks(self) -> None:
        release = function_body("mcc_release")
        assert_order(self, release, [
            "if (!mdev->recovery_pin_held)",
            "__module_get(THIS_MODULE)",
            "mdev->recovery_pin_held = true",
        ])
        self.assertEqual(release.count("__module_get(THIS_MODULE)"), 1)
        self.assertIn("mdev->recovery_pin_held && !mdev->owner", release)
        self.assertIn("mdev->recovery_pin_held = false", release)
        self.assertIn("module_put(THIS_MODULE)", release)

    def test_suspend_error_still_drains_detached_lease_cleanup(self) -> None:
        suspend = function_body("mcc_suspend")
        gate = suspend.index("ret = mcc_screen_flip_gate_restore(mdev)")
        self.assertLess(suspend.index("detached_owner = mdev->owner"), gate)
        cleanup = suspend[gate:]
        assert_order(self, cleanup, [
            "ret = mcc_screen_flip_gate_restore(mdev)",
            "if (!ret)",
            "mutex_unlock(&mdev->lock)",
            "cancel_delayed_work_sync(&mdev->screen_flip_validation_work)",
            "cancel_delayed_work_sync(&mdev->lease_work)",
            "mcc_session_release(detached_owner)",
            "return ret",
        ])
        self.assertNotIn(
            "if (ret) {\n\t\tmutex_unlock(&mdev->lock);\n\t\treturn ret;",
            cleanup,
        )

    def test_suspend_rollback_failure_enters_recovery_terminal(self) -> None:
        suspend = function_body("mcc_suspend")
        failure = suspend[
            suspend.index("if (mcc_restore_session(mdev, mdev->owner))"):
            suspend.index("if (mdev->owner->detached)")
        ]
        assert_order(self, failure, [
            "mdev->owner->restore_forced = true",
            "mod_delayed_work(system_wq, &mdev->lease_work, 0)",
            "mutex_unlock(&mdev->lock)",
            "return -EIO",
        ])
        self.assertIn("retrying in background", failure)

    def test_manual_driver_unbind_is_suppressed(self) -> None:
        self.assertIn(".suppress_bind_attrs = true", KERNEL_SOURCE)

    def test_platform_callbacks_use_driver_data_not_acpi_container_cast(self) -> None:
        # These callbacks now receive a platform device. An ACPI container cast
        # still compiles but would access the wrong object at runtime.
        self.assertNotIn("to_acpi_device(dev)", KERNEL_SOURCE)
        self.assertNotIn("acpi_driver_data(", KERNEL_SOURCE)
        self.assertIn(".acpi_match_table = mcc_acpi_ids", KERNEL_SOURCE)
        for name in ("mcc_suspend", "mcc_resume", "lease_state_show",
                     "writes_enabled_show", "screen_flip_ap_present_show"):
            self.assertIn("dev_get_drvdata(dev)", function_body(name))
        probe = function_body("mcc_probe")
        assert_order(self, probe, [
            "ACPI_COMPANION(dev)", "if (!adev)", "mcc_dmi_matches()",
            'acpi_has_method(adev->handle, "ECRR")',
            "platform_set_drvdata(pdev, mdev)",
            "device_add_group(dev, &mcc_attribute_group)",
            "misc_register(&mdev->miscdev)",
        ])
        self.assertIn("mdev->miscdev.parent = dev", probe)

    def test_acpi_companion_lives_until_last_open_session_releases(self) -> None:
        probe = function_body("mcc_probe")
        assert_order(self, probe, [
            "acpi_dev_get(adev)", "kref_init(&mdev->refcount)",
            "misc_register(&mdev->miscdev)",
        ])
        self.assertIn("kref_get(&mdev->refcount)", function_body("mcc_open"))
        self.assertIn("kref_put(&mdev->refcount, mcc_device_release)",
                      function_body("mcc_session_release"))
        assert_order(self, function_body("mcc_device_release"), [
            "acpi_dev_put(mdev->adev)", "kfree(mdev)",
        ])
        # Neither probe unwind nor removal may release the companion early.
        for body in (probe, function_body("mcc_remove")):
            self.assertNotIn("acpi_dev_put", body)
            self.assertIn("kref_put(&mdev->refcount, mcc_device_release)", body)

    def test_platform_remove_drains_restore_before_clearing_driver_data(self) -> None:
        assert_order(self, function_body("mcc_remove"), [
            "mdev->removed = true",
            "cancel_delayed_work_sync(&mdev->screen_flip_validation_work)",
            "mcc_screen_flip_gate_restore(mdev)",
            "mcc_restore_session(mdev, mdev->owner)",
            "cancel_delayed_work_sync(&mdev->lease_work)",
            "misc_deregister(&mdev->miscdev)",
            "device_remove_group(dev, &mcc_attribute_group)",
            "mcc_primary_device = NULL",
            "platform_set_drvdata(pdev, NULL)",
            "kref_put(&mdev->refcount, mcc_device_release)",
        ])
        assert_order(self, function_body("mcc_exit"), [
            "wmi_driver_unregister(&mcc_screen_flip_driver)",
            "platform_driver_unregister(&mcc_platform_driver)",
        ])

    def test_screen_flip_handler_is_named_and_default_off(self) -> None:
        self.assertIn("static bool enable_screen_flip_hotkey;", KERNEL_SOURCE)
        self.assertIn(
            "module_param(enable_screen_flip_hotkey, bool, 0400)",
            KERNEL_SOURCE,
        )
        self.assertIn("ABBC0F72-8EA1-11D1-00A0-C90629100000", KERNEL_SOURCE)
        self.assertIn("KEY_ROTATE_DISPLAY", KERNEL_SOURCE)
        self.assertNotIn("module_acpi_driver(mcc_acpi_driver)", KERNEL_SOURCE)
        assert_order(self, KERNEL_SOURCE, [
            "platform_driver_register(&mcc_platform_driver)",
            "wmi_driver_register(&mcc_screen_flip_driver)",
        ])

    def test_screen_flip_validation_is_exactly_five_seconds_and_self_restoring(self) -> None:
        self.assertIn("#define SCREEN_FLIP_VALIDATION_SECONDS\t5", KERNEL_SOURCE)
        self.assertIn("static unsigned int screen_flip_validation_seconds;", KERNEL_SOURCE)
        self.assertIn(
            "module_param(screen_flip_validation_seconds, uint, 0400)",
            KERNEL_SOURCE,
        )
        init = function_body("mcc_init")
        self.assertIn("enable_screen_flip_hotkey !=", init)
        self.assertIn("screen_flip_validation_seconds ==", init)
        self.assertIn("SCREEN_FLIP_VALIDATION_SECONDS", init)
        self.assertIn("shared by the OEM performance key", init)
        self.assertIn("production must load with both parameters disabled", init)
        worker = function_body("mcc_screen_flip_validation_work")
        assert_order(self, worker, [
            "screen_flip_ready = false",
            "screen_flip_validation_done = true",
            "mcc_screen_flip_gate_restore",
        ])
        probe = function_body("mcc_screen_flip_probe")
        self.assertIn("mod_delayed_work", probe)
        self.assertIn("screen_flip_validation_seconds * HZ", probe)
        self.assertIn(
            "cancel_delayed_work_sync(&mdev->screen_flip_validation_work)",
            KERNEL_SOURCE,
        )

    def test_screen_flip_validation_exports_read_only_counters(self) -> None:
        for name in (
            "screen_flip_ap_present",
            "screen_flip_event_count",
            "screen_flip_unexpected_count",
            "screen_flip_last_payload",
            "screen_flip_candidate_b0_count",
        ):
            self.assertIn(f"static DEVICE_ATTR_RO({name})", KERNEL_SOURCE)
            self.assertIn(f"&dev_attr_{name}.attr", KERNEL_SOURCE)
        notify = function_body("mcc_screen_flip_notify")
        self.assertIn("screen_flip_event_count++", notify)
        self.assertIn("screen_flip_unexpected_count++", notify)
        self.assertIn("mcc_screen_flip_payload_decode", notify)
        self.assertIn("MCC_MODE_SWITCH_PAYLOAD_CANDIDATE", notify)
        self.assertIn("screen_flip_candidate_b0_count++", notify)

    def test_screen_flip_gate_is_fixed_masked_and_owned(self) -> None:
        enable = function_body("mcc_screen_flip_gate_enable")
        restore = function_body("mcc_screen_flip_gate_restore")
        self.assertIn("EC_PROJECT_ID", enable)
        self.assertIn("MCC_EXPECTED_PROJECT_ID", enable)
        self.assertIn("EC_AP_OEM_BYTE", enable)
        self.assertIn("SCREEN_FLIP_AP_PRESENT_BIT", enable)
        self.assertIn("mcc_ec_update_bits_verified", enable)
        self.assertIn("screen_flip_ap_owned = true", enable)
        self.assertIn("if (!mdev->screen_flip_ap_owned)", restore)
        self.assertIn("mcc_ec_update_bits_verified", restore)
        self.assertIn("SCREEN_FLIP_AP_PRESENT_BIT, 0", restore)

    def test_screen_flip_notify_filters_payload_and_emits_full_key(self) -> None:
        payload = function_body("mcc_screen_flip_payload_decode")
        payload_filter = function_body("mcc_screen_flip_payload_valid")
        notify = function_body("mcc_screen_flip_notify")
        self.assertIn("ACPI_TYPE_INTEGER", payload)
        self.assertIn("ACPI_TYPE_BUFFER", payload)
        self.assertIn("SCREEN_FLIP_PAYLOAD", payload_filter)
        self.assertIn("mcc_screen_flip_payload_valid", notify)
        press = notify.index("KEY_ROTATE_DISPLAY, 1")
        press_sync = notify.index("input_sync", press)
        release = notify.index("KEY_ROTATE_DISPLAY, 0", press_sync)
        release_sync = notify.index("input_sync", release)
        self.assertEqual(
            [press, press_sync, release, release_sync],
            sorted([press, press_sync, release, release_sync]),
        )

    def test_macro_output_keeps_diagnostic_gate_and_default_closed(self) -> None:
        self.assertIn("static bool screen_flip_as_macro;", KERNEL_SOURCE)
        self.assertIn("module_param(screen_flip_as_macro, bool, 0400)", KERNEL_SOURCE)
        notify = function_body("mcc_screen_flip_notify")
        self.assertIn("screen_flip_as_macro ? KEY_MACRO1 : KEY_ROTATE_DISPLAY, 1", notify)
        self.assertIn("screen_flip_as_macro ? KEY_MACRO1 : KEY_ROTATE_DISPLAY, 0", notify)
        self.assertIn("screen_flip_as_macro ? KEY_MACRO1 : KEY_ROTATE_DISPLAY", function_body("mcc_screen_flip_probe"))

    def test_igpu_eco_backend_separates_write_and_read_selectors(self) -> None:
        call = function_body("mcc_igpu_eco_call")
        setter = function_body("mcc_set_igpu_eco")
        body = function_body("mcc_igpu_eco_query")
        self.assertIn("selector != IGPU_ECO_DGPU_STATUS", body)
        self.assertIn("selector != IGPU_ECO_SUPPORT", body)
        self.assertIn('"WMBC"', call)
        self.assertIn("IGPU_ECO_DISABLE_DGPU", setter)
        self.assertIn("IGPU_ECO_ENABLE_DGPU", setter)
        self.assertIn("IGPU_ECO_DGPU_STATUS", body)
        self.assertIn("IGPU_ECO_SUPPORT", body)
        self.assertNotIn("IGPS", body)

    def test_custom_gate_uses_only_named_wmbc_selectors(self) -> None:
        call = function_body("mcc_custom_flag_call")
        setter = function_body("mcc_set_custom_aml")
        restore = function_body("mcc_write_raw_state")
        self.assertIn('"WMBC"', call)
        self.assertIn("CUSTOM_FLAG_QUERY", call)
        self.assertIn("CUSTOM_FLAG_SET", setter)
        self.assertIn("CUSTOM_FLAG_CLEAR", setter)
        self.assertIn("mcc_custom_flag_query", setter)
        self.assertIn("custom_mode_gate", restore)
        self.assertIn("custom_aml", restore)
        self.assertIn("EC_CUSTOM_MODE_GATE", restore)

    def test_custom_activation_uses_oem_status_bit_not_gate_write(self) -> None:
        custom = function_body("mcc_apply_custom_profile")
        assert_order(self, custom, [
            "EC_CUSTOM_STATUS",
            "CUSTOM_STATUS_BIT",
            "EC_FAN_MODE",
            "EC_CUSTOM_COMMAND",
        ])
        self.assertNotIn("mcc_set_custom_aml", custom)
        self.assertNotIn("EC_CUSTOM_MODE_GATE", custom)

    def test_fixed_activation_clears_oem_status_after_mode_command(self) -> None:
        fixed = function_body("mcc_apply_fixed_profile_ec")
        assert_order(self, fixed, [
            "EC_FAN_MODE",
            "EC_CUSTOM_STATUS",
            "CUSTOM_STATUS_BIT",
            "EC_CUSTOM_COMMAND",
        ])

    def test_igpu_eco_write_is_support_and_transaction_gated(self) -> None:
        ioctl = function_body("mcc_ioctl")
        apply = function_body("mcc_start_igpu_eco_test")
        assert_order(self, ioctl, [
            "case MCC_IOC_SET_IGPU_ECO:",
            "igpu_eco_request.target != 1",
            "if (!enable_igpu_eco_test)",
            "mcc_start_igpu_eco_test",
            "if (!allow_unsafe_writes)",
        ])
        assert_order(self, apply, [
            "mcc_ec_read(mdev, EC_PROJECT_ID",
            "if (!state.supported)",
            "if (state.dgpu_power_raw != IGPU_ECO_RESULT_ON)",
            "mcc_set_igpu_eco(mdev, true)",
            "mcc_set_igpu_eco(mdev, false)",
        ])
        assert_order(self, function_body("mcc_restore_session"), [
            "if (session->igpu_restore)",
            "return mcc_set_igpu_eco(mdev, false)",
            "mcc_write_raw_state",
        ])

    def test_persistent_settings_are_snapshot_only(self) -> None:
        body = function_body("mcc_read_snapshot")
        self.assertIn("{ EC_BATTERY_HEALTH, &battery_health }", body)
        self.assertIn("custom_command & AC_RECOVERY_BIT", body)
        self.assertIn("logo_mode & USB_CHARGER_BIT", body)
        self.assertIn("MCC_BATTERY_HEALTH_UNKNOWN", body)

        uapi = (
            Path(__file__).resolve().parents[1]
            / "kernel"
            / "mechrevo_canglong16x_uapi.h"
        ).read_text(encoding="utf-8")
        self.assertNotRegex(uapi, r"SET_(BATTERY|AC_RECOVERY|USB_CHARGER)")

    def test_fixed_profile_matches_recovered_oem_order(self) -> None:
        body = function_body("mcc_apply_fixed_profile_ec")
        assert_order(self, body, [
            "mcc_read_raw_state",
            "mcc_raw_state_fan_command",
            "EC_FAN_MODE",
            "EC_CUSTOM_STATUS",
            "EC_CUSTOM_COMMAND",
            "before.ram_fan_control & ~RAM_FAN_CONTROL_BIT",
            "mcc_write_fan_table",
            "EC_FAN_RESPECTIVE",
            "before.ram_fan_control | RAM_FAN_CONTROL_BIT",
            "EC_CPU_SPL",
            "EC_CPU_SPPT",
            "EC_CPU_FPPT",
            "EC_GPU_CTGP_DELTA",
            "EC_FAN_SWITCH",
        ])
        self.assertNotIn("EC_CPU_TCC", body)
        self.assertNotIn("EC_GPU_DB_TPP", body)
        self.assertNotIn("EC_GPU_DB_MAX", body)

    def test_default_fan_restore_is_mode_selected_and_fan_only(self) -> None:
        body = function_body("mcc_restore_default_fan")
        self.assertIn("mcc_mode_from_raw_state", body)
        self.assertIn("mcc_runtime_fan_profile", body)
        self.assertIn("mode > MCC_MODE_CUSTOM", body)
        assert_order(self, body, [
            "before.ram_fan_control & ~RAM_FAN_CONTROL_BIT",
            "mcc_write_fan_table",
            "before.fan_respective & ~FAN_RESPECTIVE_BIT",
            "before.ram_fan_control | RAM_FAN_CONTROL_BIT",
        ])
        self.assertNotIn("EC_FAN_MODE", body)
        self.assertNotIn("EC_CUSTOM_COMMAND", body)
        self.assertNotIn("EC_CPU_SPL", body)
        self.assertNotIn("EC_GPU_CTGP_DELTA", body)

    def test_fan_boost_derives_and_revalidates_current_mode(self) -> None:
        body = function_body("mcc_apply_fan_boost")
        assert_order(self, body, [
            "mcc_read_raw_state",
            "mcc_mode_from_raw_state",
            "FAN_BOOST_BIT",
            "EC_FAN_MODE",
            "EC_CUSTOM_COMMAND",
            "mcc_transaction_wait_mode",
        ])

    def test_mode_writes_wait_for_authoritative_status(self) -> None:
        wait_bits = function_body("mcc_wait_mode_bits")
        wait_mode = function_body("mcc_wait_mode_state")
        fixed = function_body("mcc_apply_fixed_profile_ec")
        custom = function_body("mcc_apply_custom_profile")
        boost = function_body("mcc_apply_fan_boost")

        self.assertIn("EC_CUSTOM_STATUS", wait_bits)
        self.assertIn("EC_FAN_MODE", wait_bits)
        self.assertIn("CUSTOM_STATUS_BIT", wait_bits)
        self.assertIn("FAN_MODE_STATUS_MASK", wait_bits)
        self.assertIn("FAN_BOOST_BIT", wait_bits)
        self.assertIn("-ETIMEDOUT", wait_bits)
        self.assertIn("msleep(MCC_MODE_POLL_INTERVAL_MS)", wait_bits)
        self.assertIn("FAN_MODE_STATUS_OFFICE", wait_mode)
        self.assertIn("FAN_MODE_STATUS_TURBO", wait_mode)
        self.assertIn("MCC_MODE_CUSTOM", wait_mode)
        self.assertIn("mcc_transaction_wait_mode", fixed)
        self.assertIn("mcc_transaction_wait_mode", custom)
        self.assertIn("mcc_transaction_wait_mode", boost)

    def test_rollback_waits_for_original_mode_state(self) -> None:
        body = function_body("mcc_write_raw_state")
        self.assertIn("mcc_wait_mode_bits", body)
        assert_order(self, body, [
            "MCC_RESTORE(EC_FAN_MODE, fan_mode_command)",
            "MCC_RESTORE_BITS(EC_CUSTOM_COMMAND, CUSTOM_COMMAND_BIT",
            "mcc_wait_mode_bits",
        ])

    def test_rollback_rebuilds_oem_command_without_physical_bit5(self) -> None:
        restore = function_body("mcc_write_raw_state")
        command = function_body("mcc_raw_state_fan_command")
        assert_order(self, restore, [
            "mcc_raw_state_fan_command",
            "state->ram_fan_control & ~RAM_FAN_CONTROL_BIT",
            "MCC_RESTORE(EC_FAN_MODE, fan_mode_command)",
        ])
        self.assertNotIn("MCC_RESTORE(EC_FAN_MODE, state->fan_mode)", restore)
        self.assertIn("state->fan_mode & FAN_MODE_STATUS_MASK", command)
        self.assertIn("state->fan_mode & FAN_BOOST_BIT", command)
        self.assertNotIn("FAN_MODE_PHYSICAL_KEY_AUX_BIT", command)

    def test_mode_decode_matches_oem_get_fan_mode_readback(self) -> None:
        snapshot = function_body("mcc_read_snapshot")
        mode = function_body("mcc_mode_from_raw_state")
        decode = function_body("mcc_decode_mode")
        self.assertIn("{ EC_CUSTOM_STATUS, &custom_status }", snapshot)
        self.assertIn("custom_status & CUSTOM_STATUS_BIT", snapshot)
        self.assertIn("mcc_decode_mode(fan_mode, custom_status)", snapshot)
        self.assertIn(
            "mcc_decode_mode(state->fan_mode, state->custom_status)", mode
        )
        self.assertIn("return -EPROTO", mode)
        self.assertIn("value == FAN_MODE_STATUS_MASK", mode)
        self.assertIn("custom_status & CUSTOM_STATUS_BIT", decode)
        self.assertIn("fan_mode & FAN_MODE_STATUS_MASK", decode)
        self.assertIn("return MCC_MODE_BALANCED", decode)
        self.assertNotIn("FAN_MODE_MASK", KERNEL_SOURCE)

    def test_fan_mode_write_verification_allows_firmware_bit5(self) -> None:
        verified = function_body("mcc_ec_write_verified")
        self.assertIn("offset == EC_FAN_MODE", verified)
        self.assertIn("~FAN_MODE_PHYSICAL_KEY_AUX_BIT", verified)

        fixed = function_body("mcc_fixed_mode_value")
        self.assertIn("*value = FAN_MODE_OFFICE", fixed)
        self.assertIn("*value = FAN_MODE_BALANCED", fixed)
        self.assertIn("*value = FAN_MODE_TURBO", fixed)
        self.assertIn("#define FAN_MODE_PHYSICAL_KEY_AUX_BIT", KERNEL_SOURCE)

    def test_logo_preserves_shared_fan_register(self) -> None:
        body = function_body("mcc_apply_lid_logo")
        assert_order(self, body, [
            "mcc_read_raw_state",
            "mcc_raw_state_fan_command",
            "LOGO_SUPPORT_BIT",
        ])
        self.assertIn("before.fan_respective & ~LOGO_BREATHING_MASK", body)
        self.assertNotIn("FAN_RESPECTIVE_BIT", body)
        assert_order(self, body, [
            "EC_LOGO_MODE",
            "EC_FAN_RESPECTIVE",
            "EC_LOGO_CONTROL",
            "EC_LOGO_APPLY",
        ])

    def test_logo_restore_leaves_oem_apply_trigger_asserted(self) -> None:
        body = function_body("mcc_write_raw_state")
        self.assertIn(
            "MCC_RESTORE(EC_LOGO_APPLY,\n\t\t\t    state->logo_apply | LOGO_APPLY_BIT)",
            body,
        )
        self.assertNotIn(
            "if (!(state->logo_apply & LOGO_APPLY_BIT))",
            body,
        )


if __name__ == "__main__":
    unittest.main()
