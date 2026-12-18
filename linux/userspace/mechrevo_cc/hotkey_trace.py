"""Read the bounded, non-destructive OEM event journal. No input or EC writes."""

from pathlib import Path

BACKEND = Path("/sys/class/misc/mechrevo-canglong16x/device")
KINDS = {"rotation", "performance", "rfkill", "fn-light", "unknown", "malformed"}
ACTIONS = {"record-only", "inactive", "rotate-key", "f20-key", "macro1-key", "f13-key", "f19-key", "performance-blocked",
           "performance-committed", "performance-repeat", "performance-busy",
           "performance-rejected", "performance-failed", "rotation-repeat",
           "rfkill-key", "rfkill-repeat", "fn-scan"}


def parse_trace(text: str) -> dict:
    lines = text.splitlines()
    if not lines or not lines[0].split() or lines[0].split()[0] not in {"v1", "v2"} or len(text) > 4096:
        raise ValueError("unsupported or oversized OEM trace")
    version = lines[0].split()[0]
    metadata = dict(item.split("=", 1) for item in lines[0].split()[1:])
    expected = {"epoch_ns", "total", "overwritten", "unknown", "malformed", "capacity"}
    if set(metadata) != expected or not all(value.isdecimal() for value in metadata.values()):
        raise ValueError("invalid OEM trace metadata")
    result = {key: int(value) for key, value in metadata.items()}
    capacity, total = result["capacity"], result["total"]
    if not 1 <= capacity <= 16 or result["overwritten"] != max(0, total - capacity) or \
            result["unknown"] + result["malformed"] > total or result["epoch_ns"] == 0:
        raise ValueError("inconsistent OEM trace counters")
    events = []
    for line in lines[1:]:
        fields = line.split()
        if len(fields) != (12 if version == "v2" else 9):
            raise ValueError("incomplete OEM event row")
        sequence, stamp, kind_id, length, decoded, raw, kind, action, active = fields[:9]
        numbers = (sequence, stamp, kind_id, length)
        if not all(value.isdecimal() for value in numbers) or decoded not in ("0", "1") or \
                active not in ("0", "1") or kind not in KINDS or action not in ACTIONS:
            raise ValueError("invalid OEM event row")
        prefix = int(raw, 16)
        if not 0 <= prefix < 2**64 or int(kind_id) >= 2**32 or int(length) >= 2**32:
            raise ValueError("OEM event value out of range")
        detail = {}
        if version == "v2":
            before, target, result_code = map(int, fields[9:])
            if before not in {0, 1, 2, 3, 255} or target not in {0, 1, 2, 255} or \
                    not -4095 <= result_code <= 0:
                raise ValueError("invalid OEM transaction result")
            if action == "performance-committed" and \
                    (kind != "performance" or active != "1" or decoded != "1" or
                     before not in {0, 1, 2} or target != {1: 0, 0: 2, 2: 1}.get(before) or
                     prefix != 0xb0 or result_code):
                raise ValueError("inconsistent OEM commit receipt")
            detail = {"before_mode": None if before == 255 else before,
                      "target_mode": None if target == 255 else target, "result": result_code}
        events.append({"sequence": int(sequence), "boottime_ns": int(stamp),
                       "object_type": int(kind_id), "buffer_length": int(length),
                       "decoded": decoded == "1", "raw_prefix": raw,
                       "payload": raw if decoded == "1" else None,
                       "kind": kind, "action": action, "active": active == "1", **detail})
    count = min(total, capacity)
    if [event["sequence"] for event in events] != list(range(total - count + 1, total + 1)):
        raise ValueError("missing, duplicated or reordered OEM event rows")
    result["events"] = events
    return result
