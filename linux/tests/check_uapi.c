// SPDX-License-Identifier: GPL-2.0
#include <stddef.h>

#include "../kernel/mechrevo_canglong16x_uapi.h"

_Static_assert(sizeof(struct mcc_charge_diagnostics) == 32, "charge diagnostics ABI");
_Static_assert(_IOC_NR(MCC_IOC_GET_CHARGE_DIAGNOSTICS) == 0x0f, "charge diagnostics ioctl");
_Static_assert(_IOC_DIR(MCC_IOC_GET_CHARGE_DIAGNOSTICS) == _IOC_READ, "charge diagnostics read only");
_Static_assert(sizeof(struct mcc_mux_wake_request) == 8, "MUX wake ABI");
_Static_assert(_IOC_NR(MCC_IOC_MUX_WAKE_DGPU) == 0x10, "MUX wake ioctl");

_Static_assert(offsetof(struct mcc_snapshot, gpu_ctgp_target_w) == 22,
	       "mcc_snapshot gpu target offset");
_Static_assert(offsetof(struct mcc_snapshot, battery_health_raw) == 44,
	       "mcc_snapshot battery health offset");
_Static_assert(offsetof(struct mcc_snapshot, usb_charger_enabled) == 47,
	       "mcc_snapshot USB charger offset");
_Static_assert(offsetof(struct mcc_snapshot, fan_mode_raw) == 48,
	       "mcc_snapshot v3 prefix size");
_Static_assert(offsetof(struct mcc_snapshot, custom_status_raw) == 50,
	       "mcc_snapshot custom status offset");
_Static_assert(offsetof(struct mcc_snapshot, custom_mode_ec_raw) == 52,
	       "mcc_snapshot custom gate offset");
_Static_assert(sizeof(struct mcc_custom_profile) == 116,
	       "mcc_custom_profile ABI size");
_Static_assert(offsetof(struct mcc_custom_profile, cpu_up) == 18,
	       "mcc_custom_profile cpu curve offset");
_Static_assert(offsetof(struct mcc_custom_profile, gpu_duty) == 98,
	       "mcc_custom_profile gpu duty offset");
_Static_assert(sizeof(struct mcc_fixed_profile_request) == 8,
	       "mcc_fixed_profile_request ABI size");
_Static_assert(offsetof(struct mcc_fixed_profile_request, mode) == 4,
	       "mcc_fixed_profile_request mode offset");
_Static_assert(sizeof(struct mcc_fan_boost_request) == 8,
	       "mcc_fan_boost_request ABI size");
_Static_assert(offsetof(struct mcc_fan_boost_request, enabled) == 4,
	       "mcc_fan_boost_request enabled offset");
_Static_assert(sizeof(struct mcc_logo_request) == 12,
	       "mcc_logo_request ABI size");
_Static_assert(offsetof(struct mcc_logo_request, red) == 8,
	       "mcc_logo_request red offset");
_Static_assert(sizeof(struct mcc_igpu_eco_state) == 8,
	       "mcc_igpu_eco_state ABI size");
_Static_assert(offsetof(struct mcc_igpu_eco_state, dgpu_power_raw) == 4,
	       "mcc_igpu_eco_state raw status offset");
_Static_assert(sizeof(struct mcc_igpu_eco_request) == 8,
	       "mcc_igpu_eco_request ABI size");
_Static_assert(offsetof(struct mcc_igpu_eco_request, target) == 4,
	       "mcc_igpu_eco_request target offset");
_Static_assert(sizeof(struct mcc_input_key_request) == 8,
	       "mcc_input_key_request ABI size");
_Static_assert(offsetof(struct mcc_input_key_request, selector) == 4,
	       "mcc_input_key_request selector offset");
_Static_assert(offsetof(struct mcc_input_key_request, value) == 5,
	       "mcc_input_key_request value offset");
_Static_assert(_IOC_NR(MCC_IOC_SET_IGPU_ECO) == 0x09,
	       "iGPU Eco write ioctl number");
_Static_assert(_IOC_NR(MCC_IOC_SET_INPUT_KEY_STATE) == 0x0a,
	       "input key write ioctl number");
_Static_assert(_IOC_NR(MCC_IOC_END_LEASE) == 0x08,
	       "explicit lease-end ioctl number");
_Static_assert(sizeof(struct mcc_snapshot) == 60,
	       "mcc_snapshot v9 ABI size");
_Static_assert(offsetof(struct mcc_snapshot, win_key_locked) == 56,
	       "v9 input-state tail offset");
_Static_assert(offsetof(struct mcc_snapshot, fn_key_enabled) == 57,
	       "v9 Fn state offset");
_Static_assert(offsetof(struct mcc_snapshot, copilot_key_locked) == 58,
	       "v9 Copilot lock-state offset");
_Static_assert(MCC_API_VERSION == 9, "current UAPI version");
_Static_assert(MCC_CUSTOM_CTGP_CONTROL_ENABLED == (1U << 4),
	       "Custom cTGP control flag");
_Static_assert(MCC_SUPPORT_FULL_FAN_TABLE_VERIFY == (1U << 14),
	       "full fan-table verification support bit");
_Static_assert(MCC_SUPPORT_IGPU_ECO_WRITE == (1U << 15),
	       "iGPU Eco write support bit");
_Static_assert(MCC_SUPPORT_CUSTOM_GATE_READ == (1U << 16),
	       "Custom gate read support bit");
_Static_assert(MCC_SUPPORT_INPUT_KEY_STATE == (1U << 17),
	       "input key state support bit");
_Static_assert(MCC_SUPPORT_INPUT_KEY_WRITE == (1U << 18),
	       "input key write support bit");

_Static_assert(sizeof(struct mcc_daily_input_request) == 8, "daily input ABI size");
_Static_assert(sizeof(struct mcc_daily_logo_request) == 20, "daily Logo ABI size");
_Static_assert(_IOC_NR(MCC_IOC_SET_DAILY_INPUT) == 0x0b, "daily input ioctl");
_Static_assert(_IOC_NR(MCC_IOC_SET_DAILY_LOGO) == 0x0c, "daily Logo ioctl");
_Static_assert(MCC_SUPPORT_DAILY_CONTROLS == (1U << 19), "daily controls support bit");
_Static_assert(sizeof(struct mcc_daily_performance_request) == 8, "daily performance ABI size");
_Static_assert(_IOC_NR(MCC_IOC_SET_DAILY_PERFORMANCE) == 0x0d, "daily performance ioctl");
_Static_assert(MCC_SUPPORT_DAILY_PERFORMANCE == (1U << 20), "daily performance support bit");
_Static_assert(sizeof(struct mcc_daily_power_request) == 8, "daily power ABI size");
_Static_assert(_IOC_NR(MCC_IOC_SET_DAILY_POWER) == 0x0e, "daily power ioctl");
_Static_assert(MCC_SUPPORT_DAILY_POWER == (1U << 21), "daily power support bit");

int main(void)
{
	return 0;
}
