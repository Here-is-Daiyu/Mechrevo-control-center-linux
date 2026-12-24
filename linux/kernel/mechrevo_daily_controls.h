/* SPDX-License-Identifier: GPL-2.0 */
/* Included after the transport and existing named input/Logo helpers.
 * Only this bounded transaction may restore its own fields on failure.
 * Successful settings never acquire a session owner or a timeout worker.
 */

static int mcc_validate_daily_logo(const struct mcc_daily_logo_request *request)
{
	const struct mcc_logo_request *r = &request->target;

	if (r->api_version != MCC_API_VERSION)
		return -EPROTO;
	if (r->reserved || memchr_inv(request->reserved, 0,
				     sizeof(request->reserved)) ||
	    r->enabled > 1 || r->effect > MCC_LOGO_MIX ||
	    r->brightness > 4 || r->breathing_color > 7 ||
	    request->expected_effect > MCC_LOGO_MIX ||
	    request->expected_brightness > 4 ||
	    request->expected_breathing_color > 7)
		return -EINVAL;
	if (!r->enabled)
		return (r->effect || r->brightness || r->breathing_color ||
			r->red || r->green || r->blue) ? -EINVAL : 0;
	if (!r->brightness)
		return -EINVAL;
	switch (r->effect) {
	case MCC_LOGO_SINGLE:
		return (r->breathing_color ||
			!(mcc_logo_color_raw(r->red) |
			  mcc_logo_color_raw(r->green) |
			  mcc_logo_color_raw(r->blue))) ? -EINVAL : 0;
	case MCC_LOGO_BREATHING:
		return (!r->breathing_color || r->red || r->green || r->blue) ?
			-EINVAL : 0;
	case MCC_LOGO_MIX:
		return (r->breathing_color || r->red || r->green || r->blue) ?
			-EINVAL : 0;
	default:
		return -EINVAL;
	}
}

static int mcc_daily_input(struct mcc_device *mdev,
			   const struct mcc_daily_input_request *request)
{
	bool before, current_value;
	int ret;

	ret = mcc_read_input_key_state(mdev, request->selector, &before);
	if (ret)
		return ret;
	if (before != request->expected)
		return -EAGAIN;
	if (before == request->value)
		return 0;
	ret = mcc_set_input_key_state(mdev, request->selector, request->value);
	if (!ret)
		return 0;
	/* No delayed rollback: a future physical-key change must remain intact. */
	if (mcc_read_input_key_state(mdev, request->selector, &current_value) ||
	    (current_value != before &&
	     mcc_set_input_key_state(mdev, request->selector, before))) {
		mdev->daily_blocked = true;
		return -EUCLEAN;
	}
	return ret;
}

static int mcc_daily_power(struct mcc_device *mdev,
			   const struct mcc_daily_power_request *request)
{
	u16 offset = request->selector == MCC_DAILY_POWER_USB_CHARGER ?
		     EC_LOGO_MODE : EC_CUSTOM_COMMAND;
	u8 mask = request->selector == MCC_DAILY_POWER_USB_CHARGER ?
		  USB_CHARGER_BIT : AC_RECOVERY_BIT;
	u8 before, current_value, target = request->value ? mask : 0;
	int ret;

	ret = mcc_ec_read(mdev, offset, &current_value);
	if (ret)
		return ret;
	before = current_value & mask;
	if (!!before != request->expected)
		return -EAGAIN;
	if (before == target)
		return 0;
	/* 0x767 bit0 is a one-shot Win trigger, not a persistent state.
	 * Refuse an in-flight trigger instead of replaying it in a byte write.
	 */
	if (offset == EC_LOGO_MODE && (current_value & WIN_KEY_TRIGGER_BIT))
		return -EBUSY;
	ret = mcc_ec_write_verified(mdev, offset,
				    (current_value & ~mask) | target);
	if (!ret)
		return 0;
	/* A failed transport can still have committed the bit. Restore only
	 * this setting using a fresh shared byte, with no delayed replay.
	 */
	if (mcc_ec_read(mdev, offset, &current_value))
		goto unknown;
	if ((current_value & mask) == before)
		return ret;
	if (offset == EC_LOGO_MODE && (current_value & WIN_KEY_TRIGGER_BIT))
		goto unknown;
	if (mcc_ec_write_verified(mdev, offset,
				 (current_value & ~mask) | before))
		goto unknown;
	return ret;
unknown:
	mdev->daily_blocked = true;
	return -EUCLEAN;
}

struct mcc_daily_logo_field {
	u16 offset;
	u8 mask;
	u8 before;
	u8 target;
};

static int mcc_daily_logo(struct mcc_device *mdev,
			  const struct mcc_daily_logo_request *request)
{
	const struct mcc_logo_request *r = &request->target;
	struct mcc_daily_logo_field fields[] = {
		{ EC_LOGO_MODE, LOGO_MIX_BIT, 0, 0 },
		{ EC_FAN_RESPECTIVE, LOGO_BREATHING_MASK, 0, 0 },
		{ EC_LOGO_RED, U8_MAX, 0, 0 },
		{ EC_LOGO_GREEN, U8_MAX, 0, 0 },
		{ EC_LOGO_BLUE, U8_MAX, 0, 0 },
		{ EC_LOGO_CONTROL, LOGO_BRIGHTNESS_MASK, 0, 0 },
		{ EC_LOGO_APPLY, LOGO_APPLY_BIT, 0, LOGO_APPLY_BIT },
	};
	u8 effect, current_value;
	int i, ret, last = -1;
	bool restore_failed = false;

	/* Capture only Logo fields; never read/restore a fan or power profile. */
	for (i = 0; i < ARRAY_SIZE(fields); i++) {
		ret = mcc_ec_read(mdev, fields[i].offset, &fields[i].before);
		if (ret)
			return ret;
	}
	if (!(fields[5].before & LOGO_SUPPORT_BIT))
		return -EOPNOTSUPP;
	effect = fields[0].before & LOGO_MIX_BIT ? MCC_LOGO_MIX :
		 fields[1].before & LOGO_BREATHING_MASK ? MCC_LOGO_BREATHING :
		 MCC_LOGO_SINGLE;
	if (effect != request->expected_effect ||
	    (fields[5].before & LOGO_BRIGHTNESS_MASK) >> 5 !=
		request->expected_brightness ||
	    fields[2].before != request->expected_red_raw ||
	    fields[3].before != request->expected_green_raw ||
	    fields[4].before != request->expected_blue_raw ||
	    (fields[1].before & LOGO_BREATHING_MASK) !=
		request->expected_breathing_color)
		return -EAGAIN;

	fields[0].target = r->effect == MCC_LOGO_MIX ? LOGO_MIX_BIT : 0;
	fields[1].target = r->effect == MCC_LOGO_BREATHING ?
			   r->breathing_color : 0;
	fields[2].target = mcc_logo_color_raw(r->red);
	fields[3].target = mcc_logo_color_raw(r->green);
	fields[4].target = mcc_logo_color_raw(r->blue);
	fields[5].target = r->enabled ? r->brightness << 5 : 0;
	if (r->enabled && (fields[0].before & WIN_KEY_TRIGGER_BIT) &&
	    ((fields[0].before ^ fields[0].target) & LOGO_MIX_BIT))
		return -EBUSY;
	/* Off preserves effect/RGB. Breathing/Mix preserve unused RGB bytes. */
	if (!r->enabled) {
		fields[0].mask = 0;
		fields[1].mask = 0;
	}
	if (!r->enabled || r->effect != MCC_LOGO_SINGLE)
		for (i = 2; i <= 4; i++)
			fields[i].mask = 0;
	/* A same-value reapply needs only the request. Avoid replaying other
	 * triggers in shared registers when their Logo bits are unchanged.
	 */
	for (i = 0; i < ARRAY_SIZE(fields); i++) {
		if (fields[i].offset != EC_LOGO_APPLY &&
		    !((fields[i].before ^ fields[i].target) & fields[i].mask))
			continue;
		last = i; /* A transport error may occur after the EC accepted a write. */
		ret = mcc_ec_update_bits_verified(mdev, fields[i].offset,
					 fields[i].mask, fields[i].target);
		if (ret)
			goto rollback;
	}
	/* Verify persistent data again. The EC may already have cleared APPLY. */
	for (i = 0; i < ARRAY_SIZE(fields); i++) {
		if (!fields[i].mask || fields[i].offset == EC_LOGO_APPLY)
			continue;
		ret = mcc_ec_read(mdev, fields[i].offset, &current_value);
		if (!ret && (current_value & fields[i].mask) !=
			    (fields[i].target & fields[i].mask))
			ret = -EIO;
		if (ret)
			goto rollback;
	}
	return 0;

rollback:
	/* Preserve unrelated Win/USB/mode/fan bits using a fresh masked RMW.
	 * Never replace a field that has already changed to an unrelated value.
	 * Restore data before re-applying, not in reverse strobe order.
	 */
	for (i = 0; i <= last; i++) {
		if (!fields[i].mask || fields[i].offset == EC_LOGO_APPLY)
			continue;
		if (mcc_ec_read(mdev, fields[i].offset, &current_value)) {
			restore_failed = true;
			continue;
		}
		current_value &= fields[i].mask;
		if (current_value == (fields[i].before & fields[i].mask))
			continue;
		if (current_value != (fields[i].target & fields[i].mask) ||
		    mcc_ec_update_bits_verified(mdev, fields[i].offset,
					fields[i].mask, fields[i].before))
			restore_failed = true;
	}
	if (mcc_ec_update_bits_verified(mdev, EC_LOGO_APPLY,
					 LOGO_APPLY_BIT, LOGO_APPLY_BIT))
		restore_failed = true;
	if (restore_failed) {
		mdev->daily_blocked = true;
		return -EUCLEAN;
	}
	return ret;
}

static int mcc_mux_wake_dgpu(struct mcc_device *mdev,
			      const struct mcc_mux_wake_request *request)
{
	struct mcc_igpu_eco_state state;
	int ret;

	ret = mcc_read_igpu_eco_state(mdev, &state);
	if (ret)
		return ret;
	if (!state.supported)
		return -EOPNOTSUPP;
	if (state.dgpu_power_raw != request->expected_power_raw)
		return -EAGAIN;
	/* Align with open-revo's notify_wmi_igpu_mode(false), even if already
	 * on. Never restore an off state on close, timeout or uncertain failure.
	 */
	ret = mcc_set_igpu_eco(mdev, false);
	if (ret) {
		mdev->daily_blocked = true;
		return -EUCLEAN;
	}
	return 0;
}

static int mcc_battery_eco(struct mcc_device *mdev, bool disable_gpu)
{
	struct mcc_igpu_eco_state state;
	u8 display_signal;
	int ret;

	if (!disable_gpu) {
		if (!mdev->battery_eco_owned)
			return 0;
		ret = mcc_set_igpu_eco(mdev, false);
		if (!ret)
			WRITE_ONCE(mdev->battery_eco_owned, false);
		return ret;
	}
	if (mdev->battery_eco_owned)
		return 0;
	ret = mcc_read_igpu_eco_state(mdev, &state);
	if (ret)
		return ret;
	if (!state.supported || state.dgpu_power_raw != IGPU_ECO_RESULT_ON)
		return -EAGAIN;
	if (power_supply_is_system_supplied() != 0)
		return -EAGAIN;
	/* OEM GetMonitorSignalfromEC checks WHMS before entering iGPU-only. */
	ret = mcc_ec_read(mdev, EC_FAN_RESPECTIVE, &display_signal);
	if (ret)
		return ret;
	if (display_signal & BIT(5))
		return -EBUSY;
	/* A failed request can still have ejected the device. */
	WRITE_ONCE(mdev->battery_eco_owned, true);
	ret = mcc_set_igpu_eco(mdev, true);
	if (ret && !mcc_set_igpu_eco(mdev, false))
		WRITE_ONCE(mdev->battery_eco_owned, false);
	return ret;
}

/* Bit 4 is a one-shot toggle. Never replay it on a lost acknowledgement. */
static int mcc_set_webcam(struct mcc_device *mdev,
                          const struct mcc_daily_input_request *request)
{
	u8 state;
	int ret, i;

	ret = mcc_ec_read(mdev, EC_CUSTOM_STATUS, &state);
	if (ret || state == 0xff)
		return ret ?: -EIO;
	if (state & BIT(4))
		return -EBUSY;
	if (((state & BIT(3)) == 0) != request->expected)
		return -EAGAIN;
	if (request->expected == request->value)
		return 0;
	if (ktime_before(ktime_get_boottime(), mdev->webcam_next_trigger))
		return -EBUSY;
	mdev->webcam_next_trigger = ktime_add_ms(ktime_get_boottime(), 15000);
	ret = mcc_ec_write(mdev, EC_CUSTOM_STATUS, state | BIT(4));
	if (ret)
		return -EUCLEAN;
	for (i = 0; i < 20; i++) {
		msleep(50);
		ret = mcc_ec_read(mdev, EC_CUSTOM_STATUS, &state);
		if (ret || state == 0xff)
			return -EUCLEAN;
		if (!(state & BIT(4)) && ((state & BIT(3)) == 0) == request->value) {
			mdev->webcam_next_trigger = ktime_add_ms(ktime_get_boottime(), 15000);
			return 0;
		}
	}
	return -EUCLEAN;
}

static long mcc_daily_ioctl(struct file *file, unsigned int command,
			    void __user *user_arg)
{
	struct mcc_session *session = file->private_data;
	struct mcc_device *mdev = session->mdev;
	struct mcc_daily_input_request input;
	struct mcc_daily_logo_request logo;
	struct mcc_daily_performance_request performance;
	struct mcc_daily_power_request power;
	struct mcc_mux_wake_request mux_wake;
	u8 project_id;
	int ret;

	if (command == MCC_IOC_RESTORE_DAILY_FAN || command == MCC_IOC_BATTERY_ECO_OFF ||
	    command == MCC_IOC_RELEASE_BATTERY_ECO) {
		if (user_arg)
			return -EINVAL;
	} else if (command == MCC_IOC_SET_DAILY_INPUT || command == MCC_IOC_SET_WEBCAM) {
		if (copy_from_user(&input, user_arg, sizeof(input)))
			return -EFAULT;
		if (input.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (input.selector > MCC_INPUT_FN_KEY_ENABLED || input.expected > 1 ||
		    input.value > 1 || input.reserved ||
		    (command == MCC_IOC_SET_WEBCAM && input.selector))
			return -EINVAL;
	} else if (command == MCC_IOC_SET_DAILY_PERFORMANCE) {
		if (copy_from_user(&performance, user_arg, sizeof(performance)))
			return -EFAULT;
		if (performance.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (performance.selector > 1 || performance.expected_mode > MCC_MODE_CUSTOM ||
		    performance.expected_fan_boost > 1 ||
		    performance.value > (performance.selector ? 1 : MCC_MODE_TURBO))
			return -EINVAL;
	} else if (command == MCC_IOC_SET_DAILY_POWER) {
		if (copy_from_user(&power, user_arg, sizeof(power)))
			return -EFAULT;
		if (power.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (power.selector > MCC_DAILY_POWER_AC_RECOVERY ||
		    power.expected > 1 || power.value > 1 || power.reserved)
			return -EINVAL;
	} else if (command == MCC_IOC_MUX_WAKE_DGPU) {
		if (copy_from_user(&mux_wake, user_arg, sizeof(mux_wake)))
			return -EFAULT;
		if (mux_wake.api_version != MCC_API_VERSION)
			return -EPROTO;
		if (memchr_inv(mux_wake.reserved, 0, sizeof(mux_wake.reserved)) ||
		    (mux_wake.expected_power_raw != 0x55 &&
		     mux_wake.expected_power_raw != 0xaa))
			return -EINVAL;
	} else {
		if (copy_from_user(&logo, user_arg, sizeof(logo)))
			return -EFAULT;
		ret = mcc_validate_daily_logo(&logo);
		if (ret)
			return ret;
	}
	if (!(file->f_mode & FMODE_WRITE))
		return -EBADF;
	if (!enable_daily_controls)
		return -EROFS;
	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	/* The shared diagnostic owns its complete module lifetime. External
	 * writers must not turn read-only observation into another transaction.
	 */
	if (enable_shared_hotkey_dispatch)
		return -EBUSY;
	mutex_lock(&mdev->lock);
	if (mdev->removed)
		ret = -ENODEV;
	else if (mdev->suspended)
		ret = -EHOSTDOWN;
	else if (mdev->daily_blocked && command != MCC_IOC_RELEASE_BATTERY_ECO)
		ret = -EUCLEAN;
	else if (mdev->owner)
		ret = -EBUSY;
	else {
		ret = mcc_ec_read(mdev, EC_PROJECT_ID, &project_id);
		if (!ret && project_id != MCC_EXPECTED_PROJECT_ID)
			ret = -EKEYREJECTED;
		if (!ret) {
			if (command == MCC_IOC_BATTERY_ECO_OFF || command == MCC_IOC_RELEASE_BATTERY_ECO)
				ret = mcc_battery_eco(mdev, command == MCC_IOC_BATTERY_ECO_OFF);
			else if (command == MCC_IOC_RESTORE_DAILY_FAN) {
				ret = mcc_restore_default_fan(mdev);
				if (ret == -EUCLEAN)
					mdev->daily_blocked = true;
			} else if (command == MCC_IOC_SET_WEBCAM)
				ret = mcc_set_webcam(mdev, &input);
			else if (command == MCC_IOC_SET_DAILY_INPUT)
				ret = mcc_daily_input(mdev, &input);
			else if (command == MCC_IOC_SET_DAILY_PERFORMANCE)
				ret = mcc_daily_performance(mdev, &performance);
			else if (command == MCC_IOC_SET_DAILY_POWER)
				ret = mcc_daily_power(mdev, &power);
			else if (command == MCC_IOC_MUX_WAKE_DGPU)
				ret = mcc_mux_wake_dgpu(mdev, &mux_wake);
			else
				ret = mcc_daily_logo(mdev, &logo);
		}
	}
	mutex_unlock(&mdev->lock);
	return ret;
}
