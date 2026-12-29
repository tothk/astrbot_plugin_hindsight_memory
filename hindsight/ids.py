"""Identifier helpers shared by the memory storage layer."""

from __future__ import annotations

import secrets
import time
import uuid


def new_uuid7() -> str:
    """Generate an RFC 9562 UUIDv7 string.

    Python 3.12's standard library does not expose ``uuid.uuid7`` yet, so the
    128-bit value is assembled directly: 48-bit Unix millisecond timestamp,
    4-bit version, 12 random bits, 2-bit variant, and 62 random bits.

    Returns:
        A lowercase hyphenated UUIDv7 string.
    """
    unix_ms = (time.time_ns() // 1_000_000) & ((1 << 48) - 1)
    random_bits = secrets.randbits(74)
    value = (
        (unix_ms << 80)
        | (0x7 << 76)
        | (((random_bits >> 62) & 0xFFF) << 64)
        | (0x2 << 62)
        | (random_bits & ((1 << 62) - 1))
    )
    return str(uuid.UUID(int=value))
