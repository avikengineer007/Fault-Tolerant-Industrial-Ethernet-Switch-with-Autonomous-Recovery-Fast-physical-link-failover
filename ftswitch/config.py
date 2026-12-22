"""All timings and limits for the fault-tolerant switch simulator (in microseconds)."""

US = 1
MS = 1_000

DEFAULT_NUM_SWITCHES = 6
MIN_SWITCHES = 3
DEFAULT_LINK_DELAY_US = 5

LOS_DETECT_US = 1 * MS
HEARTBEAT_INTERVAL_US = 1 * MS
HEARTBEAT_TIMEOUT_US = 3_200  # 3 consecutive misses (3 x 1 ms + margin)
LINK_DOWN_REPEAT_US = 5 * MS
FLAP_DAMP_US = 500 * MS
MAC_AGING_US = 5_000 * MS

TRAFFIC_INTERVAL_US = 500  # 0.5 ms
DEFAULT_HOP_LIMIT = 12
