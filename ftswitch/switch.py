"""Ethernet switch with MAC learning, aging, flooding, and ring control."""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Optional, Set, Tuple

from .config import DEFAULT_HOP_LIMIT, LINK_DOWN_REPEAT_US, MAC_AGING_US
from .detection import LinkDetector
from .frames import FaultMode, Frame, FrameType, PortState
from .link import RingLink
from .manager import RingManager
from .simulator import Simulator

if TYPE_CHECKING:
    from .traffic import Host


class Switch:
    """3-port industrial Ethernet switch (RING_A, RING_B, HOST)."""

    def __init__(
        self,
        name: str,
        sim: Simulator,
        is_manager: bool = False,
        recovery_enabled: bool = True,
    ) -> None:
        self.name = name
        self.sim = sim
        self.is_manager = is_manager
        self.recovery_enabled = recovery_enabled
        self.powered_on: bool = True
        self.boot_gen: int = 0

        self.ports: Dict[str, PortState] = {
            "RING_A": PortState.FORWARDING,
            "RING_B": PortState.BLOCKED if is_manager else PortState.FORWARDING,
            "HOST": PortState.FORWARDING,
        }
        self.links: Dict[str, RingLink] = {}
        self.host: Optional["Host"] = None
        self.mac_table: Dict[str, Tuple[str, int]] = {}

        self.port_failed: Dict[str, bool] = {"RING_A": False, "RING_B": False}
        self.last_hb_rx: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.los_timer_gen: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.hb_timeout_gen: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.flap_damp_gen: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.port_ready_for_restore: Dict[str, bool] = {"RING_A": False, "RING_B": False}

        self.seen_ctrl: Set[Tuple[str, int]] = set()
        self.seen_link_down_links: Set[Tuple[str, str]] = set()
        self.ctrl_seq: int = 0

        self.detector = LinkDetector(self)
        self.manager = RingManager(self)

    def start(self) -> None:
        self.detector.start()

    def power_off(self) -> None:
        if not self.powered_on:
            return
        self.powered_on = False
        self.boot_gen += 1
        self.ports["RING_A"] = PortState.DOWN
        self.ports["RING_B"] = PortState.DOWN
        self.ports["HOST"] = PortState.DOWN
        self.mac_table.clear()
        self.sim.log(f"{self.name}: POWER OFF")
        for _, link in self.links.items():
            peer, peer_port = link.get_peer(self.name)
            peer.detector.on_physical_los_start(peer_port)

    def power_on(self) -> None:
        if self.powered_on:
            return
        self.powered_on = True
        self.boot_gen += 1
        self.mac_table.clear()
        self.seen_ctrl.clear()
        self.seen_link_down_links.clear()
        self.ports["RING_A"] = PortState.BLOCKED
        self.ports["RING_B"] = PortState.BLOCKED
        self.ports["HOST"] = PortState.FORWARDING
        for p in ("RING_A", "RING_B"):
            self.port_failed[p] = True
            self.port_ready_for_restore[p] = False
            self.last_hb_rx[p] = self.sim.now_us
        self.sim.log(f"{self.name}: POWER ON (ring ports BLOCKED)")
        self.start()
        for p, link in self.links.items():
            peer, peer_port = link.get_peer(self.name)
            if peer.powered_on and link.get_dir(peer.name).fault == FaultMode.HEALTHY:
                self.detector.on_physical_signal_restored(p)
            if peer.powered_on and link.get_dir(self.name).fault == FaultMode.HEALTHY:
                peer.detector.on_physical_signal_restored(peer_port)

    def declare_port_failed(self, port: str, reason: str) -> None:
        if self.port_failed[port]:
            return
        self.port_failed[port] = True
        self.port_ready_for_restore[port] = False
        self.flap_damp_gen[port] += 1
        self.ports[port] = PortState.DOWN
        self.mac_table.clear()
        link = self.links[port]
        self.sim.log(f"{self.name}: {port} FAILED ({reason}) on link {link.link_id}")

        if not self.recovery_enabled:
            return

        if self.is_manager:
            self.manager.on_link_down(link.link_id)

        boot = self.boot_gen

        def repeat_link_down() -> None:
            if not self.powered_on or self.boot_gen != boot or not self.port_failed[port]:
                return
            self.send_control_both_ways(FrameType.LINK_DOWN, link_id=link.link_id)
            self.sim.schedule(LINK_DOWN_REPEAT_US, repeat_link_down)

        self.send_control_both_ways(FrameType.LINK_DOWN, link_id=link.link_id)
        self.sim.schedule(LINK_DOWN_REPEAT_US, repeat_link_down)

    def send_control_both_ways(
        self,
        ftype: FrameType,
        link_id: Optional[Tuple[str, str]] = None,
        target_sw: str = "",
        target_port: str = "",
    ) -> None:
        self.ctrl_seq += 1
        seq = self.ctrl_seq
        self.seen_ctrl.add((self.name, seq))
        for p in ("RING_A", "RING_B"):
            if p in self.links:
                f = Frame(
                    ftype=ftype,
                    src_mac=self.name,
                    dst_mac="ALL",
                    hop_limit=DEFAULT_HOP_LIMIT,
                    origin_sw=self.name,
                    ctrl_seq=seq,
                    link_id=link_id,
                    target_sw=target_sw,
                    target_port=target_port,
                    tx_time_us=self.sim.now_us,
                )
                self.send_on_ring_port(p, f)

    def send_on_ring_port(self, port: str, frame: Frame) -> None:
        if not self.powered_on:
            return
        if frame.ftype == FrameType.DATA and self.ports[port] != PortState.FORWARDING:
            return
        if self.ports[port] == PortState.DOWN and frame.ftype != FrameType.HEARTBEAT:
            return

        link = self.links[port]
        d = link.get_dir(self.name)
        if d.fault != FaultMode.HEALTHY:
            return
        peer, peer_port = link.get_peer(self.name)
        if not peer.powered_on:
            return
        self.sim.schedule(d.delay_us, lambda: peer.receive_from_ring(peer_port, frame))

    def receive_from_host(self, frame: Frame) -> None:
        if not self.powered_on or self.ports["HOST"] != PortState.FORWARDING:
            return
        self._learn_mac(frame.src_mac, "HOST")
        self._forward_data("HOST", frame)

    def receive_from_ring(self, in_port: str, frame: Frame) -> None:
        if not self.powered_on:
            return
        if frame.hop_limit <= 0:
            self.sim.hop_limit_exceeded += 1
            return

        if frame.ftype == FrameType.HEARTBEAT:
            self.last_hb_rx[in_port] = self.sim.now_us
            if self.port_failed[in_port] and self.flap_damp_gen[in_port] == 0:
                self.detector.start_flap_damp(in_port)
            return

        if frame.ftype != FrameType.DATA:
            self._handle_control(in_port, frame)
            return

        if self.ports[in_port] != PortState.FORWARDING:
            return
        self._learn_mac(frame.src_mac, in_port)
        self._forward_data(in_port, frame)

    def _handle_control(self, in_port: str, frame: Frame) -> None:
        key = (frame.origin_sw, frame.ctrl_seq)
        if key in self.seen_ctrl:
            return
        self.seen_ctrl.add(key)

        if not self.recovery_enabled:
            return

        if frame.ftype == FrameType.LINK_DOWN and frame.link_id is not None:
            # Every switch flushes its MAC table on a new LINK_DOWN, even if manager is dead
            if frame.link_id not in self.seen_link_down_links:
                self.seen_link_down_links.add(frame.link_id)
                self.mac_table.clear()
            for p, link in self.links.items():
                if link.link_id == frame.link_id and not self.port_failed[p]:
                    self.port_failed[p] = True
                    self.ports[p] = PortState.BLOCKED
                    self.mac_table.clear()
                    self.sim.log(f"{self.name}: {p} BLOCKED via LINK_DOWN for {frame.link_id}")
            if self.is_manager:
                self.manager.on_link_down(frame.link_id)

        elif frame.ftype == FrameType.FLUSH_MAC:
            self.mac_table.clear()

        elif frame.ftype == FrameType.LINK_UP_READY and frame.link_id is not None:
            if self.is_manager:
                self.manager.try_restore(frame.link_id)

        elif frame.ftype == FrameType.PREPARE_RESTORE and frame.link_id is not None:
            for _, link in self.links.items():
                if link.link_id == frame.link_id:
                    self.send_control_both_ways(FrameType.RESTORE_ACK, link_id=frame.link_id)
                    break

        elif frame.ftype == FrameType.RESTORE_ACK and frame.link_id is not None:
            if self.is_manager:
                self.manager.on_restore_ack(frame.link_id)

        elif frame.ftype == FrameType.ALLOW_FORWARD and frame.link_id is not None:
            self.seen_link_down_links.discard(frame.link_id)
            for p, link in self.links.items():
                if link.link_id == frame.link_id and not self.port_failed[p]:
                    if self.is_manager and p == "RING_B":
                        continue
                    if self.ports[p] != PortState.FORWARDING:
                        self.ports[p] = PortState.FORWARDING
                        self.sim.log(f"{self.name}: {p} -> FORWARDING (restored {frame.link_id})")

        other = "RING_B" if in_port == "RING_A" else "RING_A"
        if other in self.links:
            fwd = Frame(
                ftype=frame.ftype,
                src_mac=frame.src_mac,
                dst_mac=frame.dst_mac,
                hop_limit=frame.hop_limit - 1,
                origin_sw=frame.origin_sw,
                ctrl_seq=frame.ctrl_seq,
                link_id=frame.link_id,
                target_sw=frame.target_sw,
                target_port=frame.target_port,
                tx_time_us=frame.tx_time_us,
            )
            if fwd.hop_limit <= 0:
                self.sim.hop_limit_exceeded += 1
                return
            self.send_on_ring_port(other, fwd)

    def _learn_mac(self, mac: str, port: str) -> None:
        self.mac_table[mac] = (port, self.sim.now_us)

    def _lookup_mac(self, mac: str) -> Optional[str]:
        entry = self.mac_table.get(mac)
        if entry is None:
            return None
        port, ts = entry
        if self.sim.now_us - ts > MAC_AGING_US:
            del self.mac_table[mac]
            return None
        return port

    def _forward_data(self, in_port: str, frame: Frame) -> None:
        if frame.hop_limit <= 1:
            self.sim.hop_limit_exceeded += 1
            return
        fwd = Frame(
            ftype=frame.ftype,
            src_mac=frame.src_mac,
            dst_mac=frame.dst_mac,
            hop_limit=frame.hop_limit - 1,
            seq=frame.seq,
            src_host=frame.src_host,
            dst_host=frame.dst_host,
            tx_time_us=frame.tx_time_us,
        )
        out_port = self._lookup_mac(frame.dst_mac)
        if out_port is not None:
            if out_port != in_port and self.ports[out_port] == PortState.FORWARDING:
                self._egress_data(out_port, fwd)
            return

        for p in ("RING_A", "RING_B", "HOST"):
            if p != in_port and self.ports[p] == PortState.FORWARDING:
                self._egress_data(p, fwd)

    def _egress_data(self, port: str, frame: Frame) -> None:
        if port == "HOST":
            if self.host is not None:
                self.sim.schedule(1, lambda: self.host.receive_data(frame))  # type: ignore
        else:
            self.send_on_ring_port(port, frame)
