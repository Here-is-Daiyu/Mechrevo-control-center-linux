/* SPDX-License-Identifier: GPL-2.0 */
/* Shared classification and bounded evidence. Caller holds mdev->lock.
 * Performance execution is separately gated and uses the named daily transaction.
 */
#ifndef MECHREVO_HOTKEY_DISPATCH_H
#define MECHREVO_HOTKEY_DISPATCH_H

#define MCC_HOTKEY_TRACE_CAPACITY 16

enum mcc_hotkey_kind {
	MCC_HOTKEY_ROTATION,
	MCC_HOTKEY_PERFORMANCE,
	MCC_HOTKEY_RFKILL,
	MCC_HOTKEY_FN_LIGHT,
	MCC_HOTKEY_UNKNOWN,
	MCC_HOTKEY_MALFORMED,
};

enum mcc_hotkey_action {
	MCC_HOTKEY_RECORD_ONLY,
	MCC_HOTKEY_INACTIVE,
	MCC_HOTKEY_ROTATE_KEY,
	MCC_HOTKEY_F13_KEY,
	MCC_HOTKEY_F19_KEY,
	MCC_HOTKEY_PERFORMANCE_BLOCKED,
	MCC_HOTKEY_PERFORMANCE_COMMITTED,
	MCC_HOTKEY_PERFORMANCE_REPEAT,
	MCC_HOTKEY_PERFORMANCE_BUSY,
	MCC_HOTKEY_PERFORMANCE_REJECTED,
	MCC_HOTKEY_PERFORMANCE_FAILED,
	MCC_HOTKEY_ROTATION_REPEAT,
	MCC_HOTKEY_RFKILL_KEY,
	MCC_HOTKEY_RFKILL_REPEAT,
	MCC_HOTKEY_FN_SCAN,
};

#define MCC_HOTKEY_REPEAT_NS 500000000ULL
#define MCC_HOTKEY_NO_MODE 255

struct mcc_hotkey_dispatch_state {
	u64 deadline_ns, last_performance_ns, last_rotation_ns, last_rfkill_ns;
	int gate_restore_error;
};

struct mcc_hotkey_record {
	u64 sequence, boottime_ns, raw_prefix;
	u32 object_type, buffer_length;
	enum mcc_hotkey_kind kind;
	enum mcc_hotkey_action action;
	bool decoded, active;
	u32 before_mode, target_mode;
	int result;
};

struct mcc_hotkey_trace {
	u64 epoch_ns, total, overwritten, unknown, malformed;
	u32 count, next;
	struct mcc_hotkey_record events[MCC_HOTKEY_TRACE_CAPACITY];
};

static enum mcc_hotkey_kind mcc_hotkey_classify(bool decoded, u64 payload, bool daily)
{
	if (!decoded)
		return MCC_HOTKEY_MALFORMED;
	if (payload == 0xd0)
		return MCC_HOTKEY_ROTATION;
	if (payload == 0xb0)
		return MCC_HOTKEY_PERFORMANCE;
	if (daily && payload == 0xa4)
		return MCC_HOTKEY_RFKILL;
	if (daily && (payload == 0xa5 || payload == 0xb1 || payload == 0xb2))
		return MCC_HOTKEY_FN_LIGHT;
	return MCC_HOTKEY_UNKNOWN;
}

static enum mcc_hotkey_action mcc_hotkey_route(enum mcc_hotkey_kind kind,
					     bool active, bool as_macro)
{
	if (kind == MCC_HOTKEY_UNKNOWN || kind == MCC_HOTKEY_MALFORMED)
		return MCC_HOTKEY_RECORD_ONLY;
	if (!active)
		return MCC_HOTKEY_INACTIVE;
	if (kind == MCC_HOTKEY_PERFORMANCE)
		return MCC_HOTKEY_PERFORMANCE_BLOCKED;
	if (kind == MCC_HOTKEY_RFKILL)
		return MCC_HOTKEY_RFKILL_KEY;
	if (kind == MCC_HOTKEY_FN_LIGHT)
		return MCC_HOTKEY_RECORD_ONLY;
	return as_macro ? MCC_HOTKEY_F13_KEY : MCC_HOTKEY_ROTATE_KEY;
}

static inline bool mcc_hotkey_repeat(u64 *previous, u64 now)
{
	if (*previous && (now <= *previous || now - *previous < MCC_HOTKEY_REPEAT_NS))
		return true;
	*previous = now;
	return false;
}

static void mcc_hotkey_record_event(struct mcc_hotkey_trace *trace,
				  struct mcc_hotkey_record record)
{
	record.sequence = ++trace->total;
	trace->unknown += record.kind == MCC_HOTKEY_UNKNOWN;
	trace->malformed += record.kind == MCC_HOTKEY_MALFORMED;
	trace->events[trace->next] = record;
	trace->next = (trace->next + 1) % MCC_HOTKEY_TRACE_CAPACITY;
	if (trace->count < MCC_HOTKEY_TRACE_CAPACITY)
		trace->count++;
	else
		trace->overwritten++;
}

static const char *mcc_hotkey_kind_name(enum mcc_hotkey_kind kind)
{
	switch (kind) {
	case MCC_HOTKEY_ROTATION: return "rotation";
	case MCC_HOTKEY_PERFORMANCE: return "performance";
	case MCC_HOTKEY_RFKILL: return "rfkill";
	case MCC_HOTKEY_FN_LIGHT: return "fn-light";
	case MCC_HOTKEY_UNKNOWN: return "unknown";
	default: return "malformed";
	}
}

static const char *mcc_hotkey_action_name(enum mcc_hotkey_action action)
{
	switch (action) {
	case MCC_HOTKEY_INACTIVE: return "inactive";
	case MCC_HOTKEY_ROTATE_KEY: return "rotate-key";
	case MCC_HOTKEY_F19_KEY: return "f19-key";
	case MCC_HOTKEY_F13_KEY: return "f13-key";
	case MCC_HOTKEY_PERFORMANCE_BLOCKED: return "performance-blocked";
	case MCC_HOTKEY_PERFORMANCE_COMMITTED: return "performance-committed";
	case MCC_HOTKEY_PERFORMANCE_REPEAT: return "performance-repeat";
	case MCC_HOTKEY_PERFORMANCE_BUSY: return "performance-busy";
	case MCC_HOTKEY_PERFORMANCE_REJECTED: return "performance-rejected";
	case MCC_HOTKEY_PERFORMANCE_FAILED: return "performance-failed";
	case MCC_HOTKEY_ROTATION_REPEAT: return "rotation-repeat";
	case MCC_HOTKEY_RFKILL_KEY: return "rfkill-key";
	case MCC_HOTKEY_RFKILL_REPEAT: return "rfkill-repeat";
	case MCC_HOTKEY_FN_SCAN: return "fn-scan";
	default: return "record-only";
	}
}
#endif
