"""Constants and unit conversions for the SM2315D-S2 (Class 4, firmware 440C)."""

MODEL = "SM2315D-S2"

# Unit conversion for Class 4, 2000-count encoder, 4069 Hz sample rate
COUNTS_PER_REV = 2000
SAMPLE_HZ = 1 / 0.00024576
V_PER_RPM = COUNTS_PER_REV * 65536 / (60 * SAMPLE_HZ)        # ~536.9
A_PER_RPS2 = COUNTS_PER_REV * 65536 / (SAMPLE_HZ ** 2)       # ~7.9

STATUS_BITS = [
    "Busy Trajectory", "Historical (+) Limit", "Historical (-) Limit",
    "Index Report Available", "Wrap Around Occurred", "Excessive Position Error",
    "Excessive Temperature", "Motor (Drive) Off", "Index Input Active",
    "(+) Limit Active", "(-) Limit Active", "Math Overflow",
    "Array Index Error", "Syntax Error", "Peak Over Current", "Prog. Checksum Error",
]


def velocity_accel(rpm: float, accel: float) -> str:
    """Build the A= / V= commands from RPM and rev/s²."""
    return f"A={max(1, int(accel * A_PER_RPS2))} V={int(rpm * V_PER_RPM)}"


def decode_status(word: int) -> dict[str, bool]:
    """Expand a status word (RW reply) into named flags."""
    return {name: bool(word >> i & 1) for i, name in enumerate(STATUS_BITS)}
