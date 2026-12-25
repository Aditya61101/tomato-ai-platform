"""Linux clock identity for comparing timestamps across benchmark containers."""

import os
from pathlib import Path


def monotonic_offset_ns(offsets: str) -> int:
    """Read the signed CLOCK_MONOTONIC offset from Linux timens_offsets."""
    offsets_ns = []
    for line in offsets.splitlines():
        clock, seconds, nanos = line.split()
        if clock == "monotonic":
            nanoseconds = int(nanos)
            if not 0 <= nanoseconds < 1_000_000_000:
                raise ValueError("Invalid monotonic clock nanosecond offset.")
            offsets_ns.append(int(seconds) * 1_000_000_000 + nanoseconds)
    if len(offsets_ns) != 1:
        raise ValueError("Expected exactly one Linux monotonic clock offset.")
    return offsets_ns[0]


def clock_identity() -> dict:
    return {
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "time_namespace": os.readlink("/proc/self/ns/time"),
        "monotonic_offset_ns": monotonic_offset_ns(Path("/proc/self/timens_offsets").read_text()),
    }


def require_shared_clock(mock: dict, gateway: dict) -> dict:
    """Fail closed unless both clocks use the same boot and monotonic offset."""
    for identity in (mock, gateway):
        if (
            not isinstance(identity.get("boot_id"), str)
            or not identity["boot_id"]
            or type(identity.get("monotonic_offset_ns")) is not int
        ):
            raise RuntimeError("Missing Linux monotonic clock identity.")
    if any(mock[field] != gateway[field] for field in ("boot_id", "monotonic_offset_ns")):
        raise RuntimeError("Mock and gateway require the same Linux boot and monotonic offset.")
    return {
        role: {
            field: identity.get(field)
            for field in ("boot_id", "time_namespace", "monotonic_offset_ns")
        }
        for role, identity in (("mock", mock), ("gateway", gateway))
    }
