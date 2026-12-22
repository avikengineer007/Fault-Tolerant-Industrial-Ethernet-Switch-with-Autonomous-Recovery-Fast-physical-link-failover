"""Physical link model with configurable delay and independent directional faults."""

from __future__ import annotations

from typing import TYPE_CHECKING, Tuple

from .config import DEFAULT_LINK_DELAY_US
from .frames import FaultMode

if TYPE_CHECKING:
    from .switch import Switch


class LinkDirection:
    """One unidirectional channel of a full-duplex ring link."""

    def __init__(self, src_sw: str, src_port: str, dst_sw: str, dst_port: str, delay_us: int) -> None:
        self.src_sw = src_sw
        self.src_port = src_port
        self.dst_sw = dst_sw
        self.dst_port = dst_port
        self.delay_us = delay_us
        self.fault: FaultMode = FaultMode.HEALTHY


class RingLink:
    """Full-duplex link connecting two ring ports."""

    def __init__(
        self,
        sw_a: "Switch",
        port_a: str,
        sw_b: "Switch",
        port_b: str,
        delay_us: int = DEFAULT_LINK_DELAY_US,
    ) -> None:
        self.sw_a = sw_a
        self.port_a = port_a
        self.sw_b = sw_b
        self.port_b = port_b
        self.a_to_b = LinkDirection(sw_a.name, port_a, sw_b.name, port_b, delay_us)
        self.b_to_a = LinkDirection(sw_b.name, port_b, sw_a.name, port_a, delay_us)
        self.link_id: Tuple[str, str] = tuple(sorted((sw_a.name, sw_b.name)))  # type: ignore

    def get_dir(self, from_sw: str) -> LinkDirection:
        return self.a_to_b if from_sw == self.sw_a.name else self.b_to_a

    def get_peer(self, from_sw: str) -> Tuple["Switch", str]:
        if from_sw == self.sw_a.name:
            return self.sw_b, self.port_b
        return self.sw_a, self.port_a
