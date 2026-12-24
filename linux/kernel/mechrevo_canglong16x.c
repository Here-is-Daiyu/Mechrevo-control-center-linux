// SPDX-License-Identifier: GPL-2.0
/*
 * Narrow ACPI backend for one verified Mechrevo Canglong 16X Pro firmware.
 * It deliberately exposes named operations only; there is no raw EC API.
 */

#include <linux/acpi.h>
#include <acpi/battery.h>
#include <acpi/video.h>
#include <linux/bitops.h>
#include <linux/capability.h>
#include <linux/dmi.h>
#include <linux/fs.h>
#include <linux/input.h>
#include <linux/jiffies.h>
#include <linux/kref.h>
#include <linux/leds.h>
#include <linux/poll.h>
#include <linux/timekeeping.h>
#include <linux/miscdevice.h>
#include <linux/delay.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/power_supply.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/wmi.h>
#include <linux/workqueue.h>

#include "mechrevo_canglong16x_uapi.h"
#include "mechrevo_hotkey_dispatch.h"

#define MCC_DRIVER_NAME "mechrevo-canglong16x"
#define MCC_SCREEN_FLIP_DRIVER_NAME "mechrevo-canglong16x-screen-flip"
#define MCC_SCREEN_FLIP_GUID "ABBC0F72-8EA1-11D1-00A0-C90629100000"
#define MCC_MODE_SWITCH_PAYLOAD_CANDIDATE 0xb0

#define EC_PROJECT_ID		0x740
#define EC_AP_OEM_BYTE		0x741
#define EC_CUSTOM_MODE_GATE	0x706
#define EC_CUSTOM_COMMAND	0x726
#define EC_CUSTOM_STATUS	0x727
#define EC_COPILOT_KEY_CONTROL	0x728
#define EC_LOGO_MODE		0x767
#define EC_WIN_KEY_STATUS	0x768
#define EC_BATTERY_HEALTH	0x7a6
#define EC_CHARGE_ACTIVATION	0x742
#define EC_HEALTH_SUPPORT	0x78e
#define EC_CHARGE_UPPER		0x7b9
#define EC_DBD1		0x7d0
#define EC_PLATFORM_CODE		0x7c3
#define EC_ROM_ID_BASE		0x770
#define EC_LOGO_RED		0x769
#define EC_LOGO_GREEN		0x76a
#define EC_LOGO_BLUE		0x76b
#define EC_LOGO_APPLY		0x78c
#define EC_LOGO_CONTROL		0x7ab
#define EC_GPU_CONTROL		0x743
#define EC_GPU_CTGP_DELTA	0x744
#define EC_GPU_DB_TPP		0x745
#define EC_GPU_DB_MAX		0x746
#define EC_FAN_MODE		0x751
#define EC_FN_KEY_CONTROL	0x74e
#define EC_PRE_FN_KEY		0x98f
#define EC_FAN1_PWM		0x75b
#define EC_FAN2_PWM		0x75c
#define EC_CPU_SPL		0x783
#define EC_CPU_SPPT		0x784
#define EC_CPU_FPPT		0x785
#define EC_ADAPTER_ID		0x49f
#define EC_DXDB			0x72b
#define EC_CPU_TCC		0x786
#define EC_FAN_SWITCH		0x787
#define EC_FAN_RESPECTIVE	0x7c5
#define EC_RAM_FAN_CONTROL	0x7c6
#define EC_CPU_TEMP		0x43e
#define EC_GPU_TEMP		0x44f
#define EC_FAN1_RPM_HI		0x464
#define EC_FAN1_RPM_LO		0x465
#define EC_FAN2_RPM_HI		0x46c
#define EC_FAN2_RPM_LO		0x46d

#define EC_CPU_UP_BASE		0xf00
#define EC_CPU_DOWN_BASE	0xf11
#define EC_CPU_DUTY_BASE	0xf20
#define EC_GPU_UP_BASE		0xf30
#define EC_GPU_DOWN_BASE	0xf41
#define EC_GPU_DUTY_BASE	0xf50

#define GPU_DEFAULT_TGP_W	65
#define GPU_MAX_CTGP_W		115

#define FAN_MODE_OFFICE		0xa0
#define FAN_MODE_BALANCED	0x00
#define FAN_MODE_TURBO		0x10
#define FAN_MODE_STATUS_MASK	(BIT(7) | BIT(4))
#define FAN_MODE_STATUS_OFFICE	BIT(7)
#define FAN_MODE_STATUS_TURBO	BIT(4)
#define FAN_MODE_PHYSICAL_KEY_AUX_BIT	BIT(5)
#define FAN_BOOST_BIT		BIT(6)
#define CUSTOM_COMMAND_BIT	BIT(7)
#define CUSTOM_STATUS_BIT	BIT(6)
#define CUSTOM_MODE_GATE_ON	0x41
#define CUSTOM_MODE_GATE_OFF	0x40
#define GPU_CTGP_CONTROL_BIT	BIT(2)
#define GPU_DB_CONTROL_BIT	BIT(0)
#define GPU_DB_ENABLE_BIT	BIT(1)
#define FAN_RESPECTIVE_BIT	BIT(7)
#define RAM_FAN_CONTROL_BIT	BIT(2)
#define LOGO_MIX_BIT		BIT(7)
#define LOGO_APPLY_BIT		BIT(4)
#define LOGO_SUPPORT_BIT	BIT(0)
#define LOGO_BRIGHTNESS_MASK	GENMASK(7, 5)
#define LOGO_BREATHING_MASK	GENMASK(2, 0)
#define BATTERY_HEALTH_MASK	GENMASK(5, 4)
#define AC_RECOVERY_BIT		BIT(3)
#define USB_CHARGER_BIT		BIT(4)
#define MCC_LEASE_TIMEOUT	(5 * HZ)
#define MCC_LEASE_INTERVAL	HZ
#define MCC_IGPU_ECO_TEST_LIMIT	(12 * HZ)
#define MCC_MODE_POLL_INTERVAL_MS	20
#define MCC_MODE_POLL_TIMEOUT_MS	1000
#define MCC_INPUT_POLL_INTERVAL_MS	20
#define MCC_INPUT_POLL_TIMEOUT_MS	1000
#define IGPU_ECO_WMI_GROUP	0x0300
#define IGPU_ECO_ENABLE_DGPU	0x00
#define IGPU_ECO_DISABLE_DGPU	0x01
#define IGPU_ECO_DGPU_STATUS	0x02
#define IGPU_ECO_SUPPORT		0x03
#define IGPU_ECO_RESULT_OFF	0x55
#define IGPU_ECO_RESULT_ON	0xaa
#define CUSTOM_FLAG_WMBC	0x0500
#define CUSTOM_FLAG_CLEAR	1
#define CUSTOM_FLAG_SET	2
#define CUSTOM_FLAG_SUPPORT	3
#define CUSTOM_FLAG_QUERY	4
#define CUSTOM_FLAG_RESULT_CLEAR	0xaa
#define CUSTOM_FLAG_RESULT_SET	0xbb
#define MCC_EXPECTED_PROJECT_ID	0x1a
#define SCREEN_FLIP_AP_PRESENT_BIT	BIT(0)
#define SCREEN_FLIP_PAYLOAD	0xd0
#define SCREEN_FLIP_VALIDATION_SECONDS	5
#define WIN_KEY_TRIGGER_BIT	BIT(0)
#define WIN_KEY_LOCKED_BIT	BIT(0)
#define FN_KEY_ENABLED_BIT	BIT(4)
#define COPILOT_KEY_LOCKED_BIT	BIT(2)

/*
 * Same-machine Windows runtime evidence rewrote M1T1/M2T1/M3T1/M4T1 and
 * DefaultFanTable_Office/Gaming/Turbo to identical values (Name differs).
 * Keep one verified copy in-kernel so neither ioctl can submit raw data.
 * Installer-extracted generic templates are intentionally not used here.
 */
static const struct mcc_custom_profile mcc_runtime_fan_profile = {
	.cpu_up = {
		0, 48, 52, 56, 60, 64, 68, 72,
		76, 80, 85, 255, 255, 255, 255, 255,
	},
	.cpu_down = {
		46, 50, 54, 58, 62, 66, 70, 74,
		78, 82, 255, 255, 255, 255, 255, 255,
	},
	.cpu_duty = {
		0, 30, 35, 40, 50, 55, 60, 70,
		80, 90, 100, 100, 100, 100, 100, 100,
	},
	.gpu_up = {
		0, 46, 50, 54, 58, 62, 66, 70,
		74, 78, 81, 255, 255, 255, 255, 255,
	},
	.gpu_down = {
		44, 48, 52, 56, 60, 64, 68, 72,
		76, 80, 255, 255, 255, 255, 255, 255,
	},
	.gpu_duty = {
		0, 30, 35, 40, 50, 55, 60, 70,
		80, 90, 100, 100, 100, 100, 100, 100,
	},
};

#define MCC_CURRENT_BIOS "N.1.40MRO57"

static unsigned int boot_charge_end_threshold;
module_param(boot_charge_end_threshold, uint, 0400);
MODULE_PARM_DESC(boot_charge_end_threshold,
		 "Optional BAT0 end threshold on battery registration (0=leave unchanged)");

static bool enable_daily_controls;
module_param(enable_daily_controls, bool, 0400);
MODULE_PARM_DESC(enable_daily_controls,
		 "Enable named committed daily controls (default false)");

static bool allow_unsafe_writes;
module_param(allow_unsafe_writes, bool, 0400);
MODULE_PARM_DESC(allow_unsafe_writes,
		 "Enable experimental hardware writes (default false)");

static bool enable_igpu_eco_test;
module_param(enable_igpu_eco_test, bool, 0400);
MODULE_PARM_DESC(enable_igpu_eco_test,
		 "Enable only the short iGPU Eco off/restore test (default false)");

static int expected_project_id = -1;
module_param(expected_project_id, int, 0400);
MODULE_PARM_DESC(expected_project_id,
		 "Required 0x740 project ID for writes; -1 always rejects writes");

static bool enable_screen_flip_hotkey;
static bool screen_flip_as_macro;
module_param(screen_flip_as_macro, bool, 0400);
MODULE_PARM_DESC(screen_flip_as_macro,
		 "Emit F13 instead of display rotation in the five-second diagnostic window");
module_param(enable_screen_flip_hotkey, bool, 0400);
MODULE_PARM_DESC(enable_screen_flip_hotkey,
		 "Enable only the exact five-second screen-flip validation handler");

static unsigned int screen_flip_validation_seconds;
module_param(screen_flip_validation_seconds, uint, 0400);
MODULE_PARM_DESC(screen_flip_validation_seconds,
		 "One-shot screen-flip validation window: exactly 5 seconds when enabled");

static bool daily_f19;

static unsigned int mcc_screen_flip_key(void)
{
	if (daily_f19)
		return KEY_F19;
	return screen_flip_as_macro ? KEY_F13 : KEY_ROTATE_DISPLAY;
}

static bool daily_ec_dispatch = true;
module_param(daily_ec_dispatch, bool, 0400);
MODULE_PARM_DESC(daily_ec_dispatch, "Own the MRO57 shared OEM hotkey event channel in daily mode");
static bool enable_shared_hotkey_dispatch;
module_param(enable_shared_hotkey_dispatch, bool, 0400);
MODULE_PARM_DESC(enable_shared_hotkey_dispatch,
		 "Opt-in shared F13/B0 diagnostic: five-second event admission, named committed mode writes, default false");

struct mcc_raw_state {
	u8 gpu_control;
	u8 gpu_ctgp_delta;
	u8 gpu_db_tpp;
	u8 gpu_db_max;
	u8 fan_mode;
	u8 custom_command;
	u8 custom_status;
	u8 custom_mode_gate;
	u8 custom_aml;
	u8 cpu_spl;
	u8 cpu_sppt;
	u8 cpu_fppt;
	u8 cpu_tcc;
	u8 fan_switch;
	u8 fan_respective;
	u8 ram_fan_control;
	u8 logo_mode;
	u8 logo_red;
	u8 logo_green;
	u8 logo_blue;
	u8 logo_apply;
	u8 logo_control;
	u8 cpu_up[MCC_FAN_POINTS];
	u8 cpu_down[15];
	u8 cpu_duty[MCC_FAN_POINTS];
	u8 gpu_up[MCC_FAN_POINTS];
	u8 gpu_down[15];
	u8 gpu_duty[MCC_FAN_POINTS];
	bool custom_aml_valid;
};

struct mcc_device;

struct mcc_session {
	struct mcc_device *mdev;
	struct mcc_raw_state restore;
	u8 input_restore_selector;
	bool input_restore_value;
	bool input_restore;
	bool charge_restore;
	u8 original_charge_target;
	bool igpu_restore;
	bool restore_valid;
	bool restore_forced;
	bool detached;
	unsigned long last_heartbeat;
	unsigned long igpu_deadline;
};

struct mcc_kbd {
	struct led_classdev led;
	struct miscdevice misc;
	wait_queue_head_t wait;
	spinlock_t lock; /* LED callbacks can run in atomic context. */
	u32 sequence, delivered, requested, confirmed;
	bool queued, ready, dead;
	bool registered, opened;
};

struct mcc_device {
	struct mcc_kbd kbd;
	struct acpi_battery_hook battery_hook;
	struct power_supply *charge_battery;
	struct acpi_device *adev;
	acpi_handle amw0_handle;
	struct miscdevice miscdev;
	struct mutex lock; /* Serializes transport, ownership and lifecycle. */
	struct kref refcount;
	struct delayed_work lease_work;
	struct delayed_work screen_flip_validation_work;
	struct mcc_session *owner;
	struct wmi_device *screen_flip_wdev;
	struct input_dev *screen_flip_input;
	struct notifier_block panel_notifier;
	ktime_t webcam_next_trigger;
	bool daily_blocked;
	bool battery_eco_owned;
	bool recovery_pin_held;
	bool screen_flip_ap_owned;
	bool screen_flip_ready;
	bool screen_flip_validation_done;
	u64 screen_flip_event_count;
	u64 screen_flip_unexpected_count;
	u64 screen_flip_last_payload;
	u64 screen_flip_candidate_b0_count;
	bool screen_flip_last_payload_valid;
	struct mcc_hotkey_trace hotkey_trace;
	struct mcc_hotkey_dispatch_state hotkey_dispatch;
	bool suspended;
	bool removed;
};

static void mcc_hotkey_performance(struct mcc_device *mdev,
				   struct mcc_hotkey_record *record,
				   bool permitted, bool busy);

struct mcc_read_target {
	u16 offset;
	u8 *value;
};

static DEFINE_MUTEX(mcc_registry_lock);
static struct mcc_device *mcc_primary_device;

static void mcc_device_release(struct kref *refcount)
{
	struct mcc_device *mdev = container_of(refcount, struct mcc_device,
					       refcount);

	acpi_dev_put(mdev->adev);
	kfree(mdev);
}

static void mcc_session_release(struct mcc_session *session)
{
	struct mcc_device *mdev = session->mdev;

	kfree(session);
	kref_put(&mdev->refcount, mcc_device_release);
}

static bool mcc_dmi_matches(void)
{
	const char *vendor = dmi_get_system_info(DMI_SYS_VENDOR);
	const char *product = dmi_get_system_info(DMI_PRODUCT_NAME);
	const char *board = dmi_get_system_info(DMI_BOARD_NAME);
	const char *bios = dmi_get_system_info(DMI_BIOS_VERSION);

	return vendor && !strcmp(vendor, "MECHREVO") &&
		product && !strcmp(product, "CANGLONG Series") &&
		board && !strcmp(board, "CANGLONG Series-X6xR55xY") &&
		bios && !strcmp(bios, MCC_CURRENT_BIOS);
}

static int mcc_ec_read(struct mcc_device *mdev, u16 offset, u8 *value)
{
	union acpi_object arg = {
		.integer = {
			.type = ACPI_TYPE_INTEGER,
			.value = offset,
		},
	};
	struct acpi_object_list input = {
		.count = 1,
		.pointer = &arg,
	};
	unsigned long long result;
	acpi_status status;

	status = acpi_evaluate_integer(mdev->adev->handle, "ECRR", &input,
				       &result);
	if (ACPI_FAILURE(status))
		return -EIO;
	if (result > U8_MAX)
		return -ERANGE;

	*value = result;
	return 0;
}

static int mcc_ec_write(struct mcc_device *mdev, u16 offset, u8 value)
{
	union acpi_object args[2] = {
		{
			.integer = {
				.type = ACPI_TYPE_INTEGER,
				.value = offset,
			},
		},
		{
			.integer = {
				.type = ACPI_TYPE_INTEGER,
				.value = value,
			},
		},
	};
	struct acpi_object_list input = {
		.count = ARRAY_SIZE(args),
		.pointer = args,
	};
	acpi_status status;

	status = acpi_evaluate_object(mdev->adev->handle, "ECRW", &input, NULL);
	return ACPI_FAILURE(status) ? -EIO : 0;
}

static int mcc_ec_write_verified(struct mcc_device *mdev, u16 offset, u8 value)
{
	u8 actual;
	int ret;

	ret = mcc_ec_write(mdev, offset, value);
	if (ret)
		return ret;
	ret = mcc_ec_read(mdev, offset, &actual);
	if (ret)
		return ret;

	/*
	 * A physical-key observation on this exact machine produced 0xa0,
	 * 0x30 and 0x20 for Office, Turbo and Balanced.  The original EXE,
	 * however, writes 0xa0, 0x10 and 0x00.  Firmware may therefore assert
	 * bit 5 independently while accepting EC_FAN_MODE commands.  Verify
	 * only the EXE-controlled mode and Fan Boost bits at this offset; the
	 * authoritative mode transaction below also waits on GetFanMode's
	 * 0x727 bit 6 plus 0x751 bits 7/4.
	 */
	if (offset == EC_FAN_MODE)
		return ((actual ^ value) &
			(u8)~FAN_MODE_PHYSICAL_KEY_AUX_BIT) ? -EIO : 0;

	/* MRO57 clears the request before consuming it. The other bits
	 * include keyboard state and must still match the masked write.
	 */
	if (offset == EC_LOGO_APPLY && (value & LOGO_APPLY_BIT))
		actual |= LOGO_APPLY_BIT;

	return actual == value ? 0 : -EIO;
}

static int mcc_ec_update_bits_verified(struct mcc_device *mdev, u16 offset,
				       u8 mask, u8 value)
{
	u8 current_value;
	int ret;

	ret = mcc_ec_read(mdev, offset, &current_value);
	if (ret)
		return ret;
	if (offset == EC_LOGO_MODE && (current_value & WIN_KEY_TRIGGER_BIT))
		return -EBUSY;
	value = (current_value & ~mask) | (value & mask);
	return mcc_ec_write_verified(mdev, offset, value);
}

static int mcc_read_input_key_state(struct mcc_device *mdev, u8 selector,
				    bool *value)
{
	u16 offset;
	u8 mask;
	u8 raw;
	int ret;

	switch (selector) {
	case MCC_INPUT_WIN_KEY_LOCKED:
		offset = EC_WIN_KEY_STATUS;
		mask = WIN_KEY_LOCKED_BIT;
		break;
	case MCC_INPUT_FN_KEY_ENABLED:
		offset = EC_FN_KEY_CONTROL;
		mask = FN_KEY_ENABLED_BIT;
		break;
	case MCC_INPUT_COPILOT_KEY_LOCKED:
		offset = EC_COPILOT_KEY_CONTROL;
		mask = COPILOT_KEY_LOCKED_BIT;
		break;
	default:
		return -EINVAL;
	}

	ret = mcc_ec_read(mdev, offset, &raw);
	if (!ret)
		*value = !!(raw & mask);
	return ret;
}

static int mcc_wait_input_key_state(struct mcc_device *mdev, u8 selector,
				    bool expected)
{
	unsigned int elapsed;
	bool actual;
	int ret;

	for (elapsed = 0; elapsed <= MCC_INPUT_POLL_TIMEOUT_MS;
	     elapsed += MCC_INPUT_POLL_INTERVAL_MS) {
		ret = mcc_read_input_key_state(mdev, selector, &actual);
		if (ret)
			return ret;
		if (actual == expected)
			return 0;
		if (elapsed < MCC_INPUT_POLL_TIMEOUT_MS)
			msleep(MCC_INPUT_POLL_INTERVAL_MS);
	}
	return -ETIMEDOUT;
}

static int mcc_set_input_key_state(struct mcc_device *mdev, u8 selector,
				   bool target)
{
	bool current_value;
	u8 trigger;
	int ret;

	ret = mcc_read_input_key_state(mdev, selector, &current_value);
	if (ret || current_value == target)
		return ret;

	switch (selector) {
	case MCC_INPUT_WIN_KEY_LOCKED:
		/* OEM JIT writes a one-shot trigger and trusts 0x768 as state. */
		ret = mcc_ec_read(mdev, EC_LOGO_MODE, &trigger);
		if (ret)
			return ret;
		ret = mcc_ec_write(mdev, EC_LOGO_MODE,
				   (trigger & ~WIN_KEY_TRIGGER_BIT) |
				   WIN_KEY_TRIGGER_BIT);
		break;
	case MCC_INPUT_FN_KEY_ENABLED:
		ret = mcc_ec_update_bits_verified(mdev, EC_FN_KEY_CONTROL,
						 FN_KEY_ENABLED_BIT,
						 target ? FN_KEY_ENABLED_BIT : 0);
		break;
	case MCC_INPUT_COPILOT_KEY_LOCKED:
		ret = mcc_ec_update_bits_verified(mdev, EC_COPILOT_KEY_CONTROL,
						 COPILOT_KEY_LOCKED_BIT,
						 target ? COPILOT_KEY_LOCKED_BIT : 0);
		break;
	default:
		return -EINVAL;
	}
	if (ret)
		return ret;
	return mcc_wait_input_key_state(mdev, selector, target);
}

static int mcc_screen_flip_gate_restore(struct mcc_device *mdev);

static int mcc_screen_flip_gate_enable(struct mcc_device *mdev)
{
	u8 project_id;
	u8 ap_value;
	int ret;

	if (enable_shared_hotkey_dispatch && power_supply_is_system_supplied() <= 0)
		return -ENOLINK;
	ret = mcc_ec_read(mdev, EC_PROJECT_ID, &project_id);
	if (ret)
		return ret;
	if (project_id != MCC_EXPECTED_PROJECT_ID)
		return -ENODEV;

	ret = mcc_ec_read(mdev, EC_AP_OEM_BYTE, &ap_value);
	if (ret)
		return ret;
	if (ap_value & SCREEN_FLIP_AP_PRESENT_BIT) {
		mdev->screen_flip_ap_owned = false;
		return (daily_f19 || enable_shared_hotkey_dispatch) ? -EBUSY : 0;
	}

	/* A transport error may follow a successful hardware write. Retain
	 * ownership before attempting it so cleanup still restores our bit.
	 */
	mdev->screen_flip_ap_owned = true;
	ret = mcc_ec_update_bits_verified(mdev, EC_AP_OEM_BYTE,
					 SCREEN_FLIP_AP_PRESENT_BIT,
					 SCREEN_FLIP_AP_PRESENT_BIT);
	if (ret && mcc_screen_flip_gate_restore(mdev))
		return -EUCLEAN;
	return ret;
}

static int mcc_screen_flip_gate_restore(struct mcc_device *mdev)
{
	u8 ap_value;
	int ret;

	if (!mdev->screen_flip_ap_owned)
		return 0;

	ret = mcc_ec_read(mdev, EC_AP_OEM_BYTE, &ap_value);
	if (ret)
		return ret;
	if (!(ap_value & SCREEN_FLIP_AP_PRESENT_BIT)) {
		mdev->screen_flip_ap_owned = false;
		return 0;
	}

	ret = mcc_ec_update_bits_verified(mdev, EC_AP_OEM_BYTE,
					 SCREEN_FLIP_AP_PRESENT_BIT, 0);
	if (!ret)
		mdev->screen_flip_ap_owned = false;
	return ret;
}

static bool mcc_screen_flip_payload_decode(const union acpi_object *data,
					   u64 *payload)
{
	u32 index;

	if (!data || !payload)
		return false;
	if (data->type == ACPI_TYPE_INTEGER) {
		*payload = data->integer.value;
		return true;
	}
	if (data->type != ACPI_TYPE_BUFFER || !data->buffer.pointer ||
	    !data->buffer.length || data->buffer.length > sizeof(u64))
		return false;

	*payload = 0;
	for (index = 0; index < data->buffer.length; index++)
		*payload |= (u64)data->buffer.pointer[index] << (index * 8);
	return true;
}

static bool mcc_screen_flip_payload_valid(const union acpi_object *data)
{
	u64 payload;

	return mcc_screen_flip_payload_decode(data, &payload) &&
		payload == SCREEN_FLIP_PAYLOAD;
}

static void mcc_screen_flip_validation_work(struct work_struct *work)
{
	struct mcc_device *mdev = container_of(to_delayed_work(work),
						       struct mcc_device,
						       screen_flip_validation_work);
	int ret = 0;

	mutex_lock(&mdev->lock);
	if (screen_flip_validation_seconds ==
	    SCREEN_FLIP_VALIDATION_SECONDS) {
		mdev->screen_flip_ready = false;
		mdev->screen_flip_validation_done = true;
		if (!mdev->removed && !mdev->suspended)
			ret = mcc_screen_flip_gate_restore(mdev);
		mdev->hotkey_dispatch.gate_restore_error = ret;
	}
	mutex_unlock(&mdev->lock);

	if (ret)
		dev_crit(&mdev->adev->dev,
			 "screen-flip validation failed to restore AP-present bit: %d\n",
			 ret);
}

/* X[098f] is a last-key latch, not an event stream. Only use it to
 * corroborate a specific notification. Never export the raw key value.
 */
static bool mcc_light_hint(struct mcc_device *mdev, u8 expected, u8 scan)
{
	u8 key;

	if (mcc_ec_read(mdev, EC_PRE_FN_KEY, &key) || key != expected)
		return false;
	input_event(mdev->screen_flip_input, EV_MSC, MSC_SCAN, scan);
	input_sync(mdev->screen_flip_input);
	return true;
}

/* _Q14/_Q15 target the internal panel selected by the MUX. The ACPI
 * video driver still owns brightness. Do not claim or repeat its key.
 */
static int mcc_panel_notify(struct notifier_block *nb, unsigned long action, void *data)
{
	struct mcc_device *mdev = container_of(nb, struct mcc_device, panel_notifier);
	const struct acpi_bus_event *event = data;

	if (action || !event || strcmp(event->device_class, ACPI_VIDEO_CLASS) ||
	    (strcmp(event->bus_id, "LCD") && strcmp(event->bus_id, "LCD_") &&
	     strcmp(event->bus_id, "EDP1")) ||
	    (event->type != ACPI_VIDEO_NOTIFY_DEC_BRIGHTNESS &&
	     event->type != ACPI_VIDEO_NOTIFY_INC_BRIGHTNESS))
		return NOTIFY_DONE;

	if (!mutex_trylock(&mdev->lock))
		return NOTIFY_DONE;
	if (mdev->screen_flip_ready && mdev->screen_flip_input &&
	    !mdev->removed && !mdev->suspended)
		mcc_light_hint(mdev, event->type == ACPI_VIDEO_NOTIFY_DEC_BRIGHTNESS ?
			       0xb7 : 0xb8, event->type);
	mutex_unlock(&mdev->lock);
	return NOTIFY_DONE;
}

static void mcc_screen_flip_notify(struct wmi_device *wdev,
				   union acpi_object *data)
{
	struct mcc_device *mdev = dev_get_drvdata(&wdev->dev);
	u64 payload = 0;
	bool decoded = mcc_screen_flip_payload_decode(data, &payload);
	bool valid = mcc_screen_flip_payload_valid(data);
	struct mcc_hotkey_record record = {
		.boottime_ns = ktime_get_boottime_ns(),
		.raw_prefix = payload,
		.object_type = data ? data->type : ACPI_TYPE_ANY,
		.buffer_length = data && data->type == ACPI_TYPE_BUFFER ?
			data->buffer.length : 0,
		.decoded = decoded,
		.kind = mcc_hotkey_classify(decoded, payload, daily_f19),
		.before_mode = MCC_HOTKEY_NO_MODE,
		.target_mode = MCC_HOTKEY_NO_MODE,
	};
	u32 index;
	bool busy;
	int ret;

	if (!mdev)
		return;

	/* Contention must not queue a physical mode command to execute later. */
	busy = !mutex_trylock(&mdev->lock);
	if (busy)
		mutex_lock(&mdev->lock);
	if (daily_f19 && !mdev->screen_flip_ready) {
		mutex_unlock(&mdev->lock);
		return;
	}
	if (enable_shared_hotkey_dispatch && mdev->screen_flip_ready &&
	    ktime_get_boottime_ns() >= mdev->hotkey_dispatch.deadline_ns) {
		mdev->screen_flip_ready = false;
		mdev->screen_flip_validation_done = true;
		mdev->hotkey_dispatch.gate_restore_error =
			mcc_screen_flip_gate_restore(mdev);
	}
	/* Malformed/long buffers retain only their first eight bytes, never
	 * pointers or unbounded firmware data. A prefix is not a decoded event.
	 */
	if (!decoded && data && data->type == ACPI_TYPE_BUFFER &&
	    data->buffer.pointer)
		for (index = 0; index < min_t(u32, data->buffer.length, 8); index++)
			record.raw_prefix |= (u64)data->buffer.pointer[index] << (index * 8);
	record.active = mdev->screen_flip_ready && !mdev->suspended &&
			!mdev->removed && mdev->screen_flip_input;
	record.action = mcc_hotkey_route(record.kind, record.active,
				       (daily_f19 || screen_flip_as_macro));
	if (record.kind == MCC_HOTKEY_PERFORMANCE && record.active) {
		if (enable_shared_hotkey_dispatch && power_supply_is_system_supplied() <= 0) {
			record.action = MCC_HOTKEY_PERFORMANCE_REJECTED;
			record.result = -ENOLINK;
		} else {
			mcc_hotkey_performance(mdev, &record,
					       daily_f19 || enable_shared_hotkey_dispatch, busy);
		}
	}
	if (record.action == MCC_HOTKEY_PERFORMANCE_COMMITTED)
		/* Cooldown includes transaction time, not just notify arrival. */
		mdev->hotkey_dispatch.last_performance_ns = ktime_get_boottime_ns();
	if ((daily_f19 || enable_shared_hotkey_dispatch) && record.action == MCC_HOTKEY_F13_KEY &&
	    mcc_hotkey_repeat(&mdev->hotkey_dispatch.last_rotation_ns, record.boottime_ns))
		record.action = MCC_HOTKEY_ROTATION_REPEAT;
	if (record.action == MCC_HOTKEY_RFKILL_KEY &&
	    mcc_hotkey_repeat(&mdev->hotkey_dispatch.last_rfkill_ns, record.boottime_ns))
		record.action = MCC_HOTKEY_RFKILL_REPEAT;
	if (record.active && record.kind == MCC_HOTKEY_FN_LIGHT) {
		/* AP-owned B1/B2 are the actual keyboard backlight requests.
		 * The last-key latch can already have changed on a quick tap.
		 * Keep these scan-only: keyboardd handles the step and the LED
		 * class reports the result, without a second desktop key action.
		 */
		if (payload == 0xb1 || payload == 0xb2) {
			input_event(mdev->screen_flip_input, EV_MSC, MSC_SCAN, payload);
			input_sync(mdev->screen_flip_input);
			record.action = MCC_HOTKEY_FN_SCAN;
		} else if (!busy && mcc_light_hint(mdev, 0xae, payload)) {
			/* A5 can also follow a software Win-lock change. */
			record.action = MCC_HOTKEY_FN_SCAN;
		}
	}
	if (!valid)
		mdev->screen_flip_unexpected_count++;
	else
		mdev->screen_flip_event_count++;
	if (decoded) {
		mdev->screen_flip_last_payload = payload;
		mdev->screen_flip_last_payload_valid = true;
		if (payload == MCC_MODE_SWITCH_PAYLOAD_CANDIDATE)
			mdev->screen_flip_candidate_b0_count++;
	}
	if (daily_f19 && record.action == MCC_HOTKEY_F13_KEY)
		record.action = MCC_HOTKEY_F19_KEY;
	if (record.action == MCC_HOTKEY_RFKILL_KEY) {
		input_report_key(mdev->screen_flip_input, KEY_RFKILL, 1);
		input_sync(mdev->screen_flip_input);
		input_report_key(mdev->screen_flip_input, KEY_RFKILL, 0);
		input_sync(mdev->screen_flip_input);
	} else if (record.action == MCC_HOTKEY_F19_KEY ||
	    record.action == MCC_HOTKEY_F13_KEY ||
	    record.action == MCC_HOTKEY_ROTATE_KEY) {
		input_report_key(mdev->screen_flip_input,
				 mcc_screen_flip_key(), 1);
		input_sync(mdev->screen_flip_input);
		input_report_key(mdev->screen_flip_input,
				 mcc_screen_flip_key(), 0);
		input_sync(mdev->screen_flip_input);
	}
	mcc_hotkey_record_event(&mdev->hotkey_trace, record);
	if (enable_shared_hotkey_dispatch && record.active &&
	    (record.kind == MCC_HOTKEY_UNKNOWN ||
	     record.kind == MCC_HOTKEY_MALFORMED || record.result)) {
		/* Preserve the record, stop admissions, and return the shared gate
		 * to firmware. Failed mode writes have already rolled back inside
		 * the named transaction; never replay them from a timeout worker.
		 */
		mdev->screen_flip_ready = false;
		mdev->screen_flip_validation_done = true;
		ret = mcc_screen_flip_gate_restore(mdev);
		mdev->hotkey_dispatch.gate_restore_error = ret;
		if (ret)
			dev_crit(&wdev->dev, "shared hotkey AP restore failed: %d\n", ret);
	}
	mutex_unlock(&mdev->lock);

	if (record.kind == MCC_HOTKEY_UNKNOWN || record.kind == MCC_HOTKEY_MALFORMED)
		dev_warn_ratelimited(&wdev->dev,
				     "shared hotkey %s raw-prefix=0x%llx action=%s\n",
				     mcc_hotkey_kind_name(record.kind), record.raw_prefix,
				     mcc_hotkey_action_name(record.action));
}

static int mcc_screen_flip_probe(struct wmi_device *wdev, const void *context)
{
	struct input_dev *input;
	struct mcc_device *mdev;
	int ret;

	if ((!daily_f19 && !enable_screen_flip_hotkey) || !mcc_dmi_matches())
		return -ENODEV;

	mutex_lock(&mcc_registry_lock);
	mdev = mcc_primary_device;
	if (mdev)
		kref_get(&mdev->refcount);
	mutex_unlock(&mcc_registry_lock);
	if (!mdev)
		return -ENODEV;

	input = devm_input_allocate_device(&wdev->dev);
	if (!input) {
		ret = -ENOMEM;
		goto put_device;
	}
	input->name = "Mechrevo Screen Rotation Hotkey";
	input->phys = "wmi/ABBC0F72/D2";
	input->id.bustype = BUS_HOST;
	input_set_capability(input, EV_KEY,
			     mcc_screen_flip_key());
	if (daily_f19) {
		input_set_capability(input, EV_KEY, KEY_RFKILL);
		input_set_capability(input, EV_MSC, MSC_SCAN);
	}
	ret = input_register_device(input);
	if (ret)
		goto put_device;

	mutex_lock(&mdev->lock);
	if (mdev->removed || mdev->suspended || mdev->screen_flip_wdev ||
	    (enable_shared_hotkey_dispatch && (mdev->owner || mdev->daily_blocked))) {
		ret = -EBUSY;
	} else {
		ret = daily_f19 && !daily_ec_dispatch ? 0 : mcc_screen_flip_gate_enable(mdev);
		if (!ret) {
			mdev->screen_flip_wdev = wdev;
			mdev->screen_flip_input = input;
			mdev->screen_flip_ready = !daily_f19 || daily_ec_dispatch;
			mdev->screen_flip_validation_done = false;
			mdev->screen_flip_event_count = 0;
			mdev->screen_flip_unexpected_count = 0;
			mdev->screen_flip_last_payload = 0;
			mdev->screen_flip_candidate_b0_count = 0;
			mdev->screen_flip_last_payload_valid = false;
			mdev->hotkey_dispatch.deadline_ns = daily_f19 ? U64_MAX : ktime_get_boottime_ns() +
				(u64)SCREEN_FLIP_VALIDATION_SECONDS * NSEC_PER_SEC;
			dev_set_drvdata(&wdev->dev, mdev);
			if (screen_flip_validation_seconds ==
			    SCREEN_FLIP_VALIDATION_SECONDS)
				mod_delayed_work(system_wq,
					 &mdev->screen_flip_validation_work,
					 screen_flip_validation_seconds * HZ);
		}
	}
	mutex_unlock(&mdev->lock);
	if (ret)
		goto put_device;

	if (daily_f19) {
		mdev->panel_notifier.notifier_call = mcc_panel_notify;
		ret = register_acpi_notifier(&mdev->panel_notifier);
		if (ret) {
			mdev->panel_notifier.notifier_call = NULL;
			dev_warn(&wdev->dev, "panel key lighting unavailable: %d\n", ret);
		}
	}
	dev_info(&wdev->dev,
		 "registered %s for D2 payload 0x%02x\n",
		 daily_f19 ? "KEY_F19" : screen_flip_as_macro ? "KEY_F13" : "KEY_ROTATE_DISPLAY", SCREEN_FLIP_PAYLOAD);
	return 0;

put_device:
	kref_put(&mdev->refcount, mcc_device_release);
	return ret;
}

static void mcc_screen_flip_remove(struct wmi_device *wdev)
{
	struct mcc_device *mdev = dev_get_drvdata(&wdev->dev);
	int ret = 0;

	if (!mdev)
		return;

	if (mdev->panel_notifier.notifier_call) {
		unregister_acpi_notifier(&mdev->panel_notifier);
		mdev->panel_notifier.notifier_call = NULL;
	}
	mutex_lock(&mdev->lock);
	mdev->screen_flip_ready = false;
	mdev->screen_flip_validation_done = true;
	mutex_unlock(&mdev->lock);
	cancel_delayed_work_sync(&mdev->screen_flip_validation_work);

	mutex_lock(&mdev->lock);
	ret = mcc_screen_flip_gate_restore(mdev);
	mdev->screen_flip_input = NULL;
	mdev->screen_flip_wdev = NULL;
	mutex_unlock(&mdev->lock);
	if (ret)
		dev_crit(&wdev->dev, "failed to restore AP-present bit: %d\n", ret);
	dev_set_drvdata(&wdev->dev, NULL);
	kref_put(&mdev->refcount, mcc_device_release);
}

/*
 * The DSDT exposes the firmware Custom latch through AMW0.WMBC OEMG,
 * selector 0x0500.  Keep this transport private and named: selector 1/2
 * invoke INOU.CTAF(0/1), while selector 4 returns INOU.CSTM.  The command
 * buffer is little-endian and WMBC copies it into AMW0.AC00 before OEMG.
 */
static int mcc_custom_flag_call(struct mcc_device *mdev, u8 selector,
					u8 *value, bool readback)
{
	u8 command[sizeof(u64)] = {
		selector, 0, 0, 0, 0, 5, 0, 0
	};
	union acpi_object args[3] = {
		{
			.integer = {
				.type = ACPI_TYPE_INTEGER,
				.value = 0,
			},
		},
		{
			.integer = {
				.type = ACPI_TYPE_INTEGER,
				.value = 4,
			},
		},
		{
			.buffer = {
				.type = ACPI_TYPE_BUFFER,
				.length = sizeof(command),
				.pointer = command,
			},
		},
	};
	struct acpi_object_list input = {
		.count = ARRAY_SIZE(args),
		.pointer = args,
	};
	struct acpi_buffer output = {
		.length = ACPI_ALLOCATE_BUFFER,
		.pointer = NULL,
	};
	union acpi_object *result;
	acpi_status status;
	int ret = 0;

	if (selector < CUSTOM_FLAG_CLEAR || selector > CUSTOM_FLAG_QUERY)
		return -EINVAL;

	status = acpi_evaluate_object(mdev->amw0_handle, "WMBC", &input,
				      &output);
	if (ACPI_FAILURE(status))
		return -EIO;
	result = output.pointer;
	if (readback) {
		if (!result || result->type != ACPI_TYPE_INTEGER ||
		    result->integer.value > U8_MAX)
			ret = -EPROTO;
		else
			*value = result->integer.value;
	}
	ACPI_FREE(output.pointer);
	return ret;
}

static int mcc_custom_flag_query(struct mcc_device *mdev, u8 *value)
{
	int ret;

	ret = mcc_custom_flag_call(mdev, CUSTOM_FLAG_QUERY, value, true);
	if (ret)
		return ret;
	return *value <= 1 ? 0 : -EPROTO;
}

static int mcc_set_custom_aml(struct mcc_device *mdev, bool enabled)
{
	u8 result;
	u8 expected_result = enabled ? CUSTOM_FLAG_RESULT_SET :
		CUSTOM_FLAG_RESULT_CLEAR;
	u8 expected_cstm = enabled ? 1 : 0;
	int ret;

	ret = mcc_custom_flag_call(mdev, enabled ? CUSTOM_FLAG_SET :
				   CUSTOM_FLAG_CLEAR, &result, true);
	if (ret)
		return ret;
	if (result != expected_result)
		return -EIO;
	ret = mcc_custom_flag_query(mdev, &result);
	if (ret)
		return ret;
	return result == expected_cstm ? 0 : -EIO;
}

/* WMBC copies the eight-byte command into AMW0.AC00 before OEMG decodes its
 * two DWORDs. Selectors 0/1 are the OEM dGPU power setters; 2/3 are reads. */
static int mcc_igpu_eco_call(struct mcc_device *mdev, u8 selector,
				     u8 *value)
{
	u8 command[sizeof(u64)] = { selector, 0, 0, 0, 0, 3, 0, 0 };
	union acpi_object args[3] = {
		{
			.integer = {
				.type = ACPI_TYPE_INTEGER,
				.value = 0,
			},
		},
		{
			.integer = {
				.type = ACPI_TYPE_INTEGER,
				.value = 4,
			},
		},
		{
			.buffer = {
				.type = ACPI_TYPE_BUFFER,
				.length = sizeof(command),
				.pointer = command,
			},
		},
	};
	struct acpi_object_list input = {
		.count = ARRAY_SIZE(args),
		.pointer = args,
	};
	struct acpi_buffer output = {
		.length = ACPI_ALLOCATE_BUFFER,
		.pointer = NULL,
	};
	union acpi_object *result;
	acpi_status status;
	int ret = 0;

	if (selector > IGPU_ECO_SUPPORT)
		return -EINVAL;

	status = acpi_evaluate_object(mdev->amw0_handle, "WMBC", &input,
				      &output);
	if (ACPI_FAILURE(status))
		return -EIO;

	result = output.pointer;
	if (!result || result->type != ACPI_TYPE_INTEGER ||
	    result->integer.value > U8_MAX)
		ret = -EPROTO;
	else
		*value = result->integer.value;
	ACPI_FREE(output.pointer);
	return ret;
}

static int mcc_igpu_eco_query(struct mcc_device *mdev, u8 selector, u8 *value)
{
	if (selector != IGPU_ECO_DGPU_STATUS && selector != IGPU_ECO_SUPPORT)
		return -EINVAL;
	return mcc_igpu_eco_call(mdev, selector, value);
}

static int mcc_wait_igpu_eco(struct mcc_device *mdev, u8 expected)
{
	unsigned long timeout = jiffies + msecs_to_jiffies(3000);
	u8 actual;
	int ret;

	for (;;) {
		ret = mcc_igpu_eco_query(mdev, IGPU_ECO_DGPU_STATUS, &actual);
		if (ret)
			return ret;
		if (actual == expected)
			return 0;
		if (time_after_eq(jiffies, timeout))
			return -ETIMEDOUT;
		msleep(50);
	}
}

static int mcc_set_igpu_eco(struct mcc_device *mdev, bool enabled)
{
	u8 selector = enabled ? IGPU_ECO_DISABLE_DGPU : IGPU_ECO_ENABLE_DGPU;
	u8 expected = enabled ? IGPU_ECO_RESULT_OFF : IGPU_ECO_RESULT_ON;
	u8 receipt;
	int ret;

	ret = mcc_igpu_eco_call(mdev, selector, &receipt);
	if (ret)
		return ret;
	/* IGPS(1) returns 2 when the eject notification timed out. */
	if (enabled && receipt == 2)
		return -ETIMEDOUT;
	return mcc_wait_igpu_eco(mdev, expected);
}

static int mcc_read_igpu_eco_state(struct mcc_device *mdev,
				   struct mcc_igpu_eco_state *state)
{
	int ret;

	memset(state, 0, sizeof(*state));
	state->api_version = MCC_API_VERSION;
	ret = mcc_igpu_eco_query(mdev, IGPU_ECO_SUPPORT,
				 &state->support_raw);
	if (ret)
		return ret;
	ret = mcc_igpu_eco_query(mdev, IGPU_ECO_DGPU_STATUS,
				 &state->dgpu_power_raw);
	if (ret)
		return ret;

	state->supported = state->support_raw == IGPU_ECO_RESULT_OFF;
	if (state->dgpu_power_raw == IGPU_ECO_RESULT_OFF)
		state->dgpu_power_state = MCC_DGPU_POWER_OFF;
	else if (state->dgpu_power_raw == IGPU_ECO_RESULT_ON)
		state->dgpu_power_state = MCC_DGPU_POWER_ON;
	else
		state->dgpu_power_state = MCC_DGPU_POWER_UNKNOWN;
	return 0;
}

static int mcc_wait_mode_bits(struct mcc_device *mdev,
			      u8 expected_mode_bits,
			      bool expected_custom,
			      bool expected_fan_boost)
{
	unsigned long timeout = jiffies +
		msecs_to_jiffies(MCC_MODE_POLL_TIMEOUT_MS);
	u8 custom_status;
	u8 fan_mode;
	int ret;

	for (;;) {
		ret = mcc_ec_read(mdev, EC_CUSTOM_STATUS, &custom_status);
		if (ret)
			return ret;
		ret = mcc_ec_read(mdev, EC_FAN_MODE, &fan_mode);
		if (ret)
			return ret;

		if (!!(custom_status & CUSTOM_STATUS_BIT) == expected_custom &&
		    (fan_mode & FAN_MODE_STATUS_MASK) == expected_mode_bits &&
		    !!(fan_mode & FAN_BOOST_BIT) == expected_fan_boost)
			return 0;
		if (time_after_eq(jiffies, timeout))
			return -ETIMEDOUT;
		msleep(MCC_MODE_POLL_INTERVAL_MS);
	}
}

static int mcc_read_raw_state(struct mcc_device *mdev,
			      struct mcc_raw_state *state)
{
	struct mcc_read_target fields[] = {
		{ EC_GPU_CONTROL, &state->gpu_control },
		{ EC_GPU_CTGP_DELTA, &state->gpu_ctgp_delta },
		{ EC_GPU_DB_TPP, &state->gpu_db_tpp },
		{ EC_GPU_DB_MAX, &state->gpu_db_max },
		{ EC_FAN_MODE, &state->fan_mode },
		{ EC_CUSTOM_COMMAND, &state->custom_command },
		{ EC_CUSTOM_STATUS, &state->custom_status },
		{ EC_CUSTOM_MODE_GATE, &state->custom_mode_gate },
		{ EC_CPU_SPL, &state->cpu_spl },
		{ EC_CPU_SPPT, &state->cpu_sppt },
		{ EC_CPU_FPPT, &state->cpu_fppt },
		{ EC_CPU_TCC, &state->cpu_tcc },
		{ EC_FAN_SWITCH, &state->fan_switch },
		{ EC_FAN_RESPECTIVE, &state->fan_respective },
		{ EC_RAM_FAN_CONTROL, &state->ram_fan_control },
		{ EC_LOGO_MODE, &state->logo_mode },
		{ EC_LOGO_RED, &state->logo_red },
		{ EC_LOGO_GREEN, &state->logo_green },
		{ EC_LOGO_BLUE, &state->logo_blue },
		{ EC_LOGO_APPLY, &state->logo_apply },
		{ EC_LOGO_CONTROL, &state->logo_control },
	};
	int i;
	int ret;

	state->custom_aml = 0;
	state->custom_aml_valid = false;

	for (i = 0; i < ARRAY_SIZE(fields); i++) {
		ret = mcc_ec_read(mdev, fields[i].offset, fields[i].value);
		if (ret)
			return ret;
	}
	ret = mcc_custom_flag_query(mdev, &state->custom_aml);
	if (ret)
		return ret;
	state->custom_aml_valid = true;

	for (i = 0; i < MCC_FAN_POINTS; i++) {
		ret = mcc_ec_read(mdev, EC_CPU_UP_BASE + i, &state->cpu_up[i]);
		if (ret)
			return ret;
		ret = mcc_ec_read(mdev, EC_GPU_UP_BASE + i, &state->gpu_up[i]);
		if (ret)
			return ret;
	}

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_read(mdev, EC_CPU_DOWN_BASE + i,
				  &state->cpu_down[i]);
		if (ret)
			return ret;
		ret = mcc_ec_read(mdev, EC_GPU_DOWN_BASE + i,
				  &state->gpu_down[i]);
		if (ret)
			return ret;
	}

	for (i = 0; i < MCC_FAN_POINTS; i++) {
		ret = mcc_ec_read(mdev, EC_CPU_DUTY_BASE + i,
				  &state->cpu_duty[i]);
		if (ret)
			return ret;
		ret = mcc_ec_read(mdev, EC_GPU_DUTY_BASE + i,
				  &state->gpu_duty[i]);
		if (ret)
			return ret;
	}

	return 0;
}

static int mcc_raw_state_fan_command(const struct mcc_raw_state *state,
				     u8 *command)
{
	u8 mode_bits = state->fan_mode & FAN_MODE_STATUS_MASK;
	u8 value;

	/* Recreate an original-EXE command; never write observed auxiliary bit 5. */
	if (state->custom_status & CUSTOM_STATUS_BIT)
		value = FAN_MODE_BALANCED;
	else if (mode_bits == FAN_MODE_STATUS_OFFICE)
		value = FAN_MODE_OFFICE;
	else if (mode_bits == FAN_MODE_STATUS_TURBO)
		value = FAN_MODE_TURBO;
	else if (mode_bits == FAN_MODE_BALANCED)
		value = FAN_MODE_BALANCED;
	else
		return -EPROTO;

	if (state->fan_mode & FAN_BOOST_BIT)
		value |= FAN_BOOST_BIT;
	*command = value;
	return 0;
}

static int mcc_write_raw_state(struct mcc_device *mdev,
			       const struct mcc_raw_state *state)
{
	u8 current_logo_mode;
	u8 current_logo_red;
	u8 current_logo_green;
	u8 current_logo_blue;
	u8 current_logo_apply;
	u8 current_logo_control;
	u8 current_fan_respective;
	u8 current_custom_gate;
	u8 fan_mode_command;
	bool logo_changed = true;
	int first_error = 0;
	int i;
	int ret;

	ret = mcc_raw_state_fan_command(state, &fan_mode_command);
	if (ret)
		return ret;

	if (!mcc_ec_read(mdev, EC_LOGO_MODE, &current_logo_mode) &&
	    !mcc_ec_read(mdev, EC_LOGO_RED, &current_logo_red) &&
	    !mcc_ec_read(mdev, EC_LOGO_GREEN, &current_logo_green) &&
	    !mcc_ec_read(mdev, EC_LOGO_BLUE, &current_logo_blue) &&
	    !mcc_ec_read(mdev, EC_LOGO_APPLY, &current_logo_apply) &&
	    !mcc_ec_read(mdev, EC_LOGO_CONTROL, &current_logo_control) &&
	    !mcc_ec_read(mdev, EC_FAN_RESPECTIVE,
			 &current_fan_respective))
		logo_changed =
			(current_logo_mode & LOGO_MIX_BIT) !=
			(state->logo_mode & LOGO_MIX_BIT) ||
			current_logo_red != state->logo_red ||
			current_logo_green != state->logo_green ||
			current_logo_blue != state->logo_blue ||
			((current_logo_apply ^ state->logo_apply) & ~LOGO_APPLY_BIT) ||
			current_logo_control != state->logo_control ||
			(current_fan_respective & LOGO_BREATHING_MASK) !=
			(state->fan_respective & LOGO_BREATHING_MASK);

#define MCC_RESTORE(offset, value) do { \
	ret = mcc_ec_write_verified(mdev, (offset), (value)); \
	if (ret && !first_error) \
		first_error = ret; \
} while (0)

#define MCC_RESTORE_BITS(offset, mask, value) do { \
	ret = mcc_ec_update_bits_verified(mdev, (offset), (mask), (value)); \
	if (ret && !first_error) \
		first_error = ret; \
} while (0)

	/* Never restore a table while firmware may still be consuming RAM data. */
	ret = mcc_ec_write_verified(mdev, EC_RAM_FAN_CONTROL,
				    state->ram_fan_control & ~RAM_FAN_CONTROL_BIT);
	if (ret)
		return ret;

	for (i = 0; i < MCC_FAN_POINTS; i++)
		MCC_RESTORE(EC_CPU_UP_BASE + i, state->cpu_up[i]);
	for (i = 0; i < 15; i++)
		MCC_RESTORE(EC_CPU_DOWN_BASE + i, state->cpu_down[i]);
	for (i = 0; i < MCC_FAN_POINTS; i++)
		MCC_RESTORE(EC_CPU_DUTY_BASE + i, state->cpu_duty[i]);

	for (i = 0; i < MCC_FAN_POINTS; i++)
		MCC_RESTORE(EC_GPU_UP_BASE + i, state->gpu_up[i]);
	for (i = 0; i < 15; i++)
		MCC_RESTORE(EC_GPU_DOWN_BASE + i, state->gpu_down[i]);
	for (i = 0; i < MCC_FAN_POINTS; i++)
		MCC_RESTORE(EC_GPU_DUTY_BASE + i, state->gpu_duty[i]);

	MCC_RESTORE(EC_FAN_RESPECTIVE, state->fan_respective);
	if (logo_changed) {
		MCC_RESTORE_BITS(EC_LOGO_MODE, LOGO_MIX_BIT,
				 state->logo_mode);
		MCC_RESTORE(EC_LOGO_RED, state->logo_red);
		MCC_RESTORE(EC_LOGO_GREEN, state->logo_green);
		MCC_RESTORE(EC_LOGO_BLUE, state->logo_blue);
		MCC_RESTORE(EC_LOGO_CONTROL, state->logo_control);
		/*
		 * Logo apply is an OEM edge/command trigger.  Keep bit 4
		 * asserted after restoring the fields; clearing it immediately
		 * can cancel the asynchronous firmware update before the
		 * restored visual state reaches the lid controller.
		 */
		MCC_RESTORE(EC_LOGO_APPLY,
			    state->logo_apply | LOGO_APPLY_BIT);
	}
	MCC_RESTORE(EC_FAN_SWITCH, state->fan_switch);
	MCC_RESTORE(EC_CPU_SPL, state->cpu_spl);
	MCC_RESTORE(EC_CPU_SPPT, state->cpu_sppt);
	MCC_RESTORE(EC_CPU_FPPT, state->cpu_fppt);
	MCC_RESTORE(EC_CPU_TCC, state->cpu_tcc);
	MCC_RESTORE(EC_GPU_CTGP_DELTA, state->gpu_ctgp_delta);
	MCC_RESTORE(EC_GPU_DB_TPP, state->gpu_db_tpp);
	MCC_RESTORE(EC_GPU_DB_MAX, state->gpu_db_max);
	MCC_RESTORE(EC_GPU_CONTROL, state->gpu_control);
	/*
	 * OEM SetFanMode writes the CustomerModeLight bit directly.  For Custom it
	 * sets 0x727 bit 6 before 0x751; fixed modes write 0x751 first and then
	 * clear the bit.  Preserve that ordering while reconstructing a snapshot.
	 */
	if (state->custom_status & CUSTOM_STATUS_BIT)
		MCC_RESTORE_BITS(EC_CUSTOM_STATUS, CUSTOM_STATUS_BIT,
				 state->custom_status);
	MCC_RESTORE(EC_FAN_MODE, fan_mode_command);
	if (!(state->custom_status & CUSTOM_STATUS_BIT))
		MCC_RESTORE_BITS(EC_CUSTOM_STATUS, CUSTOM_STATUS_BIT,
				 state->custom_status);
	MCC_RESTORE_BITS(EC_CUSTOM_COMMAND, CUSTOM_COMMAND_BIT,
			 state->custom_command);
	if (!first_error && state->custom_aml_valid) {
		u8 current_cstm;

		ret = mcc_custom_flag_query(mdev, &current_cstm);
		if (ret)
			first_error = ret;
		else if (current_cstm != state->custom_aml)
			first_error = mcc_set_custom_aml(
				mdev, state->custom_aml == 1);
	}
	if (!first_error) {
		ret = mcc_ec_read(mdev, EC_CUSTOM_MODE_GATE,
				  &current_custom_gate);
		if (ret)
			first_error = ret;
		else if (current_custom_gate != state->custom_mode_gate)
			MCC_RESTORE(EC_CUSTOM_MODE_GATE,
				    state->custom_mode_gate);
	}
	/* A partial restore must stay on the firmware's automatic fan policy. */
	if (!first_error)
		MCC_RESTORE(EC_RAM_FAN_CONTROL, state->ram_fan_control);
	if (!first_error) {
		ret = mcc_wait_mode_bits(
			mdev, state->fan_mode & FAN_MODE_STATUS_MASK,
			!!(state->custom_status & CUSTOM_STATUS_BIT),
			!!(state->fan_mode & FAN_BOOST_BIT));
		if (ret)
			first_error = ret;
	}
#undef MCC_RESTORE
#undef MCC_RESTORE_BITS

	return first_error;
}

/* Bit 7 is updated asynchronously by firmware. Verify the target only. */
static int mcc_charge_target_write(struct mcc_device *mdev, u8 raw, u8 target)
{
	u8 verify;
	int ret;

	ret = mcc_ec_write(mdev, EC_CHARGE_UPPER, (raw & BIT(7)) | target);
	if (ret)
		return ret;
	ret = mcc_ec_read(mdev, EC_CHARGE_UPPER, &verify);
	if (ret)
		return ret;
	return (verify & 0x7f) == target ? 0 : -EIO;
}

static const enum power_supply_property mcc_charge_properties[] = {
	POWER_SUPPLY_PROP_CHARGE_CONTROL_END_THRESHOLD,
};

static int mcc_threshold_get(struct power_supply *psy,
			     const struct power_supply_ext *ext, void *data,
			     enum power_supply_property prop,
			     union power_supply_propval *value)
{
	struct mcc_device *mdev = data;
	u8 raw;
	int ret;

	mutex_lock(&mdev->lock);
	ret = mdev->removed ? -ENODEV : mdev->suspended ? -EHOSTDOWN :
		mcc_ec_read(mdev, EC_CHARGE_UPPER, &raw);
	if (!ret) {
		raw &= 0x7f;
		if (raw > 100)
			ret = -EIO;
		else
			value->intval = raw ? raw : 100;
	}
	mutex_unlock(&mdev->lock);
	return ret;
}

static int mcc_threshold_set(struct power_supply *psy,
			     const struct power_supply_ext *ext, void *data,
			     enum power_supply_property prop,
			     const union power_supply_propval *value)
{
	struct mcc_device *mdev = data;
	bool changed = false;
	u8 raw, current_raw, target, project;
	int ret;

	if (value->intval < 40 || value->intval > 100)
		return -EINVAL;
	target = value->intval == 100 ? 0 : value->intval;
	mutex_lock(&mdev->lock);
	ret = mdev->removed ? -ENODEV : mdev->suspended ? -EHOSTDOWN :
		mdev->daily_blocked ? -EUCLEAN : mdev->owner ? -EBUSY :
		mcc_ec_read(mdev, EC_PROJECT_ID, &project);
	if (!ret && project != MCC_EXPECTED_PROJECT_ID)
		ret = -EKEYREJECTED;
	if (!ret)
		ret = mcc_ec_read(mdev, EC_CHARGE_UPPER, &raw);
	if (!ret && (raw & 0x7f) > 100)
		ret = -EIO;
	if (!ret && (raw & 0x7f) != target) {
		ret = mcc_charge_target_write(mdev, raw, target);
		changed = !ret;
		if (ret && (mcc_ec_read(mdev, EC_CHARGE_UPPER, &current_raw) ||
			    current_raw == U8_MAX ||
			    mcc_charge_target_write(mdev, current_raw, raw & 0x7f))) {
			mdev->daily_blocked = true;
			ret = -EUCLEAN;
		}
	}
	mutex_unlock(&mdev->lock);
	if (changed)
		power_supply_changed(psy);
	return ret;
}

static int mcc_threshold_writable(struct power_supply *psy,
				  const struct power_supply_ext *ext, void *data,
				  enum power_supply_property prop)
{
	return prop == POWER_SUPPLY_PROP_CHARGE_CONTROL_END_THRESHOLD;
}

static const struct power_supply_ext mcc_charge_ext = {
	.name = "mechrevo-canglong-charge",
	.properties = mcc_charge_properties,
	.num_properties = ARRAY_SIZE(mcc_charge_properties),
	.get_property = mcc_threshold_get,
	.set_property = mcc_threshold_set,
	.property_is_writeable = mcc_threshold_writable,
};

static int mcc_battery_add(struct power_supply *psy, struct acpi_battery_hook *hook)
{
	struct mcc_device *mdev = container_of(hook, struct mcc_device, battery_hook);
	struct device *dev = mdev->miscdev.parent;
	union power_supply_propval value = { .intval = boot_charge_end_threshold };
	int ret;

	if (strcmp(psy->desc->name, "BAT0"))
		return 0;
	ret = power_supply_register_extension(psy, &mcc_charge_ext, dev, mdev);
	if (ret) {
		dev_warn(dev, "BAT0 threshold registration failed: %d\n", ret);
		return 0;
	}
	mdev->charge_battery = psy;
	if (boot_charge_end_threshold) {
		ret = mcc_threshold_set(psy, &mcc_charge_ext, mdev,
					POWER_SUPPLY_PROP_CHARGE_CONTROL_END_THRESHOLD, &value);
		if (ret)
			dev_warn(dev, "BAT0 startup threshold failed: %d\n", ret);
	}
	return 0;
}

static int mcc_battery_remove(struct power_supply *psy, struct acpi_battery_hook *hook)
{
	struct mcc_device *mdev = container_of(hook, struct mcc_device, battery_hook);

	if (mdev->charge_battery == psy) {
		power_supply_unregister_extension(psy, &mcc_charge_ext);
		mdev->charge_battery = NULL;
	}
	return 0;
}

static int mcc_restore_session(struct mcc_device *mdev,
			       struct mcc_session *session)
{
	if (session->charge_restore) {
		u8 raw;
		int ret = mcc_ec_read(mdev, EC_CHARGE_UPPER, &raw);

		if (ret || raw == U8_MAX)
			return ret ? ret : -EIO;
		ret = mcc_charge_target_write(mdev, raw, session->original_charge_target);
		if (!ret)
			session->charge_restore = false;
		return ret;
	}
	if (session->igpu_restore)
		return mcc_set_igpu_eco(mdev, false);
	if (session->input_restore)
		return mcc_set_input_key_state(mdev,
					       session->input_restore_selector,
					       session->input_restore_value);
	return mcc_write_raw_state(mdev, &session->restore);
}

static void mcc_lease_work(struct work_struct *work)
{
	struct mcc_device *mdev = container_of(to_delayed_work(work),
					       struct mcc_device, lease_work);
	struct mcc_session *owner;
	bool detached = false;
	bool was_forced;
	int ret;

	mutex_lock(&mdev->lock);
	owner = mdev->owner;
	if (!owner || mdev->removed) {
		mutex_unlock(&mdev->lock);
		return;
	}

	was_forced = owner->restore_forced;
	if (was_forced ||
	    (owner->igpu_restore && time_after_eq(jiffies, owner->igpu_deadline)) ||
	    time_after(jiffies, owner->last_heartbeat + MCC_LEASE_TIMEOUT)) {
		owner->restore_forced = true;
		if (owner->restore_valid) {
			ret = mcc_restore_session(mdev, owner);
			if (ret) {
				dev_crit(&mdev->adev->dev,
					 "forced lease rollback failed (%d); "
					 "firmware state requires inspection\n",
					 ret);
				mod_delayed_work(system_wq, &mdev->lease_work,
						 MCC_LEASE_INTERVAL);
				mutex_unlock(&mdev->lock);
				return;
			}
			if (owner->detached)
				dev_warn(&mdev->adev->dev,
					 "detached lease rollback completed\n");
			else if (was_forced)
				dev_warn(&mdev->adev->dev,
					 "pending lease rollback completed\n");
			else
				dev_warn(&mdev->adev->dev,
					 "lease expired; pre-write state restored\n");
		}
		detached = owner->detached;
		owner->restore_valid = false;
		owner->input_restore = false;
		owner->igpu_restore = false;
		owner->restore_forced = false;
		mdev->owner = NULL;
		mutex_unlock(&mdev->lock);
		if (detached)
			mcc_session_release(owner);
		return;
	}

	mod_delayed_work(system_wq, &mdev->lease_work, MCC_LEASE_INTERVAL);
	mutex_unlock(&mdev->lock);
}

/* Mirrors the EC-backed branch of the same-machine OEM GetFanMode() JIT. */
static u8 mcc_decode_mode(u8 fan_mode, u8 custom_status)
{
	u8 value = fan_mode & FAN_MODE_STATUS_MASK;

	/*
	 * The physical key's 0xa0/0x30/0x20 observations all normalize via
	 * bits 7/4.  Bit 5 is deliberately excluded, as it is from the OEM JIT.
	 */

	if (custom_status & CUSTOM_STATUS_BIT)
		return MCC_MODE_CUSTOM;
	if (value == FAN_MODE_STATUS_OFFICE)
		return MCC_MODE_OFFICE;
	if (value == FAN_MODE_STATUS_TURBO)
		return MCC_MODE_TURBO;
	/* OEM GetFanMode keeps its Balanced default for 0x00 and 0x90. */
	return MCC_MODE_BALANCED;
}

static int mcc_read_snapshot(struct mcc_device *mdev,
			     struct mcc_snapshot *snapshot)
{
	u8 cpu_spl;
	u8 cpu_sppt;
	u8 cpu_fppt;
	u8 cpu_tcc;
	u8 gpu_ctgp_delta;
	u8 gpu_db_max;
	u8 fan_switch;
	u8 fan_respective;
	u8 ram_fan_control;
	u8 cpu_temp;
	u8 gpu_temp;
	u8 fan1_pwm;
	u8 fan2_pwm;
	u8 project_id;
	u8 fan1_rpm_hi;
	u8 fan1_rpm_lo;
	u8 fan2_rpm_hi;
	u8 fan2_rpm_lo;
	u8 fan_mode;
	u8 custom_command;
	u8 custom_status;
	u8 custom_mode_gate;
	u8 custom_aml;
	u8 gpu_control;
	u8 logo_mode;
	u8 logo_red;
	u8 logo_green;
	u8 logo_blue;
	u8 logo_control;
	u8 battery_health;
	u8 policy_byte;
	u8 win_key_status;
	u8 fn_key_control;
	u8 copilot_key_control;
	struct mcc_read_target fields[] = {
		{ EC_FAN_MODE, &fan_mode },
		{ EC_CUSTOM_COMMAND, &custom_command },
		{ EC_CUSTOM_STATUS, &custom_status },
		{ EC_CUSTOM_MODE_GATE, &custom_mode_gate },
		{ EC_CPU_SPL, &cpu_spl },
		{ EC_CPU_SPPT, &cpu_sppt },
		{ EC_CPU_FPPT, &cpu_fppt },
		{ EC_CPU_TCC, &cpu_tcc },
		{ EC_GPU_CONTROL, &gpu_control },
		{ EC_GPU_CTGP_DELTA, &gpu_ctgp_delta },
		{ EC_GPU_DB_MAX, &gpu_db_max },
		{ EC_FAN_SWITCH, &fan_switch },
		{ EC_FAN_RESPECTIVE, &fan_respective },
		{ EC_RAM_FAN_CONTROL, &ram_fan_control },
		{ EC_LOGO_MODE, &logo_mode },
		{ EC_LOGO_RED, &logo_red },
		{ EC_LOGO_GREEN, &logo_green },
		{ EC_LOGO_BLUE, &logo_blue },
		{ EC_LOGO_CONTROL, &logo_control },
		{ EC_BATTERY_HEALTH, &battery_health },
		{ EC_WIN_KEY_STATUS, &win_key_status },
		{ EC_FN_KEY_CONTROL, &fn_key_control },
		{ EC_COPILOT_KEY_CONTROL, &copilot_key_control },
		{ EC_CPU_TEMP, &cpu_temp },
		{ EC_GPU_TEMP, &gpu_temp },
		{ EC_FAN1_RPM_HI, &fan1_rpm_hi },
		{ EC_FAN1_RPM_LO, &fan1_rpm_lo },
		{ EC_FAN2_RPM_HI, &fan2_rpm_hi },
		{ EC_FAN2_RPM_LO, &fan2_rpm_lo },
		{ EC_FAN1_PWM, &fan1_pwm },
		{ EC_FAN2_PWM, &fan2_pwm },
		{ EC_PROJECT_ID, &project_id },
	};
	int i;
	int ret;

	memset(snapshot, 0, sizeof(*snapshot));
	snapshot->api_version = MCC_API_VERSION;
	snapshot->supported = MCC_SUPPORT_CANDIDATE_SENSORS |
		MCC_SUPPORT_MODE_STATE |
		MCC_SUPPORT_CUSTOM_CPU | MCC_SUPPORT_CUSTOM_GPU_EC |
		MCC_SUPPORT_FAN_TABLE | MCC_SUPPORT_FIXED_PROFILE_EC |
		MCC_SUPPORT_FAN_BOOST | MCC_SUPPORT_IGPU_ECO_READ |
		MCC_SUPPORT_FAN_DEFAULT_RESTORE |
		MCC_SUPPORT_FULL_FAN_TABLE_VERIFY |
		MCC_SUPPORT_CUSTOM_GATE_READ |
		MCC_SUPPORT_CHARGE_DIAGNOSTICS_READ |
		MCC_SUPPORT_INPUT_KEY_STATE |
		MCC_SUPPORT_INPUT_KEY_WRITE;
	for (i = 0; i < ARRAY_SIZE(fields); i++) {
		ret = mcc_ec_read(mdev, fields[i].offset, fields[i].value);
		if (ret)
			return ret;
	}
	ret = mcc_custom_flag_query(mdev, &custom_aml);
	if (ret)
		return ret;

	if (enable_daily_controls && !mdev->daily_blocked &&
	    project_id == MCC_EXPECTED_PROJECT_ID)
		snapshot->supported |= MCC_SUPPORT_DAILY_CONTROLS |
				       MCC_SUPPORT_DAILY_PERFORMANCE | MCC_SUPPORT_DAILY_FAN_RESTORE |
				       MCC_SUPPORT_DAILY_POWER | MCC_SUPPORT_WEBCAM |
				       MCC_SUPPORT_MUX_WAKE_DGPU;

	snapshot->fan_boost = !!(fan_mode & FAN_BOOST_BIT);
	snapshot->custom_mode = !!(custom_status & CUSTOM_STATUS_BIT);
	snapshot->mode = mcc_decode_mode(fan_mode, custom_status);
	snapshot->fan_mode_raw = fan_mode;
	snapshot->custom_command_raw = custom_command;
	snapshot->custom_status_raw = custom_status;
	snapshot->custom_mode_ec_raw = custom_mode_gate;
	snapshot->custom_aml_enabled = custom_aml;

	snapshot->cpu_spl_w = cpu_spl;
	snapshot->cpu_sppt_w = cpu_sppt;
	snapshot->cpu_fppt_w = cpu_fppt;
	snapshot->cpu_tcc_enabled = !!(cpu_tcc & BIT(7));
	snapshot->cpu_tcc_c = cpu_tcc & 0x7f;
	/* Optional observations must not invalidate the control snapshot. */
	if (!mcc_ec_read(mdev, EC_ADAPTER_ID, &policy_byte)) {
		snapshot->adapter_id = (policy_byte >> 3) & 0xf;
		snapshot->supported |= MCC_SUPPORT_ADPT_READ;
	}
	if (!mcc_ec_read(mdev, EC_DXDB, &policy_byte)) {
		snapshot->dxdb = policy_byte >> 5;
		snapshot->supported |= MCC_SUPPORT_DXDB_READ;
	}

	snapshot->gpu_ctgp_control_enabled =
		!!(gpu_control & GPU_CTGP_CONTROL_BIT);
	snapshot->gpu_dynamic_boost_control_enabled =
		!!(gpu_control & GPU_DB_CONTROL_BIT);
	snapshot->gpu_dynamic_boost_enabled =
		!!(gpu_control & GPU_DB_ENABLE_BIT);
	snapshot->gpu_ctgp_target_w = GPU_DEFAULT_TGP_W + gpu_ctgp_delta;
	snapshot->gpu_dynamic_boost_w = gpu_db_max;

	snapshot->fan_switch_enabled = !!(fan_switch & BIT(7));
	snapshot->fan_switch_ms = (fan_switch & 0x7f) * 100;
	snapshot->fan_respective = !!(fan_respective & FAN_RESPECTIVE_BIT);
	snapshot->ram_fan_active = !!(ram_fan_control & RAM_FAN_CONTROL_BIT);

	snapshot->candidate_cpu_temp_c = cpu_temp;
	snapshot->candidate_gpu_temp_c = gpu_temp;
	snapshot->candidate_fan1_rpm = ((u16)fan1_rpm_hi << 8) | fan1_rpm_lo;
	snapshot->candidate_fan2_rpm = ((u16)fan2_rpm_hi << 8) | fan2_rpm_lo;
	snapshot->candidate_fan1_pwm_raw = fan1_pwm;
	snapshot->candidate_fan2_pwm_raw = fan2_pwm;
	snapshot->project_id = project_id;
	snapshot->supported |= MCC_SUPPORT_BATTERY_HEALTH_READ |
		MCC_SUPPORT_AC_RECOVERY_READ | MCC_SUPPORT_USB_CHARGER_READ;
	snapshot->supported |= MCC_SUPPORT_EXPLICIT_LEASE_END;
	snapshot->battery_health_raw = battery_health;
	snapshot->battery_health_mode =
		(battery_health & BATTERY_HEALTH_MASK) >> 4;
	if (snapshot->battery_health_mode > MCC_BATTERY_HEALTH_HEALTHY)
		snapshot->battery_health_mode = MCC_BATTERY_HEALTH_UNKNOWN;
	snapshot->ac_recovery_enabled = !!(custom_command & AC_RECOVERY_BIT);
	snapshot->usb_charger_enabled = !!(logo_mode & USB_CHARGER_BIT);
	snapshot->win_key_locked = !!(win_key_status & WIN_KEY_LOCKED_BIT);
	snapshot->fn_key_enabled = !!(fn_key_control & FN_KEY_ENABLED_BIT);
	snapshot->copilot_key_locked =
		!!(copilot_key_control & COPILOT_KEY_LOCKED_BIT);
	if (logo_control & LOGO_SUPPORT_BIT) {
		snapshot->supported |= MCC_SUPPORT_LID_LOGO;
		snapshot->logo_brightness =
			(logo_control & LOGO_BRIGHTNESS_MASK) >> 5;
		snapshot->logo_red_raw = logo_red;
		snapshot->logo_green_raw = logo_green;
		snapshot->logo_blue_raw = logo_blue;
		snapshot->logo_breathing_color =
			fan_respective & LOGO_BREATHING_MASK;
		if (logo_mode & LOGO_MIX_BIT)
			snapshot->logo_effect = MCC_LOGO_MIX;
		else if (snapshot->logo_breathing_color)
			snapshot->logo_effect = MCC_LOGO_BREATHING;
		else
			snapshot->logo_effect = MCC_LOGO_SINGLE;
	} else {
		snapshot->logo_effect = MCC_LOGO_UNKNOWN;
	}
	if (allow_unsafe_writes && expected_project_id >= 0 &&
	    expected_project_id <= U8_MAX &&
	    snapshot->project_id == expected_project_id)
		snapshot->supported |= MCC_SUPPORT_UNSAFE_WRITES;
	if (enable_igpu_eco_test && !mdev->daily_blocked &&
	    snapshot->project_id == MCC_EXPECTED_PROJECT_ID) {
		u8 igpu_support;

		if (!mcc_igpu_eco_query(mdev, IGPU_ECO_SUPPORT,
					&igpu_support) &&
		    igpu_support == IGPU_ECO_RESULT_OFF)
			snapshot->supported |= MCC_SUPPORT_IGPU_ECO_WRITE;
	}
	return 0;
}

static int mcc_validate_fan(const u8 up[MCC_FAN_POINTS],
			    const u8 down[MCC_FAN_POINTS],
			    const u8 duty[MCC_FAN_POINTS])
{
	int i;

	if (up[0] != 0 || up[MCC_FAN_POINTS - 1] != U8_MAX ||
	    down[MCC_FAN_POINTS - 1] != U8_MAX)
		return -EINVAL;

	for (i = 0; i < MCC_FAN_POINTS; i++) {
		if (duty[i] > 100)
			return -ERANGE;
		if (i && up[i] != U8_MAX && up[i] <= up[i - 1])
			return -EINVAL;
		if (i && down[i] != U8_MAX && down[i] <= down[i - 1])
			return -EINVAL;
		if (i && duty[i] < duty[i - 1])
			return -EINVAL;
	}

	return 0;
}

static int mcc_validate_profile(const struct mcc_custom_profile *profile)
{
	u32 known_flags = MCC_CUSTOM_TCC_ENABLED |
		MCC_CUSTOM_DYNAMIC_BOOST_ENABLED |
		MCC_CUSTOM_FAN_RESPECTIVE |
		MCC_CUSTOM_FAN_SWITCH_ENABLED |
		MCC_CUSTOM_CTGP_CONTROL_ENABLED;
	int ret;

	if (profile->api_version != MCC_API_VERSION)
		return -EPROTO;
	if (profile->flags & ~known_flags)
		return -EINVAL;
	if (memchr_inv(profile->reserved, 0, sizeof(profile->reserved)))
		return -EINVAL;
	if (profile->cpu_spl_w < 10 || profile->cpu_spl_w > 145 ||
	    profile->cpu_sppt_w < 10 || profile->cpu_sppt_w > 145 ||
	    profile->cpu_fppt_w < 10 || profile->cpu_fppt_w > 174)
		return -ERANGE;
	if (profile->cpu_spl_w > profile->cpu_sppt_w ||
	    profile->cpu_sppt_w > profile->cpu_fppt_w)
		return -EINVAL;
	if (profile->cpu_tcc_c < 75 || profile->cpu_tcc_c > 98)
		return -ERANGE;
	if (profile->gpu_ctgp_target_w < GPU_DEFAULT_TGP_W ||
	    profile->gpu_ctgp_target_w > GPU_MAX_CTGP_W)
		return -ERANGE;
	if (profile->gpu_dynamic_boost_w < 5 ||
	    profile->gpu_dynamic_boost_w > 25)
		return -ERANGE;
	if (profile->fan_switch_ms < 100 || profile->fan_switch_ms > 12700 ||
	    profile->fan_switch_ms % 100)
		return -ERANGE;
	if (!profile->cpu_up[1] && !profile->cpu_up[2])
		return -EINVAL;

	ret = mcc_validate_fan(profile->cpu_up, profile->cpu_down,
			       profile->cpu_duty);
	if (ret)
		return ret;
	return mcc_validate_fan(profile->gpu_up, profile->gpu_down,
				profile->gpu_duty);
}

static int mcc_write_fan_table(struct mcc_device *mdev,
			       const struct mcc_custom_profile *profile)
{
	int i;
	int ret;

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_write_verified(mdev, EC_CPU_UP_BASE + i,
					    profile->cpu_up[i + 1]);
		if (ret)
			return ret;
	}
	ret = mcc_ec_write_verified(mdev, EC_CPU_UP_BASE + 15, U8_MAX);
	if (ret)
		return ret;

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_write_verified(mdev, EC_CPU_DOWN_BASE + i,
					    profile->cpu_down[i]);
		if (ret)
			return ret;
	}
	for (i = 0; i < MCC_FAN_POINTS; i++) {
		ret = mcc_ec_write_verified(mdev, EC_CPU_DUTY_BASE + i,
					    profile->cpu_duty[i] * 2);
		if (ret)
			return ret;
	}

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_write_verified(mdev, EC_GPU_UP_BASE + i,
					    profile->gpu_up[i + 1]);
		if (ret)
			return ret;
	}
	ret = mcc_ec_write_verified(mdev, EC_GPU_UP_BASE + 15, U8_MAX);
	if (ret)
		return ret;

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_write_verified(mdev, EC_GPU_DOWN_BASE + i,
					    profile->gpu_down[i]);
		if (ret)
			return ret;
	}
	for (i = 0; i < MCC_FAN_POINTS; i++) {
		ret = mcc_ec_write_verified(mdev, EC_GPU_DUTY_BASE + i,
					    profile->gpu_duty[i] * 2);
		if (ret)
			return ret;
	}

	return 0;
}

static int mcc_verify_fan_table(struct mcc_device *mdev,
				const struct mcc_custom_profile *profile)
{
	u8 actual;
	int i;
	int ret;

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_read(mdev, EC_CPU_UP_BASE + i, &actual);
		if (ret || actual != profile->cpu_up[i + 1])
			return ret ?: -EIO;
		ret = mcc_ec_read(mdev, EC_GPU_UP_BASE + i, &actual);
		if (ret || actual != profile->gpu_up[i + 1])
			return ret ?: -EIO;
	}
	ret = mcc_ec_read(mdev, EC_CPU_UP_BASE + 15, &actual);
	if (ret || actual != U8_MAX)
		return ret ?: -EIO;
	ret = mcc_ec_read(mdev, EC_GPU_UP_BASE + 15, &actual);
	if (ret || actual != U8_MAX)
		return ret ?: -EIO;

	for (i = 0; i < 15; i++) {
		ret = mcc_ec_read(mdev, EC_CPU_DOWN_BASE + i, &actual);
		if (ret || actual != profile->cpu_down[i])
			return ret ?: -EIO;
		ret = mcc_ec_read(mdev, EC_GPU_DOWN_BASE + i, &actual);
		if (ret || actual != profile->gpu_down[i])
			return ret ?: -EIO;
	}
	for (i = 0; i < MCC_FAN_POINTS; i++) {
		ret = mcc_ec_read(mdev, EC_CPU_DUTY_BASE + i, &actual);
		if (ret || actual != profile->cpu_duty[i] * 2)
			return ret ?: -EIO;
		ret = mcc_ec_read(mdev, EC_GPU_DUTY_BASE + i, &actual);
		if (ret || actual != profile->gpu_duty[i] * 2)
			return ret ?: -EIO;
	}

	return 0;
}

/*
 * Custom activation is the only transaction that has a deferred firmware
 * mode transition.  Keep a small, named breadcrumb trail in the kernel log
 * so a failed lease can be matched to the original-EXE activation stages
 * without exposing a generic EC read/write interface.
 */
static void mcc_custom_diag(struct mcc_device *mdev, const char *stage)
{
	u8 gpu_control;
	u8 fan_mode;
	u8 custom_command;
	u8 custom_status;
	u8 custom_mode_gate;
	u8 custom_aml;
	u8 ram_fan_control;
	int ret;

	ret = mcc_ec_read(mdev, EC_GPU_CONTROL, &gpu_control);
	if (ret)
		goto read_failed;
	ret = mcc_ec_read(mdev, EC_FAN_MODE, &fan_mode);
	if (ret)
		goto read_failed;
	ret = mcc_ec_read(mdev, EC_CUSTOM_COMMAND, &custom_command);
	if (ret)
		goto read_failed;
	ret = mcc_ec_read(mdev, EC_CUSTOM_STATUS, &custom_status);
	if (ret)
		goto read_failed;
	ret = mcc_ec_read(mdev, EC_CUSTOM_MODE_GATE, &custom_mode_gate);
	if (ret)
		goto read_failed;
	ret = mcc_custom_flag_query(mdev, &custom_aml);
	if (ret)
		goto read_failed;
	ret = mcc_ec_read(mdev, EC_RAM_FAN_CONTROL, &ram_fan_control);
	if (ret)
		goto read_failed;

	dev_info(&mdev->adev->dev,
		 "custom transaction diagnostic stage=%s fan_mode=%u "
		 "custom_command=%u custom_status=%u custom_gate=%u cstm=%u "
		 "gpu_ctgp_control=%u "
		 "gpu_dynamic_boost_control=%u gpu_dynamic_boost_enabled=%u "
		 "ram_fan_active=%u\n",
		 stage, fan_mode, custom_command, custom_status,
		 custom_mode_gate, custom_aml,
		 !!(gpu_control & GPU_CTGP_CONTROL_BIT),
		 !!(gpu_control & GPU_DB_CONTROL_BIT),
		 !!(gpu_control & GPU_DB_ENABLE_BIT),
		 !!(ram_fan_control & RAM_FAN_CONTROL_BIT));
	return;

read_failed:
	dev_info(&mdev->adev->dev,
		 "custom transaction diagnostic stage=%s read_failed=%d\n",
		 stage, ret);
}

static int mcc_transaction_failure(struct mcc_device *mdev,
				   const struct mcc_raw_state *before, int error)
{
	int ret;

	dev_err(&mdev->adev->dev,
		"transaction failed (%d), restoring pre-write state\n", error);
	ret = mcc_write_raw_state(mdev, before);
	if (ret) {
		dev_crit(&mdev->adev->dev,
			 "rollback failed (%d); firmware state requires inspection\n",
			 ret);
		return -EUCLEAN;
	}
	return error;
}

static int mcc_transaction_write(struct mcc_device *mdev,
				 const struct mcc_raw_state *before,
				 u16 offset, u8 value)
{
	int ret = mcc_ec_write_verified(mdev, offset, value);

	return ret ? mcc_transaction_failure(mdev, before, ret) : 0;
}

static int mcc_wait_mode_state(struct mcc_device *mdev, u8 expected_mode,
			       bool expected_fan_boost)
{
	switch (expected_mode) {
	case MCC_MODE_OFFICE:
		return mcc_wait_mode_bits(mdev, FAN_MODE_STATUS_OFFICE, false,
					  expected_fan_boost);
	case MCC_MODE_BALANCED:
		return mcc_wait_mode_bits(mdev, FAN_MODE_BALANCED, false,
					  expected_fan_boost);
	case MCC_MODE_TURBO:
		return mcc_wait_mode_bits(mdev, FAN_MODE_STATUS_TURBO, false,
					  expected_fan_boost);
	case MCC_MODE_CUSTOM:
		return mcc_wait_mode_bits(mdev, FAN_MODE_BALANCED, true,
					  expected_fan_boost);
	default:
		return -EINVAL;
	}
}

static int mcc_transaction_wait_mode(struct mcc_device *mdev,
				     const struct mcc_raw_state *before,
				     u8 expected_mode,
				     bool expected_fan_boost)
{
	int ret = mcc_wait_mode_state(mdev, expected_mode,
				      expected_fan_boost);

	return ret ? mcc_transaction_failure(mdev, before, ret) : 0;
}

static int mcc_apply_custom_profile(struct mcc_device *mdev,
				    const struct mcc_custom_profile *profile)
{
	struct mcc_raw_state before;
	u8 value;
	int ret;

	ret = mcc_read_raw_state(mdev, &before);
	if (ret)
		return ret;
	ret = mcc_raw_state_fan_command(&before, &value);
	if (ret)
		return ret;

	/*
	 * The same-machine Custom wrapper opens these three controls before it
	 * calls SetUserProfile(3, true, true).  The profile later changes the
	 * Dynamic Boost payload and final enable state; the preamble is still
	 * required to make the EC accept the deferred Custom transition.
	 */
	value = before.gpu_control | GPU_CTGP_CONTROL_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CONTROL, value);
	if (ret)
		return ret;
	value |= GPU_DB_CONTROL_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CONTROL, value);
	if (ret)
		return ret;
	value |= GPU_DB_ENABLE_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CONTROL, value);
	if (ret)
		return ret;
	/*
	 * SetFanMode(3) calls CustomerModeLightOn before writing 0x751/0x726.
	 * Its directly bound SetAPCustomerModeLightOn body performs this masked
	 * 0x727 write; the bit is both the OEM command and GetFanMode state.
	 */
	ret = mcc_transaction_write(mdev, &before, EC_CUSTOM_STATUS,
				    before.custom_status | CUSTOM_STATUS_BIT);
	if (ret)
		return ret;
	mcc_custom_diag(mdev, "pre-profile-gpu-controls");

	value = FAN_MODE_BALANCED | (before.fan_mode & FAN_BOOST_BIT);
	ret = mcc_transaction_write(mdev, &before, EC_FAN_MODE, value);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_CUSTOM_COMMAND,
				    before.custom_command | CUSTOM_COMMAND_BIT);
	if (ret)
		return ret;

	/* Disable table consumption before the non-atomic byte sequence. */
	ret = mcc_transaction_write(mdev, &before, EC_RAM_FAN_CONTROL,
				    before.ram_fan_control & ~RAM_FAN_CONTROL_BIT);
	if (ret)
		return ret;
	ret = mcc_write_fan_table(mdev, profile);
	if (ret)
		return mcc_transaction_failure(mdev, &before, ret);
	ret = mcc_verify_fan_table(mdev, profile);
	if (ret)
		return mcc_transaction_failure(mdev, &before, ret);
	mcc_custom_diag(mdev, "fan-table-committed");

	value = before.fan_respective & ~FAN_RESPECTIVE_BIT;
	if (profile->flags & MCC_CUSTOM_FAN_RESPECTIVE)
		value |= FAN_RESPECTIVE_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_FAN_RESPECTIVE, value);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_RAM_FAN_CONTROL,
				    before.ram_fan_control | RAM_FAN_CONTROL_BIT);
	if (ret)
		return ret;

	ret = mcc_transaction_write(mdev, &before, EC_CPU_SPL,
				    profile->cpu_spl_w);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_CPU_SPPT,
				    profile->cpu_sppt_w);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_CPU_FPPT,
				    profile->cpu_fppt_w);
	if (ret)
		return ret;
	value = profile->flags & MCC_CUSTOM_TCC_ENABLED ?
		profile->cpu_tcc_c | BIT(7) : 0;
	ret = mcc_transaction_write(mdev, &before, EC_CPU_TCC, value);
	if (ret)
		return ret;
	mcc_custom_diag(mdev, "cpu-profile-committed");

	value = before.gpu_control & ~GPU_CTGP_CONTROL_BIT;
	if (profile->flags & MCC_CUSTOM_CTGP_CONTROL_ENABLED)
		value |= GPU_CTGP_CONTROL_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CONTROL, value);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CTGP_DELTA,
				    profile->gpu_ctgp_target_w -
				    GPU_DEFAULT_TGP_W);
	if (ret)
		return ret;
	if (profile->flags & MCC_CUSTOM_DYNAMIC_BOOST_ENABLED) {
		ret = mcc_transaction_write(mdev, &before, EC_GPU_DB_TPP,
					    U8_MAX);
		if (ret)
			return ret;
		ret = mcc_transaction_write(mdev, &before, EC_GPU_DB_MAX,
					    profile->gpu_dynamic_boost_w);
		if (ret)
			return ret;
		value |= GPU_DB_ENABLE_BIT;
	} else {
		ret = mcc_transaction_write(mdev, &before, EC_GPU_DB_TPP, 0);
		if (ret)
			return ret;
		ret = mcc_transaction_write(mdev, &before, EC_GPU_DB_MAX, 0);
		if (ret)
			return ret;
		value &= ~GPU_DB_ENABLE_BIT;
	}
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CONTROL, value);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CONTROL,
				    value | GPU_DB_CONTROL_BIT);
	if (ret)
		return ret;

	value = profile->flags & MCC_CUSTOM_FAN_SWITCH_ENABLED ?
		BIT(7) | (profile->fan_switch_ms / 100) : 0;
	ret = mcc_transaction_write(mdev, &before, EC_FAN_SWITCH, value);
	if (ret)
		return ret;
	mcc_custom_diag(mdev, "gpu-profile-committed");

	/* Re-read the complete OEM GetFanMode tuple after the profile commit. */
	mcc_custom_diag(mdev, "before-authoritative-wait");
	return mcc_transaction_wait_mode(mdev, &before, MCC_MODE_CUSTOM,
					!!(before.fan_mode & FAN_BOOST_BIT));
}

static int mcc_fixed_mode_value(u8 mode, u8 *value)
{
	switch (mode) {
	case MCC_MODE_OFFICE:
		*value = FAN_MODE_OFFICE;
		return 0;
	case MCC_MODE_BALANCED:
		*value = FAN_MODE_BALANCED;
		return 0;
	case MCC_MODE_TURBO:
		*value = FAN_MODE_TURBO;
		return 0;
	default:
		return -EINVAL;
	}
}

static int mcc_apply_fixed_profile_ec(struct mcc_device *mdev, u8 mode)
{
	struct mcc_raw_state before;
	u8 ctgp_target_w;
	u8 mode_value;
	u8 value;
	int ret;

	ret = mcc_fixed_mode_value(mode, &mode_value);
	if (ret)
		return ret;
	ctgp_target_w = mode == MCC_MODE_OFFICE ?
		GPU_DEFAULT_TGP_W : GPU_MAX_CTGP_W;
	ret = mcc_read_raw_state(mdev, &before);
	if (ret)
		return ret;
	ret = mcc_raw_state_fan_command(&before, &value);
	if (ret)
		return ret;

	value = mode_value | (before.fan_mode & FAN_BOOST_BIT);
	ret = mcc_transaction_write(mdev, &before, EC_FAN_MODE, value);
	if (ret)
		return ret;
	/* Fixed SetFanMode branches call CustomerModeLightOff after 0x751. */
	ret = mcc_transaction_write(mdev, &before, EC_CUSTOM_STATUS,
				    before.custom_status & ~CUSTOM_STATUS_BIT);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_CUSTOM_COMMAND,
				    before.custom_command & ~CUSTOM_COMMAND_BIT);
	if (ret)
		return ret;
	ret = mcc_transaction_wait_mode(mdev, &before, mode,
					!!(before.fan_mode & FAN_BOOST_BIT));
	if (ret)
		return ret;

	ret = mcc_transaction_write(mdev, &before, EC_RAM_FAN_CONTROL,
				    before.ram_fan_control & ~RAM_FAN_CONTROL_BIT);
	if (ret)
		return ret;
	ret = mcc_write_fan_table(mdev, &mcc_runtime_fan_profile);
	if (ret)
		return mcc_transaction_failure(mdev, &before, ret);
	ret = mcc_verify_fan_table(mdev, &mcc_runtime_fan_profile);
	if (ret)
		return mcc_transaction_failure(mdev, &before, ret);
	ret = mcc_transaction_write(mdev, &before, EC_FAN_RESPECTIVE,
				    before.fan_respective & ~FAN_RESPECTIVE_BIT);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_RAM_FAN_CONTROL,
				    before.ram_fan_control | RAM_FAN_CONTROL_BIT);
	if (ret)
		return ret;

	ret = mcc_transaction_write(mdev, &before, EC_CPU_SPL, 0);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_CPU_SPPT, 0);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_CPU_FPPT, 0);
	if (ret)
		return ret;
	ret = mcc_transaction_write(mdev, &before, EC_GPU_CTGP_DELTA,
				    ctgp_target_w - GPU_DEFAULT_TGP_W);
	if (ret)
		return ret;

	/* All three verified runtime profiles disable fan switching speed. */
	return mcc_transaction_write(mdev, &before, EC_FAN_SWITCH, 0);
}

static int mcc_start_igpu_eco_test(struct mcc_device *mdev,
				  struct mcc_session *session)
{
	struct mcc_igpu_eco_state state;
	u8 project_id;
	int ret;

	if (mdev->removed)
		return -ENODEV;
	if (mdev->suspended)
		return -EHOSTDOWN;
	if (mdev->daily_blocked)
		return -EUCLEAN;
	if (mdev->owner)
		return -EBUSY;
	ret = mcc_ec_read(mdev, EC_PROJECT_ID, &project_id);
	if (ret)
		return ret;
	if (project_id != MCC_EXPECTED_PROJECT_ID)
		return -EKEYREJECTED;
	ret = mcc_read_igpu_eco_state(mdev, &state);
	if (ret)
		return ret;
	if (!state.supported)
		return -EOPNOTSUPP;
	if (state.dgpu_power_raw != IGPU_ECO_RESULT_ON)
		return -EPROTO;

	/* A failed write/read-back may already have cut power. */
	ret = mcc_set_igpu_eco(mdev, true);
	if (ret && !mcc_set_igpu_eco(mdev, false))
		return ret;
	session->igpu_restore = true;
	session->restore_valid = true;
	session->restore_forced = !!ret;
	session->last_heartbeat = jiffies;
	session->igpu_deadline = jiffies + MCC_IGPU_ECO_TEST_LIMIT;
	mdev->owner = session;
	mod_delayed_work(system_wq, &mdev->lease_work, ret ? 0 : MCC_LEASE_INTERVAL);
	return ret ? -EUCLEAN : 0;
}

static int mcc_mode_from_raw_state(const struct mcc_raw_state *state, u8 *mode)
{
	u8 value = state->fan_mode & FAN_MODE_STATUS_MASK;

	*mode = mcc_decode_mode(state->fan_mode, state->custom_status);
	/* Do not use the OEM's permissive 0x90 -> Balanced fallback for writes. */
	if (!(state->custom_status & CUSTOM_STATUS_BIT) &&
	    value == FAN_MODE_STATUS_MASK)
		return -EPROTO;
	return 0;
}

static int mcc_restore_default_fan(struct mcc_device *mdev)
{
	const struct mcc_custom_profile *profile = &mcc_runtime_fan_profile;
	struct mcc_raw_state before;
	u8 mode;
	int ret;

	ret = mcc_read_raw_state(mdev, &before);
	if (ret)
		return ret;
	ret = mcc_mode_from_raw_state(&before, &mode);
	if (ret)
		return ret;

	/*
	 * Keep the authoritative live-mode decode even though all four installed
	 * runtime tables currently have identical values.  This rejects the
	 * ambiguous 0x90 firmware state instead of silently writing through it.
	 */
	if (mode > MCC_MODE_CUSTOM)
		return -EPROTO;

	ret = mcc_transaction_write(mdev, &before, EC_RAM_FAN_CONTROL,
				    before.ram_fan_control & ~RAM_FAN_CONTROL_BIT);
	if (ret)
		return ret;
	ret = mcc_write_fan_table(mdev, profile);
	if (ret)
		return mcc_transaction_failure(mdev, &before, ret);
	ret = mcc_verify_fan_table(mdev, profile);
	if (ret)
		return mcc_transaction_failure(mdev, &before, ret);
	ret = mcc_transaction_write(mdev, &before, EC_FAN_RESPECTIVE,
				    before.fan_respective & ~FAN_RESPECTIVE_BIT);
	if (ret)
		return ret;
	return mcc_transaction_write(mdev, &before, EC_RAM_FAN_CONTROL,
				     before.ram_fan_control | RAM_FAN_CONTROL_BIT);
}

static int mcc_apply_fan_boost(struct mcc_device *mdev, bool enabled)
{
	struct mcc_raw_state before;
	u8 mode_value;
	u8 mode;
	u8 value;
	int ret;

	ret = mcc_read_raw_state(mdev, &before);
	if (ret)
		return ret;
	ret = mcc_mode_from_raw_state(&before, &mode);
	if (ret)
		return ret;
	if (mode == MCC_MODE_CUSTOM) {
		mode_value = FAN_MODE_BALANCED;
	} else {
		ret = mcc_fixed_mode_value(mode, &mode_value);
		if (ret)
			return ret;
	}

	value = mode_value;
	if (enabled)
		value |= FAN_BOOST_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_FAN_MODE, value);
	if (ret)
		return ret;

	value = before.custom_command & ~CUSTOM_COMMAND_BIT;
	if (mode == MCC_MODE_CUSTOM)
		value |= CUSTOM_COMMAND_BIT;
	ret = mcc_transaction_write(mdev, &before, EC_CUSTOM_COMMAND, value);
	if (ret)
		return ret;
	return mcc_transaction_wait_mode(mdev, &before, mode, enabled);
}

static u8 mcc_logo_color_raw(u8 value)
{
	return min_t(unsigned int, value * 10 / 51, 50);
}

static int mcc_apply_lid_logo(struct mcc_device *mdev,
			      const struct mcc_logo_request *request)
{
	struct mcc_raw_state before;
	u8 value;
	int ret;

	ret = mcc_read_raw_state(mdev, &before);
	if (ret)
		return ret;
	ret = mcc_raw_state_fan_command(&before, &value);
	if (ret)
		return ret;
	if (!(before.logo_control & LOGO_SUPPORT_BIT))
		return -EOPNOTSUPP;

	if (request->enabled) {
		value = before.logo_mode & ~LOGO_MIX_BIT;
		if (request->effect == MCC_LOGO_MIX)
			value |= LOGO_MIX_BIT;
		ret = mcc_transaction_write(mdev, &before, EC_LOGO_MODE,
					    value);
		if (ret)
			return ret;

		value = before.fan_respective & ~LOGO_BREATHING_MASK;
		if (request->effect == MCC_LOGO_BREATHING)
			value |= request->breathing_color;
		ret = mcc_transaction_write(mdev, &before,
					    EC_FAN_RESPECTIVE, value);
		if (ret)
			return ret;

		if (request->effect == MCC_LOGO_SINGLE) {
			ret = mcc_transaction_write(mdev, &before, EC_LOGO_RED,
						    mcc_logo_color_raw(request->red));
			if (ret)
				return ret;
			ret = mcc_transaction_write(mdev, &before, EC_LOGO_GREEN,
						    mcc_logo_color_raw(request->green));
			if (ret)
				return ret;
			ret = mcc_transaction_write(mdev, &before, EC_LOGO_BLUE,
						    mcc_logo_color_raw(request->blue));
			if (ret)
				return ret;
		}

		value = before.logo_control & ~LOGO_BRIGHTNESS_MASK;
		value |= request->brightness << 5;
	} else {
		value = before.logo_control & ~LOGO_BRIGHTNESS_MASK;
	}
	ret = mcc_transaction_write(mdev, &before, EC_LOGO_CONTROL, value);
	if (ret)
		return ret;

	return mcc_transaction_write(mdev, &before, EC_LOGO_APPLY,
				     before.logo_apply | LOGO_APPLY_BIT);
}

#include "mechrevo_daily_performance.h"
#include "mechrevo_daily_controls.h"
#include "mechrevo_kbd_backlight.h"

static int mcc_open(struct inode *inode, struct file *file)
{
	struct miscdevice *miscdev = file->private_data;
	struct mcc_device *mdev = container_of(miscdev, struct mcc_device,
					       miscdev);
	struct mcc_session *session;

	session = kzalloc_obj(*session);
	if (!session)
		return -ENOMEM;

	mutex_lock(&mdev->lock);
	if (mdev->removed) {
		mutex_unlock(&mdev->lock);
		kfree(session);
		return -ENODEV;
	}
	kref_get(&mdev->refcount);
	/*
	 * A detached rollback failure pins the module after its file closes.
	 * VFS already holds the normal fops module reference while ->open runs,
	 * so this is a safe context in which to drop that recovery-only pin.
	 */
	if (mdev->recovery_pin_held && !mdev->owner) {
		mdev->recovery_pin_held = false;
		module_put(THIS_MODULE);
		dev_info(&mdev->adev->dev,
			 "completed rollback recovery pin released\n");
	}
	mutex_unlock(&mdev->lock);

	session->mdev = mdev;
	file->private_data = session;
	return nonseekable_open(inode, file);
}

static int mcc_release(struct inode *inode, struct file *file)
{
	struct mcc_session *session = file->private_data;
	struct mcc_device *mdev = session->mdev;
	bool detached = false;

	mutex_lock(&mdev->lock);
	if (mdev->owner == session) {
		if (session->restore_valid &&
		    mcc_restore_session(mdev, session)) {
			dev_crit(&mdev->adev->dev,
				 "lease release rollback failed; retrying in background\n");
			session->restore_forced = true;
			/*
			 * Keep the module alive after fops drops its open-file ref.
			 * An already-open peer may start another lease after this
			 * detached rollback completes, before a later open can reclaim
			 * the pin.  One recovery reference covers every such serial
			 * retry; never accumulate an uncounted second reference.
			 */
			if (!mdev->recovery_pin_held) {
				__module_get(THIS_MODULE);
				mdev->recovery_pin_held = true;
			}
			session->detached = true;
			detached = true;
			mod_delayed_work(system_wq, &mdev->lease_work, 0);
		} else {
			session->restore_valid = false;
			session->input_restore = false;
			mdev->owner = NULL;
		}
	}
	/* VFS retains the normal fops module reference until ->release returns. */
	if (mdev->recovery_pin_held && !mdev->owner) {
		mdev->recovery_pin_held = false;
		module_put(THIS_MODULE);
		dev_info(&mdev->adev->dev,
			 "completed rollback recovery pin released\n");
	}
	mutex_unlock(&mdev->lock);
	if (!detached)
		mcc_session_release(session);
	return 0;
}

/* Deliberately outside the 1 Hz status path and all write/restore paths.
 * Only ECRR is used. The unverified 0x87f mailbox is not queried here.
 */
static int mcc_read_charge_diagnostics(struct mcc_device *mdev,
				     struct mcc_charge_diagnostics *state)
{
	const struct {
		u16 offset;
		u8 *value;
	} fields[] = {
		{ EC_PROJECT_ID, &state->project_id },
		{ EC_CHARGE_ACTIVATION, &state->activation_raw },
		{ EC_HEALTH_SUPPORT, &state->health_support_raw },
		{ EC_BATTERY_HEALTH, &state->health_raw },
		{ EC_CHARGE_UPPER, &state->upper_raw },
		{ EC_DBD1, &state->lower_raw },
		{ EC_PLATFORM_CODE, &state->platform_raw },
	};
	int i, ret;

	memset(state, 0, sizeof(*state));
	state->api_version = MCC_API_VERSION;
	for (i = 0; i < ARRAY_SIZE(fields); i++) {
		ret = mcc_ec_read(mdev, fields[i].offset, fields[i].value);
		if (ret)
			return ret;
	}
	if (state->project_id != MCC_EXPECTED_PROJECT_ID)
		return -ENODEV;
	for (i = 0; i < ARRAY_SIZE(state->rom_id); i++) {
		ret = mcc_ec_read(mdev, EC_ROM_ID_BASE + i, &state->rom_id[i]);
		if (ret)
			return ret;
	}
	return 0;
}

static long mcc_ioctl(struct file *file, unsigned int command,
		      unsigned long argument)
{
	struct mcc_session *session = file->private_data;
	struct mcc_device *mdev = session->mdev;
	void __user *user_arg = (void __user *)argument;
	struct mcc_fixed_profile_request fixed_request;
	struct mcc_fan_boost_request boost_request;
	struct mcc_logo_request logo_request;
	struct mcc_igpu_eco_state igpu_eco_state;
	struct mcc_igpu_eco_request igpu_eco_request;
	struct mcc_input_key_request input_key_request;
	struct mcc_custom_profile profile;
	struct mcc_snapshot snapshot;
	struct mcc_charge_diagnostics charge_diagnostics;
	struct mcc_raw_state initial;
	enum {
		MCC_WRITE_CHARGE_TARGET,
		MCC_WRITE_CUSTOM,
		MCC_WRITE_FIXED_PROFILE_EC,
		MCC_WRITE_FAN_BOOST,
		MCC_WRITE_LID_LOGO,
		MCC_WRITE_RESTORE_DEFAULT_FAN,
		MCC_WRITE_INPUT_KEY_STATE,
	} operation;
	u32 charge_target = 0;
	bool initial_input_value = false;
	u8 initial_fan_command;
	u8 project_id;
	int ret;

	if (_IOC_TYPE(command) != MCC_IOC_MAGIC)
		return -ENOTTY;

	if (command == MCC_IOC_BATTERY_ECO_OFF || command == MCC_IOC_RELEASE_BATTERY_ECO ||
	    command == MCC_IOC_RESTORE_DAILY_FAN ||
	    command == MCC_IOC_SET_WEBCAM || command == MCC_IOC_SET_DAILY_INPUT ||
	    command == MCC_IOC_SET_DAILY_LOGO ||
	    command == MCC_IOC_SET_DAILY_PERFORMANCE ||
	    command == MCC_IOC_SET_DAILY_POWER ||
	    command == MCC_IOC_MUX_WAKE_DGPU)
		return mcc_daily_ioctl(file, command, user_arg);

	if (command == MCC_IOC_GET_CHARGE_DIAGNOSTICS) {
		mutex_lock(&mdev->lock);
		ret = mdev->removed ? -ENODEV :
			mdev->suspended ? -EHOSTDOWN :
			mcc_read_charge_diagnostics(mdev, &charge_diagnostics);
		mutex_unlock(&mdev->lock);
		if (ret)
			return ret;
		return copy_to_user(user_arg, &charge_diagnostics,
				    sizeof(charge_diagnostics)) ? -EFAULT : 0;
	}
	if (command == MCC_IOC_GET_SNAPSHOT) {
		mutex_lock(&mdev->lock);
		ret = mdev->removed ? -ENODEV :
			mdev->suspended ? -EHOSTDOWN :
			mcc_read_snapshot(mdev, &snapshot);
		mutex_unlock(&mdev->lock);
		if (ret)
			return ret;
		return copy_to_user(user_arg, &snapshot, sizeof(snapshot)) ?
			-EFAULT : 0;
	}
	if (command == MCC_IOC_GET_IGPU_ECO_STATE) {
		mutex_lock(&mdev->lock);
		ret = mdev->removed ? -ENODEV :
			mdev->suspended ? -EHOSTDOWN :
			mcc_read_igpu_eco_state(mdev, &igpu_eco_state);
		mutex_unlock(&mdev->lock);
		if (ret)
			return ret;
		return copy_to_user(user_arg, &igpu_eco_state,
				    sizeof(igpu_eco_state)) ? -EFAULT : 0;
	}
	if (command == MCC_IOC_HEARTBEAT) {
		mutex_lock(&mdev->lock);
		if (mdev->removed) {
			ret = -ENODEV;
		} else if (mdev->suspended) {
			ret = -EHOSTDOWN;
		} else if (mdev->owner != session || !session->restore_valid) {
			ret = -EPERM;
		} else if (session->restore_forced) {
			ret = -EUCLEAN;
		} else {
			session->last_heartbeat = jiffies;
			ret = 0;
		}
		mutex_unlock(&mdev->lock);
		return ret;
	}
	if (command == MCC_IOC_END_LEASE) {
		if (argument)
			return -EINVAL;
		mutex_lock(&mdev->lock);
		if (mdev->removed) {
			ret = -ENODEV;
		} else if (mdev->suspended) {
			ret = -EHOSTDOWN;
		} else if (mdev->owner != session || !session->restore_valid) {
			ret = -EPERM;
		} else {
			ret = mcc_restore_session(mdev, session);
			if (!ret) {
				session->restore_valid = false;
				session->input_restore = false;
				session->igpu_restore = false;
				session->restore_forced = false;
				mdev->owner = NULL;
			} else {
				session->restore_forced = true;
				mod_delayed_work(system_wq, &mdev->lease_work,
						 MCC_LEASE_INTERVAL);
			}
		}
		mutex_unlock(&mdev->lock);
		return ret;
	}

	switch (command) {
	case MCC_IOC_SET_CUSTOM_PROFILE:
		if (copy_from_user(&profile, user_arg, sizeof(profile)))
			return -EFAULT;
		ret = mcc_validate_profile(&profile);
		if (ret)
			return ret;
		operation = MCC_WRITE_CUSTOM;
		break;
	case MCC_IOC_SET_FIXED_PROFILE_EC:
		if (copy_from_user(&fixed_request, user_arg,
				   sizeof(fixed_request)))
			return -EFAULT;
		if (fixed_request.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (memchr_inv(fixed_request.reserved, 0,
			       sizeof(fixed_request.reserved)))
			return -EINVAL;
		if (fixed_request.mode > MCC_MODE_TURBO)
			return -EINVAL;
		operation = MCC_WRITE_FIXED_PROFILE_EC;
		break;
	case MCC_IOC_SET_FAN_BOOST:
		if (copy_from_user(&boost_request, user_arg,
				   sizeof(boost_request)))
			return -EFAULT;
		if (boost_request.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (memchr_inv(boost_request.reserved, 0,
			       sizeof(boost_request.reserved)))
			return -EINVAL;
		if (boost_request.enabled > 1)
			return -EINVAL;
		operation = MCC_WRITE_FAN_BOOST;
		break;
	case MCC_IOC_SET_LID_LOGO:
		if (copy_from_user(&logo_request, user_arg,
				   sizeof(logo_request)))
			return -EFAULT;
		if (logo_request.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (logo_request.reserved || logo_request.enabled > 1 ||
		    logo_request.effect > MCC_LOGO_MIX ||
		    logo_request.brightness > 4 ||
		    logo_request.breathing_color > 7)
			return -EINVAL;
		if (!logo_request.enabled &&
		    (logo_request.effect || logo_request.brightness ||
		     logo_request.breathing_color || logo_request.red ||
		     logo_request.green || logo_request.blue))
			return -EINVAL;
		if (logo_request.enabled) {
			if (logo_request.effect == MCC_LOGO_SINGLE &&
			    (logo_request.breathing_color ||
			     (!logo_request.red && !logo_request.green &&
			      !logo_request.blue)))
				return -EINVAL;
			if (logo_request.effect == MCC_LOGO_BREATHING &&
			    (!logo_request.breathing_color || logo_request.red ||
			     logo_request.green || logo_request.blue))
				return -EINVAL;
			if (logo_request.effect == MCC_LOGO_MIX &&
			    (logo_request.breathing_color || logo_request.red ||
			     logo_request.green || logo_request.blue))
				return -EINVAL;
		}
		operation = MCC_WRITE_LID_LOGO;
		break;
	case MCC_IOC_RESTORE_DEFAULT_FAN:
		if (argument)
			return -EINVAL;
		operation = MCC_WRITE_RESTORE_DEFAULT_FAN;
		break;
	case MCC_IOC_SET_IGPU_ECO:
		if (copy_from_user(&igpu_eco_request, user_arg,
				   sizeof(igpu_eco_request)))
			return -EFAULT;
		if (igpu_eco_request.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (memchr_inv(igpu_eco_request.reserved, 0,
			       sizeof(igpu_eco_request.reserved)) ||
		    igpu_eco_request.target != 1)
			return -EINVAL;
		if (!(file->f_mode & FMODE_WRITE))
			return -EBADF;
		if (!capable(CAP_SYS_ADMIN))
			return -EPERM;
		if (!enable_igpu_eco_test)
			return -EROFS;
		mutex_lock(&mdev->lock);
		ret = mcc_start_igpu_eco_test(mdev, session);
		mutex_unlock(&mdev->lock);
		return ret;
	case MCC_IOC_TRIAL_CHARGE_TARGET:
		if (copy_from_user(&charge_target, user_arg, sizeof(charge_target)))
			return -EFAULT;
		if (charge_target < 40 || charge_target > 99)
			return -EINVAL;
		operation = MCC_WRITE_CHARGE_TARGET;
		break;
	case MCC_IOC_SET_INPUT_KEY_STATE:
		if (copy_from_user(&input_key_request, user_arg,
				   sizeof(input_key_request)))
			return -EFAULT;
		if (input_key_request.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (memchr_inv(input_key_request.reserved, 0,
			       sizeof(input_key_request.reserved)) ||
		    input_key_request.selector > MCC_INPUT_COPILOT_KEY_LOCKED ||
		    input_key_request.value > 1)
			return -EINVAL;
		operation = MCC_WRITE_INPUT_KEY_STATE;
		break;
	default:
		return -ENOTTY;
	}
	if (!(file->f_mode & FMODE_WRITE))
		return -EBADF;
	if (!allow_unsafe_writes)
		return -EROFS;
	if (expected_project_id < 0 || expected_project_id > U8_MAX)
		return -EKEYREJECTED;
	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;

	mutex_lock(&mdev->lock);
	if (mdev->removed) {
		ret = -ENODEV;
		goto unlock;
	}
	if (mdev->suspended) {
		ret = -EHOSTDOWN;
		goto unlock;
	}
	if (mdev->daily_blocked) {
		ret = -EUCLEAN;
		goto unlock;
	}
	ret = mcc_ec_read(mdev, EC_PROJECT_ID, &project_id);
	if (ret)
		goto unlock;
	if (project_id != expected_project_id) {
		ret = -EKEYREJECTED;
		goto unlock;
	}
	if (mdev->owner && mdev->owner != session) {
		ret = -EBUSY;
		goto unlock;
	}
	if (operation == MCC_WRITE_CHARGE_TARGET) {
		u8 raw;

		if (mdev->owner || project_id != MCC_EXPECTED_PROJECT_ID) {
			ret = mdev->owner ? -EBUSY : -EKEYREJECTED;
			goto unlock;
		}
		ret = mcc_ec_read(mdev, EC_CHARGE_UPPER, &raw);
		if (ret)
			goto unlock;
		if ((raw & 0x7f) > 100) {
			ret = -EPROTO;
			goto unlock;
		}
		session->original_charge_target = raw & 0x7f;
		session->charge_restore = true;
		session->restore_valid = true;
		mdev->owner = session;
		ret = mcc_charge_target_write(mdev, raw, charge_target);
		session->restore_forced = !!ret;
		session->last_heartbeat = jiffies;
		mod_delayed_work(system_wq, &mdev->lease_work,
				 ret ? 0 : MCC_LEASE_INTERVAL);
		goto unlock;
	}
	if (session->charge_restore) {
		ret = -EBUSY;
		goto unlock;
	}
	if (session->restore_forced) {
		ret = -EUCLEAN;
		goto unlock;
	}
	if (session->restore_valid &&
	    (session->input_restore !=
	     (operation == MCC_WRITE_INPUT_KEY_STATE))) {
		ret = -EBUSY;
		goto unlock;
	}
	/* One input write per lease keeps the rollback target unambiguous. */
	if (session->restore_valid && session->input_restore) {
		ret = -EBUSY;
		goto unlock;
	}
	if (!session->restore_valid) {
		if (operation == MCC_WRITE_INPUT_KEY_STATE) {
			ret = mcc_read_input_key_state(
				mdev, input_key_request.selector,
				&initial_input_value);
			if (ret)
				goto unlock;
		} else {
			ret = mcc_read_raw_state(mdev, &initial);
			if (ret)
				goto unlock;
		}
		if (operation != MCC_WRITE_INPUT_KEY_STATE) {
			/* Never start a lease whose original mode cannot be reconstructed. */
			ret = mcc_raw_state_fan_command(&initial,
						&initial_fan_command);
			if (ret)
				goto unlock;
		}
	}

	switch (operation) {
	case MCC_WRITE_CUSTOM:
		ret = mcc_apply_custom_profile(mdev, &profile);
		break;
	case MCC_WRITE_FIXED_PROFILE_EC:
		ret = mcc_apply_fixed_profile_ec(mdev, fixed_request.mode);
		break;
	case MCC_WRITE_FAN_BOOST:
		ret = mcc_apply_fan_boost(mdev, boost_request.enabled);
		break;
	case MCC_WRITE_LID_LOGO:
		ret = mcc_apply_lid_logo(mdev, &logo_request);
		break;
	case MCC_WRITE_RESTORE_DEFAULT_FAN:
		ret = mcc_restore_default_fan(mdev);
		break;
	case MCC_WRITE_INPUT_KEY_STATE:
		ret = mcc_set_input_key_state(mdev, input_key_request.selector,
					      input_key_request.value);
		if (ret && mcc_set_input_key_state(
				mdev, input_key_request.selector,
				initial_input_value))
			ret = -EUCLEAN;
		break;
	default:
		ret = -EINVAL;
		break;
	}
	if (ret == -EUCLEAN) {
		if (!session->restore_valid) {
			if (operation == MCC_WRITE_INPUT_KEY_STATE) {
				session->input_restore_selector =
					input_key_request.selector;
				session->input_restore_value = initial_input_value;
				session->input_restore = true;
			} else {
				session->restore = initial;
				session->input_restore = false;
			}
			session->restore_valid = true;
			mdev->owner = session;
		}
		session->restore_forced = true;
	}
	if (!ret && !session->restore_valid) {
		if (operation == MCC_WRITE_INPUT_KEY_STATE) {
			session->input_restore_selector = input_key_request.selector;
			session->input_restore_value = initial_input_value;
			session->input_restore = true;
		} else {
			session->restore = initial;
			session->input_restore = false;
		}
		session->restore_valid = true;
		mdev->owner = session;
	}
	if (ret == -EUCLEAN && session->restore_valid) {
		mod_delayed_work(system_wq, &mdev->lease_work, 0);
	} else if (!ret && session->restore_valid) {
		session->last_heartbeat = jiffies;
		mod_delayed_work(system_wq, &mdev->lease_work,
				 MCC_LEASE_INTERVAL);
	}

unlock:
	mutex_unlock(&mdev->lock);
	return ret;
}

static const struct file_operations mcc_fops = {
	.owner = THIS_MODULE,
	.open = mcc_open,
	.release = mcc_release,
	.unlocked_ioctl = mcc_ioctl,
	.compat_ioctl = compat_ptr_ioctl,
};

static ssize_t writes_enabled_show(struct device *dev,
				   struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u8 project_id;
	bool enabled = false;

	mutex_lock(&mdev->lock);
	if (!mdev->removed && allow_unsafe_writes && expected_project_id >= 0 &&
	    expected_project_id <= U8_MAX &&
	    !mcc_ec_read(mdev, EC_PROJECT_ID, &project_id) &&
	    project_id == expected_project_id)
		enabled = true;
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%u\n", enabled);
}
static DEVICE_ATTR_RO(writes_enabled);

static ssize_t supported_machine_show(struct device *dev,
				      struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "MECHREVO|CANGLONG Series|CANGLONG Series-X6xR55xY|%s\n",
			 dmi_get_system_info(DMI_BIOS_VERSION));
}
static DEVICE_ATTR_RO(supported_machine);

static ssize_t lease_state_show(struct device *dev,
				struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	const char *state = "idle";

	mutex_lock(&mdev->lock);
	if (mdev->owner)
		state = mdev->owner->restore_forced ?
			"rollback-pending" : "active";
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%s\n", state);
}
static DEVICE_ATTR_RO(lease_state);

static ssize_t battery_eco_owned_show(struct device *dev,
                                      struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u\n", READ_ONCE(mdev->battery_eco_owned));
}
static DEVICE_ATTR_RO(battery_eco_owned);

static ssize_t daily_controls_state_show(struct device *dev,
					 struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	const char *state;

	mutex_lock(&mdev->lock);
	state = mdev->daily_blocked ? "blocked-unknown" :
		enable_daily_controls ? "enabled" : "disabled";
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%s\n", state);
}
static DEVICE_ATTR_RO(daily_controls_state);

static ssize_t screen_flip_hotkey_state_show(struct device *dev,
					     struct device_attribute *attr,
					     char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	const char *state;

	mutex_lock(&mdev->lock);
	if (daily_f19 && mdev->screen_flip_ready)
		state = "daily-f19";
	else if ((daily_f19 && !daily_ec_dispatch) || (!daily_f19 && !enable_screen_flip_hotkey))
		state = "disabled";
	else if (mdev->screen_flip_ready)
		state = "active";
	else
		state = "unavailable";
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%s\n", state);
}
static DEVICE_ATTR_RO(screen_flip_hotkey_state);

static ssize_t screen_flip_ap_present_show(struct device *dev,
					   struct device_attribute *attr,
					   char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u8 value;
	int ret;

	mutex_lock(&mdev->lock);
	ret = mdev->removed ? -ENODEV :
		mcc_ec_read(mdev, EC_AP_OEM_BYTE, &value);
	mutex_unlock(&mdev->lock);
	if (ret)
		return ret;
	return sysfs_emit(buf, "%u\n",
			  !!(value & SCREEN_FLIP_AP_PRESENT_BIT));
}
static DEVICE_ATTR_RO(screen_flip_ap_present);

static ssize_t screen_flip_event_count_show(struct device *dev,
					    struct device_attribute *attr,
					    char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u64 count;

	mutex_lock(&mdev->lock);
	count = mdev->screen_flip_event_count;
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%llu\n", count);
}
static DEVICE_ATTR_RO(screen_flip_event_count);

static ssize_t screen_flip_unexpected_count_show(struct device *dev,
						 struct device_attribute *attr,
						 char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u64 count;

	mutex_lock(&mdev->lock);
	count = mdev->screen_flip_unexpected_count;
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%llu\n", count);
}
static DEVICE_ATTR_RO(screen_flip_unexpected_count);

static ssize_t screen_flip_last_payload_show(struct device *dev,
					     struct device_attribute *attr,
					     char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u64 payload;
	bool valid;

	mutex_lock(&mdev->lock);
	payload = mdev->screen_flip_last_payload;
	valid = mdev->screen_flip_last_payload_valid;
	mutex_unlock(&mdev->lock);
	if (!valid)
		return sysfs_emit(buf, "unavailable\n");
	return sysfs_emit(buf, "0x%llx\n", payload);
}
static DEVICE_ATTR_RO(screen_flip_last_payload);

static ssize_t screen_flip_candidate_b0_count_show(struct device *dev,
						   struct device_attribute *attr,
						   char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u64 count;

	mutex_lock(&mdev->lock);
	count = mdev->screen_flip_candidate_b0_count;
	mutex_unlock(&mdev->lock);
	return sysfs_emit(buf, "%llu\n", count);
}
static DEVICE_ATTR_RO(screen_flip_candidate_b0_count);

static ssize_t hotkey_event_log_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	struct mcc_hotkey_trace *trace = &mdev->hotkey_trace;
	u32 index, slot;
	int length;

	mutex_lock(&mdev->lock);
	length = sysfs_emit(buf, "v2 epoch_ns=%llu total=%llu overwritten=%llu unknown=%llu malformed=%llu capacity=%u\n",
		trace->epoch_ns, trace->total, trace->overwritten,
		trace->unknown, trace->malformed, MCC_HOTKEY_TRACE_CAPACITY);
	for (index = 0; index < trace->count; index++) {
		const struct mcc_hotkey_record *record;

		slot = (trace->next + MCC_HOTKEY_TRACE_CAPACITY - trace->count + index) %
			MCC_HOTKEY_TRACE_CAPACITY;
		record = &trace->events[slot];
		length += sysfs_emit_at(buf, length,
			"%llu %llu %u %u %u 0x%016llx %s %s %u %u %u %d\n",
			record->sequence, record->boottime_ns, record->object_type,
			record->buffer_length, record->decoded, record->raw_prefix,
			mcc_hotkey_kind_name(record->kind),
			mcc_hotkey_action_name(record->action), record->active,
			record->before_mode, record->target_mode, record->result);
	}
	mutex_unlock(&mdev->lock);
	return length;
}
static DEVICE_ATTR_RO(hotkey_event_log);

static ssize_t shared_hotkey_state_show(struct device *dev,
				       struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	int length;

	mutex_lock(&mdev->lock);
	length = sysfs_emit(buf, "enabled=%u deadline_ns=%llu gate_restore_error=%d rfkill=%u\n",
		enable_shared_hotkey_dispatch || (daily_f19 && mdev->screen_flip_ready),
		mdev->hotkey_dispatch.deadline_ns,
		mdev->hotkey_dispatch.gate_restore_error,
		daily_f19 && mdev->screen_flip_ready);
	mutex_unlock(&mdev->lock);
	return length;
}
static DEVICE_ATTR_RO(shared_hotkey_state);

/* Only needed to distinguish a bare multimedia F3 from a manual Super+P.
 * Expose the same mode bit as the snapshot, never the last key or matrix.
 */
static ssize_t fn_key_enabled_show(struct device *dev,
				   struct device_attribute *attr, char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	u8 value;
	int ret;

	mutex_lock(&mdev->lock);
	ret = !daily_f19 || mdev->removed || mdev->suspended ? -ENODEV :
		mcc_ec_read(mdev, EC_FN_KEY_CONTROL, &value);
	mutex_unlock(&mdev->lock);
	if (ret)
		return ret;
	return sysfs_emit(buf, "%u\n", !!(value & FN_KEY_ENABLED_BIT));
}
static DEVICE_ATTR_RO(fn_key_enabled);

static ssize_t ec_dispatch_show(struct device *dev, struct device_attribute *attr,
                                char *buf)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	ssize_t ret;

	mutex_lock(&mdev->lock);
	if (!daily_f19 || !mdev->screen_flip_wdev || mdev->suspended || mdev->removed)
		ret = -ENODEV;
	else if (mdev->screen_flip_ready != mdev->screen_flip_ap_owned)
		ret = -EUCLEAN;
	else
		ret = sysfs_emit(buf, "%u\n", mdev->screen_flip_ready);
	mutex_unlock(&mdev->lock);
	return ret;
}

static ssize_t ec_dispatch_store(struct device *dev, struct device_attribute *attr,
                                 const char *buf, size_t count)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	bool enable;
	int ret;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;
	mutex_lock(&mdev->lock);
	if (!daily_f19 || !mdev->screen_flip_wdev || mdev->removed)
		ret = -ENODEV;
	else if (mdev->suspended || mdev->owner || (enable && mdev->daily_blocked))
		ret = -EBUSY;
	else if (enable && !mdev->screen_flip_ready)
		ret = mdev->screen_flip_ap_owned ? -EUCLEAN : mcc_screen_flip_gate_enable(mdev);
	else if (!enable)
		ret = mcc_screen_flip_gate_restore(mdev);
	if (!ret) {
		daily_ec_dispatch = enable;
		mdev->screen_flip_ready = enable;
	}
	mutex_unlock(&mdev->lock);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(ec_dispatch);

static struct attribute *mcc_attributes[] = {
	&dev_attr_writes_enabled.attr,
	&dev_attr_supported_machine.attr,
	&dev_attr_lease_state.attr,
	&dev_attr_battery_eco_owned.attr,
	&dev_attr_daily_controls_state.attr,
	&dev_attr_screen_flip_hotkey_state.attr,
	&dev_attr_screen_flip_ap_present.attr,
	&dev_attr_screen_flip_event_count.attr,
	&dev_attr_screen_flip_unexpected_count.attr,
	&dev_attr_screen_flip_last_payload.attr,
	&dev_attr_screen_flip_candidate_b0_count.attr,
	&dev_attr_hotkey_event_log.attr,
	&dev_attr_shared_hotkey_state.attr,
	&dev_attr_fn_key_enabled.attr,
	&dev_attr_ec_dispatch.attr,
	NULL,
};

static const struct attribute_group mcc_attribute_group = {
	.attrs = mcc_attributes,
};

static int mcc_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct acpi_device *adev = ACPI_COMPANION(dev);
	struct mcc_device *mdev;
	int ret;

	if (!adev)
		return -ENODEV;
	if (!mcc_dmi_matches()) {
		dev_err(dev, "exact DMI/BIOS allowlist mismatch\n");
		return -ENODEV;
	}
	if (!acpi_has_method(adev->handle, "ECRR") ||
	    !acpi_has_method(adev->handle, "ECRW")) {
		dev_err(dev, "required ECRR/ECRW methods are missing\n");
		return -ENODEV;
	}

	mdev = kzalloc_obj(*mdev);
	if (!mdev)
		return -ENOMEM;
	/* Open sessions may outlive removal; release with the last kref. */
	mdev->adev = acpi_dev_get(adev);
	mdev->hotkey_trace.epoch_ns = ktime_get_boottime_ns();
	mutex_init(&mdev->lock);
	kref_init(&mdev->refcount);
	if (ACPI_FAILURE(acpi_get_handle(NULL, "\\_SB.AMW0",
					 &mdev->amw0_handle)) ||
	    !acpi_has_method(mdev->amw0_handle, "WMBC")) {
		dev_err(dev, "required AMW0.WMBC method is missing\n");
		ret = -ENODEV;
		goto free_mdev;
	}
	INIT_DELAYED_WORK(&mdev->lease_work, mcc_lease_work);
	INIT_DELAYED_WORK(&mdev->screen_flip_validation_work,
			  mcc_screen_flip_validation_work);
	mdev->miscdev.minor = MISC_DYNAMIC_MINOR;
	mdev->miscdev.name = "mechrevo-canglong16x";
	mdev->miscdev.fops = &mcc_fops;
	mdev->miscdev.parent = dev;
	mdev->miscdev.mode = 0644;
	platform_set_drvdata(pdev, mdev);

	ret = device_add_group(dev, &mcc_attribute_group);
	if (ret)
		goto free_mdev;
	ret = misc_register(&mdev->miscdev);
	if (ret)
		goto remove_group;
	mutex_lock(&mcc_registry_lock);
	if (mcc_primary_device)
		ret = -EBUSY;
	else
		mcc_primary_device = mdev;
	mutex_unlock(&mcc_registry_lock);
	if (ret)
		goto deregister_misc;

	ret = mcc_kbd_register(mdev, dev);
	if (ret)
		dev_warn(dev, "keyboard backlight bridge unavailable: %d\n", ret);

	if (enable_daily_controls) {
		mdev->battery_hook.name = "Mechrevo MRO57 charge threshold";
		mdev->battery_hook.add_battery = mcc_battery_add;
		mdev->battery_hook.remove_battery = mcc_battery_remove;
		battery_hook_register(&mdev->battery_hook);
	}

	dev_info(dev, "registered read-mostly backend; writes %s\n",
		 allow_unsafe_writes ? "EXPERIMENTALLY ENABLED" : "disabled");
	return 0;

deregister_misc:
	misc_deregister(&mdev->miscdev);
remove_group:
	device_remove_group(dev, &mcc_attribute_group);
free_mdev:
	platform_set_drvdata(pdev, NULL);
	kref_put(&mdev->refcount, mcc_device_release);
	return ret;
}

static void mcc_remove(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct mcc_device *mdev = platform_get_drvdata(pdev);
	struct mcc_session *detached_owner = NULL;
	int screen_flip_ret;

	if (enable_daily_controls)
		battery_hook_unregister(&mdev->battery_hook);
	mutex_lock(&mdev->lock);
	mdev->screen_flip_ready = false;
	mdev->screen_flip_validation_done = true;
	mdev->removed = true;
	mutex_unlock(&mdev->lock);
	mcc_kbd_unregister(mdev);
	cancel_delayed_work_sync(&mdev->screen_flip_validation_work);

	mutex_lock(&mdev->lock);
	screen_flip_ret = mcc_screen_flip_gate_restore(mdev);
	if (mdev->battery_eco_owned && mcc_set_igpu_eco(mdev, false))
		dev_err(dev, "failed to restore battery Eco on removal\n");
	if (mdev->owner && mdev->owner->restore_valid) {
		if (mcc_restore_session(mdev, mdev->owner))
			dev_crit(dev, "driver removal rollback failed\n");
		if (mdev->owner->detached)
			detached_owner = mdev->owner;
		mdev->owner->restore_valid = false;
		mdev->owner->input_restore = false;
		mdev->owner->igpu_restore = false;
		mdev->owner->restore_forced = false;
		mdev->owner = NULL;
	}
	mutex_unlock(&mdev->lock);
	if (screen_flip_ret)
		dev_crit(dev, "driver removal failed to restore AP-present bit: %d\n",
			 screen_flip_ret);
	cancel_delayed_work_sync(&mdev->lease_work);
	if (detached_owner)
		mcc_session_release(detached_owner);
	misc_deregister(&mdev->miscdev);
	device_remove_group(dev, &mcc_attribute_group);
	mutex_lock(&mcc_registry_lock);
	if (mcc_primary_device == mdev)
		mcc_primary_device = NULL;
	mutex_unlock(&mcc_registry_lock);
	platform_set_drvdata(pdev, NULL);
	kref_put(&mdev->refcount, mcc_device_release);
}

static int mcc_suspend(struct device *dev)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	struct mcc_session *detached_owner = NULL;
	int ret;

	mutex_lock(&mdev->lock);
	if (mdev->owner && mdev->owner->restore_valid) {
		if (mcc_restore_session(mdev, mdev->owner)) {
			mdev->owner->restore_forced = true;
			dev_crit(dev,
				 "suspend lease rollback failed; retrying in background\n");
			mod_delayed_work(system_wq, &mdev->lease_work, 0);
			mutex_unlock(&mdev->lock);
			return -EIO;
		}
		if (mdev->owner->detached)
			detached_owner = mdev->owner;
		mdev->owner->restore_valid = false;
		mdev->owner->input_restore = false;
		mdev->owner->restore_forced = false;
		mdev->owner = NULL;
	}
	mdev->screen_flip_ready = false;
	if (screen_flip_validation_seconds ==
	    SCREEN_FLIP_VALIDATION_SECONDS)
		mdev->screen_flip_validation_done = true;
	ret = mcc_screen_flip_gate_restore(mdev);
	if (!ret)
		mdev->suspended = true;
	mutex_unlock(&mdev->lock);
	cancel_delayed_work_sync(&mdev->screen_flip_validation_work);
	cancel_delayed_work_sync(&mdev->lease_work);
	if (detached_owner)
		mcc_session_release(detached_owner);
	return ret;
}

static int mcc_resume(struct device *dev)
{
	struct mcc_device *mdev = dev_get_drvdata(dev);
	int ret = 0;

	mutex_lock(&mdev->lock);
	mdev->suspended = false;
	if (mdev->screen_flip_wdev && (!daily_f19 || daily_ec_dispatch) &&
	    !mdev->screen_flip_validation_done) {
		ret = mcc_screen_flip_gate_enable(mdev);
		mdev->screen_flip_ready = !ret;
	}
	mutex_unlock(&mdev->lock);
	if (ret)
		dev_warn(dev, "screen-flip hotkey resume revalidation failed: %d\n", ret);
	return 0;
}

static const struct acpi_device_id mcc_acpi_ids[] = {
	{ "INOU0000", 0 },
	{ }
};
MODULE_DEVICE_TABLE(acpi, mcc_acpi_ids);

DEFINE_SIMPLE_DEV_PM_OPS(mcc_pm_ops, mcc_suspend, mcc_resume);

static struct platform_driver mcc_platform_driver = {
	.probe = mcc_probe,
	.remove = mcc_remove,
	.driver = {
		.name = MCC_DRIVER_NAME,
		.acpi_match_table = mcc_acpi_ids,
		.pm = pm_sleep_ptr(&mcc_pm_ops),
		.suppress_bind_attrs = true,
	},
};

static const struct wmi_device_id mcc_screen_flip_ids[] = {
	{ MCC_SCREEN_FLIP_GUID, NULL },
	{ }
};
MODULE_DEVICE_TABLE(wmi, mcc_screen_flip_ids);

static struct wmi_driver mcc_screen_flip_driver = {
	.driver = {
		.name = MCC_SCREEN_FLIP_DRIVER_NAME,
		.suppress_bind_attrs = true,
	},
	.id_table = mcc_screen_flip_ids,
	.probe = mcc_screen_flip_probe,
	.remove = mcc_screen_flip_remove,
	.notify = mcc_screen_flip_notify,
};

static int __init mcc_init(void)
{
	int ret;

	/* The explicit validation handler still takes a five-second lease. */
	if (enable_screen_flip_hotkey !=
	    (screen_flip_validation_seconds ==
	     SCREEN_FLIP_VALIDATION_SECONDS))
		return -EINVAL;
	if (enable_igpu_eco_test &&
	    (allow_unsafe_writes || enable_screen_flip_hotkey))
		return -EINVAL;
	if (enable_shared_hotkey_dispatch &&
	    (!enable_screen_flip_hotkey || !screen_flip_as_macro ||
	     !enable_daily_controls || allow_unsafe_writes ||
	     expected_project_id != MCC_EXPECTED_PROJECT_ID))
		return -EINVAL;

	daily_f19 = enable_daily_controls && !enable_screen_flip_hotkey &&
		!allow_unsafe_writes && !enable_igpu_eco_test && expected_project_id == -1;
	ret = platform_driver_register(&mcc_platform_driver);
	if (ret)
		return ret;
	ret = wmi_driver_register(&mcc_screen_flip_driver);
	if (ret) {
		platform_driver_unregister(&mcc_platform_driver);
		return ret;
	}
	return 0;
}

static void __exit mcc_exit(void)
{
	wmi_driver_unregister(&mcc_screen_flip_driver);
	platform_driver_unregister(&mcc_platform_driver);
}

module_init(mcc_init);
module_exit(mcc_exit);

MODULE_AUTHOR("Mechrevo reverse-engineering workspace contributors");
MODULE_DESCRIPTION("Machine-specific Mechrevo Canglong 16X Pro ACPI backend");
MODULE_LICENSE("GPL");
