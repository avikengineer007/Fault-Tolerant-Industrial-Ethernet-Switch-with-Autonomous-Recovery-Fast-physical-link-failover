"""Link failure detection: Loss of Signal (LOS) and per-link heartbeats."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .config import (
    FLAP_DAMP_US,
    HEARTBEAT_INTERVAL_US,
    HEARTBEAT_TIMEOUT_US,
    LOS_DETECT_US,
)
from .frames import FaultMode, Frame, FrameType

if TYPE_CHECKING:
    from .switch import Switch


class LinkDetector:
    """Manages LOS, heartbeat TX/RX, and flap-damping timers for a switch."""

    def __init__(self, switch: "Switch") -> None:
        self.sw = switch

    def start(self) -> None:
        gen = self.sw.boot_gen
        for port in ("RING_A", "RING_B"):
            self.sw.last_hb_rx[port] = self.sw.sim.now_us
            self._schedule_heartbeat_tx(port, gen)
            self._schedule_heartbeat_check(port, gen)

    def on_physical_los_start(self, port: str) -> None:
        if not self.sw.powered_on:
            return
        self.sw.los_timer_gen[port] += 1
        gen = self.sw.los_timer_gen[port]
        boot = self.sw.boot_gen
        self.sw.flap_damp_gen[port] += 1
        self.sw.port_ready_for_restore[port] = False

        def check_los() -> None:
            if not self.sw.powered_on or self.sw.boot_gen != boot or self.sw.los_timer_gen[port] != gen:
                return
            self.sw.declare_port_failed(port, reason="LOS")

        self.sw.sim.schedule(LOS_DETECT_US, check_los)

    def on_physical_signal_restored(self, port: str) -> None:
        if not self.sw.powered_on:
            return
        self.sw.los_timer_gen[port] += 1
        self.start_flap_damp(port)

    def start_flap_damp(self, port: str) -> None:
        self.sw.flap_damp_gen[port] += 1
        gen = self.sw.flap_damp_gen[port]
        boot = self.sw.boot_gen

        def on_stable() -> None:
            if not self.sw.powered_on or self.sw.boot_gen != boot or self.sw.flap_damp_gen[port] != gen:
                return
            link = self.sw.links[port]
            peer, _ = link.get_peer(self.sw.name)
            d_in = link.get_dir(peer.name)
            if d_in.fault != FaultMode.HEALTHY or not peer.powered_on:
                return
            if self.sw.sim.now_us - self.sw.last_hb_rx[port] > HEARTBEAT_TIMEOUT_US:
                return
            self.sw.port_failed[port] = False
            self.sw.port_ready_for_restore[port] = True
            self.sw.sim.log(f"{self.sw.name}: {port} stable for 500ms, ready for restore")
            if not self.sw.recovery_enabled:
                return
            if self.sw.is_manager:
                self.sw.manager.try_restore(link.link_id)
            else:
                self.sw.send_control_both_ways(
                    FrameType.LINK_UP_READY,
                    link_id=link.link_id,
                    target_sw=self.sw.name,
                    target_port=port,
                )

        self.sw.sim.schedule(FLAP_DAMP_US, on_stable)

    def _schedule_heartbeat_tx(self, port: str, boot: int) -> None:
        def tx() -> None:
            if not self.sw.powered_on or self.sw.boot_gen != boot:
                return
            if port in self.sw.links:
                hb = Frame(
                    ftype=FrameType.HEARTBEAT,
                    src_mac=self.sw.name,
                    dst_mac="PEER",
                    hop_limit=2,
                    tx_time_us=self.sw.sim.now_us,
                )
                self.sw.send_on_ring_port(port, hb)
            self.sw.sim.schedule(HEARTBEAT_INTERVAL_US, tx)

        self.sw.sim.schedule(HEARTBEAT_INTERVAL_US, tx)

    def _schedule_heartbeat_check(self, port: str, boot: int) -> None:
        def check() -> None:
            if not self.sw.powered_on or self.sw.boot_gen != boot:
                return
            if not self.sw.port_failed[port]:
                elapsed = self.sw.sim.now_us - self.sw.last_hb_rx[port]
                if elapsed >= HEARTBEAT_TIMEOUT_US:
                    self.sw.declare_port_failed(port, reason="HB_TIMEOUT")
            self.sw.sim.schedule(HEARTBEAT_INTERVAL_US, check)

        self.sw.sim.schedule(HEARTBEAT_INTERVAL_US, check)
