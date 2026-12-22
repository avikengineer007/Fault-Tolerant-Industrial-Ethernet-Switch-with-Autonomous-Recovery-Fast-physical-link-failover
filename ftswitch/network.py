"""Ring topology builder and fault injection helpers."""

from __future__ import annotations

from typing import List, Optional

from .config import DEFAULT_LINK_DELAY_US, DEFAULT_NUM_SWITCHES, MIN_SWITCHES
from .frames import FaultMode
from .link import RingLink
from .simulator import Simulator
from .switch import Switch
from .traffic import Host, start_traffic


class RingNetwork:
    """Builds a ring of N switches, each with one attached host."""

    def __init__(
        self,
        num_switches: int = DEFAULT_NUM_SWITCHES,
        delay_us: int = DEFAULT_LINK_DELAY_US,
        seed: int = 42,
        recovery_enabled: bool = True,
    ) -> None:
        if num_switches < MIN_SWITCHES:
            raise ValueError(f"Minimum {MIN_SWITCHES} switches required for a ring")
        self.sim = Simulator(seed=seed)
        self.switches: List[Switch] = []
        self.hosts: List[Host] = []
        self.links: List[RingLink] = []

        for i in range(num_switches):
            sw = Switch(
                f"SW{i + 1}",
                self.sim,
                is_manager=(i == 0),
                recovery_enabled=recovery_enabled,
            )
            mac = f"02:00:00:00:00:{i + 1:02x}"
            host = Host(f"H{i + 1}", mac, sw, self.sim)
            sw.host = host
            self.switches.append(sw)
            self.hosts.append(host)

        for i in range(num_switches):
            sw_a = self.switches[i]
            sw_b = self.switches[(i + 1) % num_switches]
            link = RingLink(sw_a, "RING_B", sw_b, "RING_A", delay_us=delay_us)
            sw_a.links["RING_B"] = link
            sw_b.links["RING_A"] = link
            self.links.append(link)

        for sw in self.switches:
            sw.start()

    def set_link_fault(self, link_idx: int, mode: FaultMode, direction: str = "BOTH") -> None:
        link = self.links[link_idx]
        if direction in ("BOTH", "A_TO_B"):
            link.a_to_b.fault = mode
            if mode == FaultMode.LOS:
                link.sw_b.detector.on_physical_los_start(link.port_b)
            elif mode == FaultMode.HEALTHY:
                link.sw_b.detector.on_physical_signal_restored(link.port_b)
        if direction in ("BOTH", "B_TO_A"):
            link.b_to_a.fault = mode
            if mode == FaultMode.LOS:
                link.sw_a.detector.on_physical_los_start(link.port_a)
            elif mode == FaultMode.HEALTHY:
                link.sw_a.detector.on_physical_signal_restored(link.port_a)

    def start_traffic(self, end_us: int, active_hosts: Optional[List[Host]] = None) -> None:
        targets = active_hosts if active_hosts is not None else self.hosts
        start_traffic(self.sim, targets, end_us)
