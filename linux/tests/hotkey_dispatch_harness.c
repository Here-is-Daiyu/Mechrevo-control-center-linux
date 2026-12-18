/* SPDX-License-Identifier: GPL-2.0 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint64_t u64;
typedef uint32_t u32;
#include "../kernel/mechrevo_hotkey_dispatch.h"

int main(void)
{
	struct mcc_hotkey_trace trace = {0};
	struct mcc_hotkey_record record = {0};
	u32 index, slot;

	assert(mcc_hotkey_route(mcc_hotkey_classify(true, 0xd0, false), true, true) == MCC_HOTKEY_F13_KEY);
	assert(mcc_hotkey_route(mcc_hotkey_classify(true, 0xd0, false), true, false) == MCC_HOTKEY_ROTATE_KEY);
	assert(mcc_hotkey_route(mcc_hotkey_classify(true, 0xb0, false), true, true) == MCC_HOTKEY_PERFORMANCE_BLOCKED);
	assert(mcc_hotkey_route(mcc_hotkey_classify(true, 0xd0, false), false, true) == MCC_HOTKEY_INACTIVE);
	assert(mcc_hotkey_route(mcc_hotkey_classify(true, 0xb0, false), false, true) == MCC_HOTKEY_INACTIVE);
	/* A long buffer whose prefix looks like D0 must never emit a key. */
	assert(mcc_hotkey_route(mcc_hotkey_classify(false, 0xd0, false), true, true) == MCC_HOTKEY_RECORD_ONLY);
	assert(mcc_hotkey_route(mcc_hotkey_classify(true, 0x100000000d0ULL, false), true, true) == MCC_HOTKEY_RECORD_ONLY);
	assert(!strcmp(mcc_hotkey_kind_name(mcc_hotkey_classify(true, 0xb0, false)), "performance"));
	assert(!strcmp(mcc_hotkey_action_name(MCC_HOTKEY_PERFORMANCE_BLOCKED), "performance-blocked"));
	for (index = 0; index < 100; index++) {
		record.raw_prefix = index;
		record.boottime_ns = 1000 + index;
		record.kind = index & 1 ? MCC_HOTKEY_UNKNOWN : MCC_HOTKEY_MALFORMED;
		mcc_hotkey_record_event(&trace, record);
	}
	assert(trace.total == 100 && trace.overwritten == 84 && trace.count == 16);
	assert(trace.unknown == 50 && trace.malformed == 50);
	for (index = 0; index < trace.count; index++) {
		slot = (trace.next + MCC_HOTKEY_TRACE_CAPACITY - trace.count + index) % MCC_HOTKEY_TRACE_CAPACITY;
		assert(trace.events[slot].sequence == 85 + index);
		assert(trace.events[slot].raw_prefix == 84 + index);
		assert(trace.events[slot].boottime_ns == 1084 + index);
	}
	return 0;
}
