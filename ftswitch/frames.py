"""Data, heartbeat, and control frame definitions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Optional, Tuple

from .config import DEFAULT_HOP_LIMIT


class PortState(Enum):
    FORWARDING = auto()
    BLOCKED = auto()
    DOWN = auto()


class FaultMode(Enum):
    HEALTHY = auto()
    LOS = auto()
    SILENT = auto()


class FrameType(Enum):
    DATA = auto()
    HEARTBEAT = auto()
    LINK_DOWN = auto()
    FLUSH_MAC = auto()
    LINK_UP_READY = auto()
    PREPARE_RESTORE = auto()
    RESTORE_ACK = auto()
    ALLOW_FORWARD = auto()


@dataclass
class Frame:
    ftype: FrameType
    src_mac: str
    dst_mac: str
    hop_limit: int = DEFAULT_HOP_LIMIT
    seq: int = 0
    src_host: str = ""
    dst_host: str = ""
    origin_sw: str = ""
    ctrl_seq: int = 0
    link_id: Optional[Tuple[str, str]] = None
    target_sw: str = ""
    target_port: str = ""
    tx_time_us: int = 0
