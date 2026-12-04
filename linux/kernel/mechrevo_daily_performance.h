/* SPDX-License-Identifier: GPL-2.0 */
/* Committed performance settings. Only touched fields can be restored, and
 * only while the observed mode still belongs to this bounded transaction.
 * No lease, delayed restore, UEFI, AML setter or GPU driver operation.
 */
struct mcc_daily_perf_field {
	u16 offset;
	u8 mask, before, target, last;
	bool attempted;
};

#define MCC_DAILY_PERF_FIELDS 104

static int mcc_daily_perf_state(struct mcc_device *mdev, u8 *mode, bool *boost)
{
	u8 fan, custom;
	int ret;

	ret = mcc_ec_read(mdev, EC_FAN_MODE, &fan);
	if (ret)
		return ret;
	ret = mcc_ec_read(mdev, EC_CUSTOM_STATUS, &custom);
	if (ret)
		return ret;
	/* Snapshot decoding keeps the OEM's permissive Balanced fallback for
	 * 0x90, but a write must reject that ambiguous firmware state.
	 */
	if (!(custom & CUSTOM_STATUS_BIT) &&
	    (fan & FAN_MODE_STATUS_MASK) == FAN_MODE_STATUS_MASK)
		return -EPROTO;
	*mode = mcc_decode_mode(fan, custom);
	*boost = !!(fan & FAN_BOOST_BIT);
	return *mode <= MCC_MODE_CUSTOM ? 0 : -EPROTO;
}

static int mcc_daily_perf_write(struct mcc_device *mdev,
			       struct mcc_daily_perf_field *field, u8 value)
{
	field->last = value;
	field->attempted = true; /* transport can fail after the EC accepted it */
	return mcc_ec_update_bits_verified(mdev, field->offset, field->mask, value);
}

static int mcc_daily_perf_owned(struct mcc_device *mdev, u8 mode, bool boost)
{
	u8 current_mode;
	bool current_boost;
	int ret = mcc_daily_perf_state(mdev, &current_mode, &current_boost);

	if (ret)
		return ret;
	return current_mode == mode && current_boost == boost ? 0 : -EAGAIN;
}

static int mcc_daily_perf_owns_command(struct mcc_device *mdev,
				      const struct mcc_daily_perf_field *field)
{
	u8 value;
	int ret = mcc_ec_read(mdev, EC_FAN_MODE, &value);

	if (ret)
		return ret;
	return (value ^ field->last) & (FAN_MODE_STATUS_MASK | FAN_BOOST_BIT) ?
		-EAGAIN : 0;
}

static int mcc_daily_perf_restore_field(struct mcc_device *mdev,
				       struct mcc_daily_perf_field *field)
{
	u8 current_value, mask = field->mask;
	int ret;

	if (!field->attempted)
		return 0;
	/* Firmware independently owns auxiliary bit5 of the mode byte. */
	if (field->offset == EC_FAN_MODE)
		mask &= ~FAN_MODE_PHYSICAL_KEY_AUX_BIT;
	ret = mcc_ec_read(mdev, field->offset, &current_value);
	if (ret)
		return ret;
	if (!((current_value ^ field->before) & mask))
		return 0;
	if ((current_value ^ field->last) & mask)
		return -EAGAIN;
	return mcc_ec_update_bits_verified(mdev, field->offset,
					 field->mask, field->before);
}

static int mcc_daily_performance(struct mcc_device *mdev,
			 const struct mcc_daily_performance_request *request)
{
	struct mcc_daily_perf_field fields[MCC_DAILY_PERF_FIELDS] = {
		{ .offset = EC_FAN_MODE, .mask = FAN_MODE_STATUS_MASK |
		  FAN_MODE_PHYSICAL_KEY_AUX_BIT | FAN_BOOST_BIT },
		{ .offset = EC_CUSTOM_STATUS, .mask = CUSTOM_STATUS_BIT },
		{ .offset = EC_CUSTOM_COMMAND, .mask = CUSTOM_COMMAND_BIT },
		{ .offset = EC_RAM_FAN_CONTROL, .mask = RAM_FAN_CONTROL_BIT,
		  .target = RAM_FAN_CONTROL_BIT },
		{ .offset = EC_FAN_RESPECTIVE, .mask = FAN_RESPECTIVE_BIT },
		{ .offset = EC_CPU_SPL, .mask = U8_MAX },
		{ .offset = EC_CPU_SPPT, .mask = U8_MAX },
		{ .offset = EC_CPU_FPPT, .mask = U8_MAX },
		{ .offset = EC_GPU_CTGP_DELTA, .mask = U8_MAX },
		{ .offset = EC_FAN_SWITCH, .mask = U8_MAX },
	};
	const struct mcc_custom_profile *profile = &mcc_runtime_fan_profile;
	u8 before_mode, target_mode, command, current_value;
	bool before_boost, target_boost, restore_failed = false;
	int i, count = 10, ret;

	ret = mcc_daily_perf_state(mdev, &before_mode, &before_boost);
	if (ret)
		return ret;
	if (before_mode != request->expected_mode ||
	    before_boost != request->expected_fan_boost)
		return -EAGAIN;
	target_mode = request->selector ? before_mode : request->value;
	target_boost = request->selector ? request->value : false;
	ret = mcc_fixed_mode_value(target_mode == MCC_MODE_CUSTOM ?
				   MCC_MODE_BALANCED : target_mode, &command);
	if (ret)
		return ret;
	fields[0].target = command | (target_boost ? FAN_BOOST_BIT : 0);
	fields[1].target = target_mode == MCC_MODE_CUSTOM ? CUSTOM_STATUS_BIT : 0;
	fields[2].target = target_mode == MCC_MODE_CUSTOM ? CUSTOM_COMMAND_BIT : 0;
	fields[8].target = target_mode == MCC_MODE_OFFICE ? 0 :
			   GPU_MAX_CTGP_W - GPU_DEFAULT_TGP_W;
	/* Fan Boost changes only the mode command and Custom command bit. */
	if (!request->selector) {
#define MCC_DAILY_TABLE(base, encoded, length) do { \
	for (i = 0; i < (length); i++) { \
		fields[count].offset = (base) + i; \
		fields[count].mask = U8_MAX; \
		fields[count++].target = (encoded); \
	} \
} while (0)
		MCC_DAILY_TABLE(EC_CPU_UP_BASE, i + 1 < MCC_FAN_POINTS ? profile->cpu_up[i + 1] : U8_MAX, MCC_FAN_POINTS);
		MCC_DAILY_TABLE(EC_CPU_DOWN_BASE, profile->cpu_down[i], 15);
		MCC_DAILY_TABLE(EC_CPU_DUTY_BASE, 2 * profile->cpu_duty[i], MCC_FAN_POINTS);
		MCC_DAILY_TABLE(EC_GPU_UP_BASE, i + 1 < MCC_FAN_POINTS ? profile->gpu_up[i + 1] : U8_MAX, MCC_FAN_POINTS);
		MCC_DAILY_TABLE(EC_GPU_DOWN_BASE, profile->gpu_down[i], 15);
		MCC_DAILY_TABLE(EC_GPU_DUTY_BASE, 2 * profile->gpu_duty[i], MCC_FAN_POINTS);
#undef MCC_DAILY_TABLE
	}
	for (i = 0; i < count; i++) {
		/* No unrelated profile reads are necessary for the boost switch. */
		if (request->selector && i != 0 && i != 2)
			continue;
		ret = mcc_ec_read(mdev, fields[i].offset, &fields[i].before);
		if (ret)
			return ret;
	}
	/* Reconstruct a command, never replay the observed firmware auxiliary bit. */
	ret = mcc_fixed_mode_value(before_mode == MCC_MODE_CUSTOM ?
				   MCC_MODE_BALANCED : before_mode, &command);
	if (ret)
		return ret;
	fields[0].before = command | (before_boost ? FAN_BOOST_BIT : 0);
	ret = mcc_daily_perf_owned(mdev, before_mode, before_boost);
	if (ret)
		return ret;
	ret = mcc_daily_perf_write(mdev, &fields[0], fields[0].target);
	if (ret)
		goto rollback;
	if (!request->selector) {
		ret = mcc_daily_perf_owns_command(mdev, &fields[0]);
		if (ret)
			goto rollback;
		ret = mcc_daily_perf_write(mdev, &fields[1], fields[1].target);
		if (ret)
			goto rollback;
	}
	ret = mcc_daily_perf_owns_command(mdev, &fields[0]);
	if (!ret)
		ret = mcc_daily_perf_write(mdev, &fields[2], fields[2].target);
	if (ret)
		goto rollback;
	ret = mcc_wait_mode_state(mdev, target_mode, target_boost);
	if (ret)
		goto rollback;
	if (!request->selector) {
		ret = mcc_daily_perf_owned(mdev, target_mode, target_boost);
		if (!ret)
			ret = mcc_daily_perf_write(mdev, &fields[3], 0);
		if (ret)
			goto rollback;
		/* Install the same-machine captured table while RAM output is off. */
		for (i = 10; i < count; i++) {
			ret = mcc_daily_perf_owned(mdev, target_mode, target_boost);
			if (!ret)
				ret = mcc_daily_perf_write(mdev, &fields[i], fields[i].target);
			if (ret)
				goto rollback;
		}
		/* Validate the entire table before enabling its RAM consumer. */
		for (i = 10; i < count; i++) {
			ret = mcc_ec_read(mdev, fields[i].offset, &current_value);
			if (!ret && current_value != fields[i].target)
				ret = -EIO;
			if (ret)
				goto rollback;
		}
		ret = mcc_daily_perf_owned(mdev, target_mode, target_boost);
		if (!ret)
			ret = mcc_daily_perf_write(mdev, &fields[4], fields[4].target);
		if (ret)
			goto rollback;
		ret = mcc_daily_perf_owned(mdev, target_mode, target_boost);
		if (!ret)
			ret = mcc_daily_perf_write(mdev, &fields[3], fields[3].target);
		if (ret)
			goto rollback;
		for (i = 5; i < 10; i++) {
			ret = mcc_daily_perf_owned(mdev, target_mode, target_boost);
			if (!ret)
				ret = mcc_daily_perf_write(mdev, &fields[i], fields[i].target);
			if (ret)
				goto rollback;
		}
	}
	for (i = 1; i < count; i++) {
		if (!fields[i].attempted)
			continue;
		ret = mcc_ec_read(mdev, fields[i].offset, &current_value);
		if (!ret && ((current_value ^ fields[i].target) & fields[i].mask))
			ret = -EIO;
		if (ret)
			goto rollback;
	}
	ret = mcc_daily_perf_owned(mdev, target_mode, target_boost);
	if (!ret)
		return 0;

rollback:
	/* A later physical mode must not be overwritten by an old profile. */
	if (mcc_daily_perf_owns_command(mdev, &fields[0])) {
		/* The first write can fail before changing any hardware. */
		if (!fields[1].attempted && !fields[2].attempted &&
		    !mcc_daily_perf_owned(mdev, before_mode, before_boost))
			return ret;
		goto unknown;
	}
	if (fields[3].attempted && mcc_ec_update_bits_verified(mdev,
			EC_RAM_FAN_CONTROL, RAM_FAN_CONTROL_BIT, 0))
		goto unknown;
	for (i = 4; i < count; i++) {
		if (mcc_daily_perf_owns_command(mdev, &fields[0]))
			goto unknown;
		if (mcc_daily_perf_restore_field(mdev, &fields[i]))
			restore_failed = true;
	}
	if (mcc_daily_perf_owns_command(mdev, &fields[0]))
		goto unknown;
	/* Restore Custom's indicator before its mode command, fixed after it. */
	if (before_mode == MCC_MODE_CUSTOM &&
	    mcc_daily_perf_restore_field(mdev, &fields[1]))
		restore_failed = true;
	if (mcc_daily_perf_owns_command(mdev, &fields[0]))
		goto unknown;
	if (mcc_daily_perf_restore_field(mdev, &fields[0]))
		restore_failed = true;
	if (before_mode != MCC_MODE_CUSTOM &&
	    mcc_daily_perf_restore_field(mdev, &fields[1]))
		restore_failed = true;
	if (mcc_daily_perf_owned(mdev, before_mode, before_boost))
		goto unknown;
	if (mcc_daily_perf_restore_field(mdev, &fields[2]))
		restore_failed = true;
	/* RAM is deliberately off above: verify before restoring its own bit. */
	if (fields[3].attempted) {
		fields[3].last = 0;
		if (mcc_daily_perf_owned(mdev, before_mode, before_boost))
			goto unknown;
		if (!restore_failed && mcc_daily_perf_restore_field(mdev, &fields[3]))
			restore_failed = true;
	}
	if (restore_failed || mcc_wait_mode_state(mdev, before_mode, before_boost))
		goto unknown;
	return ret;
unknown:
	mdev->daily_blocked = true;
	return -EUCLEAN;
}

/* One B0 admission, never a queued mode command. Production callers leave
 * permitted=false; the opt-in five-second shared diagnostic is the only live
 * caller. No Custom/boost policy is invented for a physical key.
 */
static void mcc_hotkey_performance(struct mcc_device *mdev,
				   struct mcc_hotkey_record *record,
				   bool permitted, bool busy)
{
	struct mcc_hotkey_dispatch_state *state = &mdev->hotkey_dispatch;
	struct mcc_daily_performance_request request = {
		.api_version = MCC_API_VERSION,
	};
	u8 mode;
	bool boost;
	int ret;

	if (!permitted || !record->active)
		return;
	if (!state->deadline_ns || record->boottime_ns >= state->deadline_ns) {
		record->action = MCC_HOTKEY_INACTIVE;
		return;
	}
	if (busy || mdev->owner) {
		record->action = MCC_HOTKEY_PERFORMANCE_BUSY;
		record->result = -EBUSY;
		return;
	}
	if (mdev->daily_blocked) {
		record->action = MCC_HOTKEY_PERFORMANCE_REJECTED;
		record->result = -EUCLEAN;
		return;
	}
	if (state->last_performance_ns &&
	    (record->boottime_ns <= state->last_performance_ns ||
	     record->boottime_ns - state->last_performance_ns < MCC_HOTKEY_REPEAT_NS)) {
		record->action = MCC_HOTKEY_PERFORMANCE_REPEAT;
		return;
	}
	state->last_performance_ns = record->boottime_ns;
	ret = mcc_daily_perf_state(mdev, &mode, &boost);
	if (ret)
		goto rejected;
	record->before_mode = mode;
	if (mode == MCC_MODE_CUSTOM || boost) {
		ret = -EOPNOTSUPP;
		goto rejected;
	}
	switch (mode) {
	case MCC_MODE_BALANCED: request.value = MCC_MODE_OFFICE; break;
	case MCC_MODE_OFFICE: request.value = MCC_MODE_TURBO; break;
	case MCC_MODE_TURBO: request.value = MCC_MODE_BALANCED; break;
	default: ret = -EPROTO; goto rejected;
	}
	request.expected_mode = mode;
	record->target_mode = request.value;
	ret = mcc_daily_performance(mdev, &request);
	record->result = ret;
	record->action = ret ? MCC_HOTKEY_PERFORMANCE_FAILED :
		MCC_HOTKEY_PERFORMANCE_COMMITTED;
	return;
rejected:
	record->result = ret;
	record->action = MCC_HOTKEY_PERFORMANCE_REJECTED;
}
