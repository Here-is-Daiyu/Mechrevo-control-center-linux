"""Strict read-only inspection of calibration tags in verified OEM ICC files."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path
from typing import Any


class IccCalibrationError(ValueError):
    """The ICC tag table or supported calibration tag is malformed."""


def _u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise IccCalibrationError("ICC field is out of bounds")
    return struct.unpack_from(">H", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise IccCalibrationError("ICC field is out of bounds")
    return struct.unpack_from(">I", data, offset)[0]


def _s15_fixed16(data: bytes, offset: int) -> float:
    if offset < 0 or offset + 4 > len(data):
        raise IccCalibrationError("ICC fixed-point field is out of bounds")
    return struct.unpack_from(">i", data, offset)[0] / 65536.0


def _tag_table(profile: bytes) -> dict[str, tuple[int, int]]:
    if len(profile) < 132 or profile[36:40] != b"acsp":
        raise IccCalibrationError("file is not an ICC profile")
    declared_size = _u32(profile, 0)
    if declared_size > len(profile):
        raise IccCalibrationError("ICC declared size exceeds the file")
    count = _u32(profile, 128)
    if count > 4096 or 132 + count * 12 > declared_size:
        raise IccCalibrationError("ICC tag table is out of bounds")
    tags: dict[str, tuple[int, int]] = {}
    for index in range(count):
        base = 132 + index * 12
        signature = profile[base:base + 4].decode("latin1")
        offset = _u32(profile, base + 4)
        size = _u32(profile, base + 8)
        if offset + size > declared_size:
            raise IccCalibrationError(f"ICC tag {signature!r} is out of bounds")
        tags[signature] = (offset, size)
    return tags


def _curve_summary(values: list[float], raw: bytes) -> dict[str, Any]:
    return {
        "entries": len(values),
        "first": values[0] if values else None,
        "middle": values[len(values) // 2] if values else None,
        "last": values[-1] if values else None,
        "minimum": min(values) if values else None,
        "maximum": max(values) if values else None,
        "monotonic_nondecreasing": all(
            left <= right for left, right in zip(values, values[1:])
        ),
        "data_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _inspect_mhc2(data: bytes) -> dict[str, Any]:
    if len(data) < 36 or data[:4] != b"MHC2":
        raise IccCalibrationError("MHC2 tag is truncated or has a bad signature")
    lut_size = _u32(data, 8)
    matrix_offset = _u32(data, 20)
    curve_offsets = [_u32(data, offset) for offset in (24, 28, 32)]
    if not 1 <= lut_size <= 65536:
        raise IccCalibrationError("MHC2 LUT size is invalid")
    if matrix_offset == 0 or matrix_offset + 48 > len(data):
        raise IccCalibrationError("MHC2 matrix is missing or out of bounds")
    matrix_3x4 = [
        [_s15_fixed16(data, matrix_offset + (row * 4 + column) * 4)
         for column in range(4)]
        for row in range(3)
    ]
    curves = {}
    for name, offset in zip(("red", "green", "blue"), curve_offsets):
        end = offset + 8 + lut_size * 4
        if offset == 0 or end > len(data):
            raise IccCalibrationError(f"MHC2 {name} LUT is out of bounds")
        if data[offset:offset + 4] != b"sf32" or _u32(data, offset + 4) != 0:
            raise IccCalibrationError(f"MHC2 {name} LUT header is invalid")
        raw = data[offset + 8:end]
        values = [
            _s15_fixed16(raw, index * 4) for index in range(lut_size)
        ]
        curves[name] = _curve_summary(values, raw)
    identity = (
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
    )
    max_identity_delta = max(
        abs(matrix_3x4[row][column] - identity[row][column])
        for row in range(3) for column in range(3)
    )
    return {
        "tag_size": len(data),
        "lut_size": lut_size,
        "minimum_luminance_cd_m2": _s15_fixed16(data, 12),
        "maximum_luminance_cd_m2": _s15_fixed16(data, 16),
        "matrix_3x4": matrix_3x4,
        "matrix_offsets_zero": all(row[3] == 0.0 for row in matrix_3x4),
        "matrix_is_identity": max_identity_delta == 0.0,
        "matrix_max_identity_delta": max_identity_delta,
        "curves": curves,
        "tag_sha256": hashlib.sha256(data).hexdigest(),
    }


def _inspect_vcgt(data: bytes) -> dict[str, Any]:
    if len(data) < 18 or data[:4] != b"vcgt":
        raise IccCalibrationError("vcgt tag is truncated or has a bad signature")
    gamma_type = _u32(data, 8)
    result: dict[str, Any] = {
        "tag_size": len(data),
        "gamma_type": gamma_type,
        "tag_sha256": hashlib.sha256(data).hexdigest(),
    }
    if gamma_type == 0:
        channels = _u16(data, 12)
        entries = _u16(data, 14)
        entry_bytes = _u16(data, 16)
        expected = 18 + channels * entries * entry_bytes
        if channels not in (1, 3) or entry_bytes not in (1, 2) or expected > len(data):
            raise IccCalibrationError("vcgt table layout is invalid")
        result.update({
            "channels": channels,
            "entries": entries,
            "entry_bytes": entry_bytes,
        })
    return result


def inspect_icc_calibration(path: Path) -> dict[str, Any]:
    """Return calibration structure without interpreting it as an Apply plan."""

    profile = path.read_bytes()
    tags = _tag_table(profile)
    result: dict[str, Any] = {
        "path": str(path),
        "file_sha256": hashlib.sha256(profile).hexdigest(),
        "tags": sorted(tags),
        "vcgt": None,
        "mhc2": None,
    }
    if "vcgt" in tags:
        offset, size = tags["vcgt"]
        result["vcgt"] = _inspect_vcgt(profile[offset:offset + size])
    if "MHC2" in tags:
        offset, size = tags["MHC2"]
        result["mhc2"] = _inspect_mhc2(profile[offset:offset + size])
    return result
