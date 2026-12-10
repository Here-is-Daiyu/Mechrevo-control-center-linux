/* SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note */
#ifndef _UAPI_MECHREVO_CANGLONG16X_H
#define _UAPI_MECHREVO_CANGLONG16X_H

#include <linux/ioctl.h>
#include <linux/types.h>

#define MCC_API_VERSION 9
#define MCC_IOC_MAGIC 0xb7
#define MCC_FAN_POINTS 16

#define MCC_CUSTOM_TCC_ENABLED		(1U << 0)
#define MCC_CUSTOM_DYNAMIC_BOOST_ENABLED	(1U << 1)
#define MCC_CUSTOM_FAN_RESPECTIVE	(1U << 2)
#define MCC_CUSTOM_FAN_SWITCH_ENABLED	(1U << 3)
#define MCC_CUSTOM_CTGP_CONTROL_ENABLED	(1U << 4)

#define MCC_SUPPORT_CANDIDATE_SENSORS	(1U << 0)
#define MCC_SUPPORT_MODE_STATE		(1U << 1)
#define MCC_SUPPORT_CUSTOM_CPU		(1U << 2)
#define MCC_SUPPORT_CUSTOM_GPU_EC	(1U << 3)
#define MCC_SUPPORT_FAN_TABLE		(1U << 4)
#define MCC_SUPPORT_FIXED_PROFILE_EC	(1U << 5)
#define MCC_SUPPORT_FAN_BOOST		(1U << 6)
#define MCC_SUPPORT_LID_LOGO		(1U << 7)
#define MCC_SUPPORT_IGPU_ECO_READ	(1U << 8)
#define MCC_SUPPORT_BATTERY_HEALTH_READ	(1U << 9)
#define MCC_SUPPORT_AC_RECOVERY_READ	(1U << 10)
#define MCC_SUPPORT_USB_CHARGER_READ	(1U << 11)
#define MCC_SUPPORT_FAN_DEFAULT_RESTORE	(1U << 12)
#define MCC_SUPPORT_EXPLICIT_LEASE_END	(1U << 13)
#define MCC_SUPPORT_FULL_FAN_TABLE_VERIFY	(1U << 14)
#define MCC_SUPPORT_CUSTOM_GATE_READ	(1U << 16)
#define MCC_SUPPORT_INPUT_KEY_STATE	(1U << 17)
#define MCC_SUPPORT_INPUT_KEY_WRITE	(1U << 18)
#define MCC_SUPPORT_DAILY_CONTROLS	(1U << 19)
#define MCC_SUPPORT_DAILY_PERFORMANCE	(1U << 20)
#define MCC_SUPPORT_DAILY_POWER		(1U << 21)
#define MCC_SUPPORT_CHARGE_DIAGNOSTICS_READ (1U << 22)
#define MCC_SUPPORT_MUX_WAKE_DGPU		(1U << 23)
#define MCC_SUPPORT_IGPU_ECO_WRITE		(1U << 15)
#define MCC_SUPPORT_ADPT_READ (1U << 25)
#define MCC_SUPPORT_DXDB_READ (1U << 26)
#define MCC_SUPPORT_DAILY_FAN_RESTORE (1U << 27)
#define MCC_SUPPORT_WEBCAM (1U << 24)
#define MCC_SUPPORT_UNSAFE_WRITES	(1U << 31)

enum mcc_mode {
	MCC_MODE_OFFICE = 0,
	MCC_MODE_BALANCED = 1,
	MCC_MODE_TURBO = 2,
	MCC_MODE_CUSTOM = 3,
	MCC_MODE_UNKNOWN = 255,
};

enum mcc_logo_effect {
	MCC_LOGO_SINGLE = 0,
	MCC_LOGO_BREATHING = 1,
	MCC_LOGO_MIX = 2,
	MCC_LOGO_UNKNOWN = 255,
};

enum mcc_dgpu_power_state {
	MCC_DGPU_POWER_UNKNOWN = 0,
	MCC_DGPU_POWER_ON = 1,
	MCC_DGPU_POWER_OFF = 2,
};

enum mcc_battery_health_mode {
	MCC_BATTERY_HEALTH_PERFORMANCE = 0,
	MCC_BATTERY_HEALTH_BALANCED = 1,
	MCC_BATTERY_HEALTH_HEALTHY = 2,
	MCC_BATTERY_HEALTH_UNKNOWN = 255,
};

enum mcc_input_key_state {
	MCC_INPUT_WIN_KEY_LOCKED = 0,
	MCC_INPUT_FN_KEY_ENABLED = 1,
	MCC_INPUT_COPILOT_KEY_LOCKED = 2,
};

struct mcc_snapshot {
	__u32 api_version;
	__u32 supported;
	__u8 mode;
	__u8 fan_boost;
	__u8 custom_mode;
	__u8 ram_fan_active;
	__u8 fan_respective;
	__u8 fan_switch_enabled;
	__u16 fan_switch_ms;
	__u8 cpu_spl_w;
	__u8 cpu_sppt_w;
	__u8 cpu_fppt_w;
	__u8 cpu_tcc_enabled;
	__u8 cpu_tcc_c;
	__u8 gpu_ctgp_control_enabled;
	__u16 gpu_ctgp_target_w;
	__u8 gpu_dynamic_boost_control_enabled;
	__u8 gpu_dynamic_boost_enabled;
	__u8 gpu_dynamic_boost_w;
	__u8 candidate_cpu_temp_c;
	__u8 candidate_gpu_temp_c;
	__u16 candidate_fan1_rpm;
	__u16 candidate_fan2_rpm;
	__u8 candidate_fan1_pwm_raw;
	__u8 candidate_fan2_pwm_raw;
	__u8 project_id;
	__u8 logo_effect;
	__u8 logo_brightness;
	__u8 logo_red_raw;
	__u8 logo_green_raw;
	__u8 logo_blue_raw;
	__u8 logo_breathing_color;
	__u8 reserved_v2;
	__u8 battery_health_raw;
	__u8 battery_health_mode;
	__u8 ac_recovery_enabled;
	__u8 usb_charger_enabled;
	/* Named read-only diagnostics; the v3 48-byte prefix stays unchanged. */
	__u8 fan_mode_raw;
	__u8 custom_command_raw;
	__u8 custom_status_raw;
	__u8 reserved_v4;
	/* Named Custom gate diagnostics: EC 0x706 and AML INOU.CSTM. */
	__u8 custom_mode_ec_raw;
	__u8 custom_aml_enabled;
	__u8 adapter_id; /* ADPT, 0x49f[6:3] */
	__u8 dxdb; /* Last AML D-notifier index, 0x72b[7:5] */
	/* Named firmware-bound input states; no raw EC values are exposed. */
	__u8 win_key_locked;
	__u8 fn_key_enabled;
	__u8 copilot_key_locked;
	__u8 reserved_v7;
};

struct mcc_custom_profile {
	__u32 api_version;
	__u32 flags;
	__u16 fan_switch_ms;
	__u8 cpu_spl_w;
	__u8 cpu_sppt_w;
	__u8 cpu_fppt_w;
	__u8 cpu_tcc_c;
	__u8 gpu_ctgp_target_w;
	__u8 gpu_dynamic_boost_w;
	__u8 reserved[2];
	__u8 cpu_up[MCC_FAN_POINTS];
	__u8 cpu_down[MCC_FAN_POINTS];
	__u8 cpu_duty[MCC_FAN_POINTS];
	__u8 gpu_up[MCC_FAN_POINTS];
	__u8 gpu_down[MCC_FAN_POINTS];
	__u8 gpu_duty[MCC_FAN_POINTS];
};

struct mcc_fixed_profile_request {
	__u32 api_version;
	__u8 mode;
	__u8 reserved[3];
};

struct mcc_fan_boost_request {
	__u32 api_version;
	__u8 enabled;
	__u8 reserved[3];
};

struct mcc_logo_request {
	__u32 api_version;
	__u8 enabled;
	__u8 effect;
	__u8 brightness;
	__u8 breathing_color;
	__u8 red;
	__u8 green;
	__u8 blue;
	__u8 reserved;
};

struct mcc_igpu_eco_state {
	__u32 api_version;
	__u8 dgpu_power_raw;
	__u8 support_raw;
	__u8 dgpu_power_state;
	__u8 supported;
};

/* On-demand research snapshot. These bytes do not prove charge limiting works.
 * Fixed addresses only; no caller-selected EC or mailbox access. v9 unchanged.
 */
struct mcc_charge_diagnostics {
	__u32 api_version;
	__u8 activation_raw;
	__u8 health_support_raw;
	__u8 health_raw;
	__u8 upper_raw;
	__u8 lower_raw;
	__u8 platform_raw;
	__u8 rom_id[14];
	__u8 project_id;
	__u8 reserved[7];
};

/* target=0 keeps the dGPU powered; target=1 requests iGPU Eco (dGPU off). */
struct mcc_igpu_eco_request {
	__u32 api_version;
	__u8 target;
	__u8 reserved[3];
};

/* MUX preparation: fixed selector OFF, always keeping the dGPU powered.
 * No arbitrary command, dGPU-off action, or lease rollback is accepted.
 */
struct mcc_mux_wake_request {
	__u32 api_version;
	__u8 expected_power_raw; /* 0x55 or 0xaa, checked under the device lock. */
	__u8 reserved[3];
};

/* value follows the named selector: locked for Win/Copilot, enabled for Fn. */
struct mcc_input_key_request {
	__u32 api_version;
	__u8 selector;
	__u8 value;
	__u8 reserved[2];
};

/* Additive v9 extension. These operations commit without opening a lease.
 * The expected named state is checked under the device lock before any write.
 * EAGAIN means no write; EUCLEAN means recovery is unknown and further writes
 * are blocked until an administrator reconciles the device and reloads it.
 */
struct mcc_daily_input_request {
	__u32 api_version;
	__u8 selector; /* Win or Fn only; Copilot is deliberately excluded. */
	__u8 expected;
	__u8 value;
	__u8 reserved;
};

struct mcc_daily_logo_request {
	struct mcc_logo_request target;
	__u8 expected_effect;
	__u8 expected_brightness;
	__u8 expected_red_raw;
	__u8 expected_green_raw;
	__u8 expected_blue_raw;
	__u8 expected_breathing_color;
	__u8 reserved[2];
};

/* selector=0: fixed mode (0..2), selector=1: Fan Boost (0/1).
 * A fixed-mode selection cancels Fan Boost. No arbitrary profile is accepted.
 */
struct mcc_daily_performance_request {
	__u32 api_version;
	__u8 selector;
	__u8 value;
	__u8 expected_mode;
	__u8 expected_fan_boost;
};

#define MCC_DAILY_POWER_USB_CHARGER 0
#define MCC_DAILY_POWER_AC_RECOVERY 1

/* Only the accepted EC fallback, never the unsupported BIOS/UEFI branch. */
struct mcc_daily_power_request {
	__u32 api_version;
	__u8 selector;
	__u8 expected;
	__u8 value;
	__u8 reserved;
};

#define MCC_IOC_GET_SNAPSHOT \
	_IOR(MCC_IOC_MAGIC, 0x00, struct mcc_snapshot)
#define MCC_IOC_SET_CUSTOM_PROFILE \
	_IOW(MCC_IOC_MAGIC, 0x01, struct mcc_custom_profile)
#define MCC_IOC_HEARTBEAT _IO(MCC_IOC_MAGIC, 0x02)
#define MCC_IOC_SET_FIXED_PROFILE_EC \
	_IOW(MCC_IOC_MAGIC, 0x03, struct mcc_fixed_profile_request)
#define MCC_IOC_SET_FAN_BOOST \
	_IOW(MCC_IOC_MAGIC, 0x04, struct mcc_fan_boost_request)
#define MCC_IOC_SET_LID_LOGO \
	_IOW(MCC_IOC_MAGIC, 0x05, struct mcc_logo_request)
#define MCC_IOC_GET_IGPU_ECO_STATE \
	_IOR(MCC_IOC_MAGIC, 0x06, struct mcc_igpu_eco_state)
#define MCC_IOC_RESTORE_DEFAULT_FAN _IO(MCC_IOC_MAGIC, 0x07)
#define MCC_IOC_END_LEASE _IO(MCC_IOC_MAGIC, 0x08)
#define MCC_IOC_SET_IGPU_ECO \
	_IOW(MCC_IOC_MAGIC, 0x09, struct mcc_igpu_eco_request)
#define MCC_IOC_SET_INPUT_KEY_STATE \
	_IOW(MCC_IOC_MAGIC, 0x0a, struct mcc_input_key_request)
#define MCC_IOC_SET_DAILY_INPUT \
	_IOW(MCC_IOC_MAGIC, 0x0b, struct mcc_daily_input_request)
#define MCC_IOC_SET_DAILY_LOGO \
	_IOW(MCC_IOC_MAGIC, 0x0c, struct mcc_daily_logo_request)
#define MCC_IOC_SET_DAILY_PERFORMANCE \
	_IOW(MCC_IOC_MAGIC, 0x0d, struct mcc_daily_performance_request)
#define MCC_IOC_SET_DAILY_POWER \
	_IOW(MCC_IOC_MAGIC, 0x0e, struct mcc_daily_power_request)
#define MCC_IOC_GET_CHARGE_DIAGNOSTICS \
	_IOR(MCC_IOC_MAGIC, 0x0f, struct mcc_charge_diagnostics)
#define MCC_IOC_MUX_WAKE_DGPU \
	_IOW(MCC_IOC_MAGIC, 0x10, struct mcc_mux_wake_request)

#define MCC_IOC_SET_WEBCAM _IOW(MCC_IOC_MAGIC, 0x11, struct mcc_daily_input_request)

#define MCC_IOC_BATTERY_ECO_OFF _IO(MCC_IOC_MAGIC, 0x14)
#define MCC_IOC_RELEASE_BATTERY_ECO _IO(MCC_IOC_MAGIC, 0x15)
#define MCC_IOC_RESTORE_DAILY_FAN _IO(MCC_IOC_MAGIC, 0x13)
#define MCC_IOC_TRIAL_CHARGE_TARGET _IOW(MCC_IOC_MAGIC, 0x12, __u32)

#endif
