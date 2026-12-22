#!/usr/bin/env python3
"""
Fault-Tolerant Industrial Ethernet Switch with Autonomous Recovery:
Fast Physical Link Failover.

NOTE: All timings in this file are simulated in a deterministic discrete-event
simulator (virtual clock in microseconds), not measured on physical hardware.
"""

from __future__ import annotations

import heapq
import random
import sys
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Callable, Dict, List, Optional, Set, Tuple


# ---------------------------------------------------------------------------
# Constants & Enums (all times in microseconds)
# ---------------------------------------------------------------------------

US = 1
MS = 1_000

DEFAULT_NUM_SWITCHES = 6
DEFAULT_LINK_DELAY_US = 5
LOS_DETECT_US = 1 * MS
HEARTBEAT_INTERVAL_US = 1 * MS
HEARTBEAT_TIMEOUT_US = 3_200  # 3 consecutive misses (3 x 1ms + margin)
LINK_DOWN_REPEAT_US = 5 * MS
FLAP_DAMP_US = 500 * MS
MAC_AGING_US = 5_000 * MS
TRAFFIC_INTERVAL_US = 500  # 0.5 ms
DEFAULT_HOP_LIMIT = 12


class PortState(Enum):
    FORWARDING = auto()
    BLOCKED = auto()
    DOWN = auto()


class FaultMode(Enum):
    HEALTHY = auto()
    LOS = auto()     # Loss of signal (detected in 1 ms)
    SILENT = auto()  # Silent frame drop (detected via heartbeat misses)


class FrameType(Enum):
    DATA = auto()
    HEARTBEAT = auto()
    LINK_DOWN = auto()
    FLUSH_MAC = auto()
    LINK_UP_READY = auto()
    ALLOW_FORWARD = auto()
    RING_PROBE = auto()


@dataclass
class Frame:
    ftype: FrameType
    src_mac: str
    dst_mac: str
    hop_limit: int = DEFAULT_HOP_LIMIT
    # Data payload fields
    seq: int = 0
    src_host: str = ""
    dst_host: str = ""
    # Control payload fields
    origin_sw: str = ""
    ctrl_seq: int = 0
    link_id: Optional[Tuple[str, str]] = None
    target_sw: str = ""
    target_port: str = ""
    tx_time_us: int = 0


# ---------------------------------------------------------------------------
# Discrete-Event Simulator
# ---------------------------------------------------------------------------

class Simulator:
    def __init__(self, seed: int = 42) -> None:
        self.now_us: int = 0
        self.rng = random.Random(seed)
        self._queue: List[Tuple[int, int, Callable[[], None]]] = []
        self._seq: int = 0
        self.timeline: List[Tuple[int, str]] = []
        self.record_timeline: bool = False
        self.hop_limit_exceeded: int = 0

    def schedule(self, delay_us: int, callback: Callable[[], None]) -> None:
        self._seq += 1
        heapq.heappush(self._queue, (self.now_us + delay_us, self._seq, callback))

    def log(self, msg: str) -> None:
        if self.record_timeline:
            self.timeline.append((self.now_us, msg))

    def run_until(self, end_us: int) -> None:
        while self._queue and self._queue[0][0] <= end_us:
            t, _, cb = heapq.heappop(self._queue)
            self.now_us = t
            cb()
        self.now_us = end_us


# ---------------------------------------------------------------------------
# Network Link (two independently failable directions)
# ---------------------------------------------------------------------------

class LinkDirection:
    def __init__(self, src_sw: str, src_port: str, dst_sw: str, dst_port: str, delay_us: int) -> None:
        self.src_sw = src_sw
        self.src_port = src_port
        self.dst_sw = dst_sw
        self.dst_port = dst_port
        self.delay_us = delay_us
        self.fault: FaultMode = FaultMode.HEALTHY


class RingLink:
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


# ---------------------------------------------------------------------------
# Host
# ---------------------------------------------------------------------------

class Host:
    def __init__(self, name: str, mac: str, switch: "Switch", sim: Simulator) -> None:
        self.name = name
        self.mac = mac
        self.switch = switch
        self.sim = sim
        # Tracking per-source: list of (rx_time_us, seq)
        self.rx_records: Dict[str, List[Tuple[int, int]]] = {}
        self.seen_seqs: Dict[str, Set[int]] = {}
        self.duplicates: Dict[str, int] = {}
        self.sent_seqs: Dict[str, List[Tuple[int, int]]] = {}

    def send_data(self, dst_host: "Host", seq: int) -> None:
        self.sent_seqs.setdefault(dst_host.name, []).append((self.sim.now_us, seq))
        frame = Frame(
            ftype=FrameType.DATA,
            src_mac=self.mac,
            dst_mac=dst_host.mac,
            hop_limit=DEFAULT_HOP_LIMIT,
            seq=seq,
            src_host=self.name,
            dst_host=dst_host.name,
            tx_time_us=self.sim.now_us,
        )
        self.sim.schedule(1, lambda: self.switch.receive_from_host(frame))

    def receive_data(self, frame: Frame) -> None:
        if frame.dst_mac != self.mac:
            return
        src = frame.src_host
        seen = self.seen_seqs.setdefault(src, set())
        if frame.seq in seen:
            self.duplicates[src] = self.duplicates.get(src, 0) + 1
        else:
            seen.add(frame.seq)
        self.rx_records.setdefault(src, []).append((self.sim.now_us, frame.seq))


# ---------------------------------------------------------------------------
# Switch
# ---------------------------------------------------------------------------

class Switch:
    def __init__(self, name: str, sim: Simulator, is_manager: bool = False) -> None:
        self.name = name
        self.sim = sim
        self.is_manager = is_manager
        self.powered_on: bool = True
        self.boot_gen: int = 0

        self.ports: Dict[str, PortState] = {
            "RING_A": PortState.FORWARDING,
            "RING_B": PortState.BLOCKED if is_manager else PortState.FORWARDING,
            "HOST": PortState.FORWARDING,
        }
        self.links: Dict[str, RingLink] = {}
        self.host: Optional[Host] = None

        # MAC table: mac -> (port_name, last_seen_us)
        self.mac_table: Dict[str, Tuple[str, int]] = {}

        # Per-port failure detection & recovery state
        self.port_failed: Dict[str, bool] = {"RING_A": False, "RING_B": False}
        self.last_hb_rx: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.los_timer_gen: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.hb_timeout_gen: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.flap_damp_gen: Dict[str, int] = {"RING_A": 0, "RING_B": 0}
        self.port_ready_for_restore: Dict[str, bool] = {"RING_A": False, "RING_B": False}

        # Control frame deduplication: (origin_sw, ctrl_seq)
        self.seen_ctrl: Set[Tuple[str, int]] = set()
        self.ctrl_seq: int = 0

        # Manager state
        self.active_faults: Set[Tuple[str, str]] = set()
        self.partitioned: bool = False
        self.manager_port_oscillations: int = 0
        self.last_manager_block_state: PortState = self.ports["RING_B"]

    def start(self) -> None:
        gen = self.boot_gen
        for p in ("RING_A", "RING_B"):
            self.last_hb_rx[p] = self.sim.now_us
            self._schedule_heartbeat_tx(p, gen)
            self._schedule_heartbeat_check(p, gen)

    # --- Power management ---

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
        # Notify peers of LOS on both ring links
        for p, link in self.links.items():
            peer, peer_port = link.get_peer(self.name)
            peer.on_physical_los_start(peer_port)

    def power_on(self) -> None:
        if self.powered_on:
            return
        self.powered_on = True
        self.boot_gen += 1
        self.mac_table.clear()
        self.seen_ctrl.clear()
        # Restarted switch starts with ring ports BLOCKED until safe
        self.ports["RING_A"] = PortState.BLOCKED
        self.ports["RING_B"] = PortState.BLOCKED
        self.ports["HOST"] = PortState.FORWARDING
        for p in ("RING_A", "RING_B"):
            self.port_failed[p] = True
            self.port_ready_for_restore[p] = False
            self.last_hb_rx[p] = self.sim.now_us
        self.sim.log(f"{self.name}: POWER ON (ring ports BLOCKED)")
        self.start()
        # Peers will see heartbeats resume and start their 500ms flap-damp,
        # and this switch also checks its own links
        for p, link in self.links.items():
            peer, peer_port = link.get_peer(self.name)
            if peer.powered_on and link.get_dir(peer.name).fault == FaultMode.HEALTHY:
                self.on_physical_signal_restored(p)
            if peer.powered_on and link.get_dir(self.name).fault == FaultMode.HEALTHY:
                peer.on_physical_signal_restored(peer_port)

    # --- Physical layer events (called by Simulator/Link) ---

    def on_physical_los_start(self, port: str) -> None:
        if not self.powered_on:
            return
        self.los_timer_gen[port] += 1
        gen = self.los_timer_gen[port]
        boot = self.boot_gen
        # Cancel any pending flap-damp restoration
        self.flap_damp_gen[port] += 1
        self.port_ready_for_restore[port] = False

        def check_los() -> None:
            if not self.powered_on or self.boot_gen != boot or self.los_timer_gen[port] != gen:
                return
            self._declare_port_failed(port, reason="LOS")

        self.sim.schedule(LOS_DETECT_US, check_los)

    def on_physical_signal_restored(self, port: str) -> None:
        if not self.powered_on:
            return
        # Cancel LOS timer
        self.los_timer_gen[port] += 1
        # Start 500 ms flap-damping timer
        self._start_flap_damp(port)

    def _start_flap_damp(self, port: str) -> None:
        self.flap_damp_gen[port] += 1
        gen = self.flap_damp_gen[port]
        boot = self.boot_gen

        def on_stable() -> None:
            if not self.powered_on or self.boot_gen != boot or self.flap_damp_gen[port] != gen:
                return
            link = self.links[port]
            d_in = link.get_dir(link.get_peer(self.name)[0].name)
            if d_in.fault != FaultMode.HEALTHY or not link.get_peer(self.name)[0].powered_on:
                return
            if self.sim.now_us - self.last_hb_rx[port] > HEARTBEAT_TIMEOUT_US:
                return
            self.port_failed[port] = False
            self.port_ready_for_restore[port] = True
            self.sim.log(f"{self.name}: {port} stable for 500ms, ready for restore")
            if self.is_manager:
                self._manager_try_restore(link.link_id)
            else:
                self._send_control_both_ways(
                    FrameType.LINK_UP_READY,
                    link_id=link.link_id,
                    target_sw=self.name,
                    target_port=port,
                )

        self.sim.schedule(FLAP_DAMP_US, on_stable)

    # --- Heartbeats ---

    def _schedule_heartbeat_tx(self, port: str, boot: int) -> None:
        def tx() -> None:
            if not self.powered_on or self.boot_gen != boot:
                return
            if port in self.links:
                hb = Frame(
                    ftype=FrameType.HEARTBEAT,
                    src_mac=self.name,
                    dst_mac="PEER",
                    hop_limit=2,
                    tx_time_us=self.sim.now_us,
                )
                self._send_on_ring_port(port, hb)
            self.sim.schedule(HEARTBEAT_INTERVAL_US, tx)

        self.sim.schedule(HEARTBEAT_INTERVAL_US, tx)

    def _schedule_heartbeat_check(self, port: str, boot: int) -> None:
        def check() -> None:
            if not self.powered_on or self.boot_gen != boot:
                return
            if not self.port_failed[port]:
                elapsed = self.sim.now_us - self.last_hb_rx[port]
                if elapsed >= HEARTBEAT_TIMEOUT_US:
                    self._declare_port_failed(port, reason="HB_TIMEOUT")
            self.sim.schedule(HEARTBEAT_INTERVAL_US, check)

        self.sim.schedule(HEARTBEAT_INTERVAL_US, check)

    # --- Failure handling ---

    def _declare_port_failed(self, port: str, reason: str) -> None:
        if self.port_failed[port]:
            return
        self.port_failed[port] = True
        self.port_ready_for_restore[port] = False
        self.flap_damp_gen[port] += 1
        self.ports[port] = PortState.DOWN
        self.mac_table.clear()
        link = self.links[port]
        self.sim.log(f"{self.name}: {port} FAILED ({reason}) on link {link.link_id}")

        if self.is_manager:
            self._manager_on_link_down(link.link_id)

        # Send LINK_DOWN both ways, repeated every 5 ms while fault lasts
        boot = self.boot_gen

        def repeat_link_down() -> None:
            if not self.powered_on or self.boot_gen != boot or not self.port_failed[port]:
                return
            self._send_control_both_ways(FrameType.LINK_DOWN, link_id=link.link_id)
            self.sim.schedule(LINK_DOWN_REPEAT_US, repeat_link_down)

        self._send_control_both_ways(FrameType.LINK_DOWN, link_id=link.link_id)
        self.sim.schedule(LINK_DOWN_REPEAT_US, repeat_link_down)

    # --- Manager logic ---

    def _set_manager_ring_b(self, new_state: PortState) -> None:
        if not self.is_manager:
            return
        if self.ports["RING_B"] != new_state:
            self.ports["RING_B"] = new_state
            if new_state != self.last_manager_block_state:
                self.manager_port_oscillations += 1
                self.last_manager_block_state = new_state

    def _manager_on_link_down(self, link_id: Tuple[str, str]) -> None:
        if not self.is_manager:
            return
        is_new = link_id not in self.active_faults
        self.active_faults.add(link_id)
        if len(self.active_faults) >= 2 and not self.partitioned:
            self.partitioned = True
            self.sim.log(f"{self.name}: PARTITIONED (faults: {sorted(self.active_faults)})")
        if is_new:
            # Unblock RING_B if it was blocked and not itself failed
            if not self.port_failed["RING_B"] and self.ports["RING_B"] == PortState.BLOCKED:
                self._set_manager_ring_b(PortState.FORWARDING)
                self.sim.log(f"{self.name}: UNBLOCKED RING_B -> FORWARDING")
            self.mac_table.clear()
            self._send_control_both_ways(FrameType.FLUSH_MAC)

    def _manager_try_restore(self, link_id: Tuple[str, str]) -> None:
        if not self.is_manager:
            return
        # Block RING_B BEFORE allowing repaired link to forward data
        if not self.port_failed["RING_B"]:
            self._set_manager_ring_b(PortState.BLOCKED)
            self.sim.log(f"{self.name}: BLOCKED RING_B before restoring {link_id}")
        self.active_faults.discard(link_id)
        if len(self.active_faults) < 2:
            self.partitioned = False
        self.mac_table.clear()
        self._send_control_both_ways(FrameType.FLUSH_MAC)
        self._send_control_both_ways(FrameType.ALLOW_FORWARD, link_id=link_id)

    # --- Control frame helpers ---

    def _send_control_both_ways(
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
                self._send_on_ring_port(p, f)

    def _send_on_ring_port(self, port: str, frame: Frame) -> None:
        if not self.powered_on:
            return
        # Control frames can use BLOCKED ports, but not DOWN ports (except HEARTBEAT)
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

    # --- Frame reception & forwarding ---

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
                self._start_flap_damp(in_port)
            return

        if frame.ftype != FrameType.DATA:
            self._handle_control(in_port, frame)
            return

        # DATA frame: drop if ingress port is not FORWARDING
        if self.ports[in_port] != PortState.FORWARDING:
            return
        self._learn_mac(frame.src_mac, in_port)
        self._forward_data(in_port, frame)

    def _handle_control(self, in_port: str, frame: Frame) -> None:
        key = (frame.origin_sw, frame.ctrl_seq)
        if key in self.seen_ctrl:
            return
        self.seen_ctrl.add(key)

        if frame.ftype == FrameType.LINK_DOWN and frame.link_id is not None:
            # Far-end of a one-way failure also blocks its port on that link
            for p, link in self.links.items():
                if link.link_id == frame.link_id and not self.port_failed[p]:
                    self.port_failed[p] = True
                    self.ports[p] = PortState.BLOCKED
                    self.mac_table.clear()
                    self.sim.log(f"{self.name}: {p} BLOCKED via LINK_DOWN for {frame.link_id}")
            if self.is_manager:
                self._manager_on_link_down(frame.link_id)

        elif frame.ftype == FrameType.FLUSH_MAC:
            self.mac_table.clear()

        elif frame.ftype == FrameType.LINK_UP_READY and frame.link_id is not None:
            if self.is_manager:
                self._manager_try_restore(frame.link_id)

        elif frame.ftype == FrameType.ALLOW_FORWARD and frame.link_id is not None:
            for p, link in self.links.items():
                if link.link_id == frame.link_id and not self.port_failed[p]:
                    if self.is_manager and p == "RING_B":
                        continue
                    if self.ports[p] != PortState.FORWARDING:
                        self.ports[p] = PortState.FORWARDING
                        self.sim.log(f"{self.name}: {p} -> FORWARDING (restored {frame.link_id})")

        # Forward control frame out the other ring port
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
            self._send_on_ring_port(other, fwd)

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
            ftype=FrameType.DATA,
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

        # Flood to all other FORWARDING ports
        for p in ("RING_A", "RING_B", "HOST"):
            if p != in_port and self.ports[p] == PortState.FORWARDING:
                self._egress_data(p, fwd)

    def _egress_data(self, port: str, frame: Frame) -> None:
        if port == "HOST":
            if self.host is not None:
                self.sim.schedule(1, lambda: self.host.receive_data(frame))  # type: ignore
        else:
            self._send_on_ring_port(port, frame)


# ---------------------------------------------------------------------------
# Ring Topology & Traffic Generator
# ---------------------------------------------------------------------------

class RingNetwork:
    def __init__(self, num_switches: int = DEFAULT_NUM_SWITCHES, delay_us: int = DEFAULT_LINK_DELAY_US, seed: int = 42) -> None:
        if num_switches < 3:
            raise ValueError("Minimum 3 switches required for a ring")
        self.sim = Simulator(seed=seed)
        self.switches: List[Switch] = []
        self.hosts: List[Host] = []
        self.links: List[RingLink] = []

        for i in range(num_switches):
            sw = Switch(f"SW{i + 1}", self.sim, is_manager=(i == 0))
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
                link.sw_b.on_physical_los_start(link.port_b)
            elif mode == FaultMode.HEALTHY:
                link.sw_b.on_physical_signal_restored(link.port_b)
        if direction in ("BOTH", "B_TO_A"):
            link.b_to_a.fault = mode
            if mode == FaultMode.LOS:
                link.sw_a.on_physical_los_start(link.port_a)
            elif mode == FaultMode.HEALTHY:
                link.sw_a.on_physical_signal_restored(link.port_a)

    def start_traffic(self, end_us: int, active_hosts: Optional[List[Host]] = None) -> None:
        targets = active_hosts if active_hosts is not None else self.hosts
        seq_counter = 0

        def send_burst() -> None:
            nonlocal seq_counter
            if self.sim.now_us >= end_us:
                return
            seq_counter += 1
            for src in targets:
                if not src.switch.powered_on:
                    continue
                for dst in targets:
                    if src is not dst and dst.switch.powered_on:
                        src.send_data(dst, seq_counter)
            self.sim.schedule(TRAFFIC_INTERVAL_US, send_burst)

        self.sim.schedule(TRAFFIC_INTERVAL_US, send_burst)


# ---------------------------------------------------------------------------
# Measurement Helpers
# ---------------------------------------------------------------------------

def measure_traffic(
    hosts: List[Host],
    window_start_us: int = 0,
    window_end_us: Optional[int] = None,
) -> Tuple[int, int, int]:
    """Return (max_outage_us, total_lost, total_duplicates) across host pairs."""
    max_gap = 0
    total_dups = 0
    total_lost = 0

    for dst in hosts:
        for src in hosts:
            if src is dst:
                continue
            total_dups += dst.duplicates.get(src.name, 0)
            sent = [
                (t, s) for t, s in src.sent_seqs.get(dst.name, [])
                if t >= window_start_us and (window_end_us is None or t <= window_end_us)
            ]
            if not sent:
                continue
            rx = [
                (t, s) for t, s in dst.rx_records.get(src.name, [])
                if t >= window_start_us and (window_end_us is None or t <= window_end_us)
            ]
            rx_seqs = {s for _, s in rx}
            lost = sum(1 for _, s in sent if s not in rx_seqs)
            total_lost += lost

            if len(rx) >= 2:
                times = sorted(t for t, _ in rx)
                for i in range(1, len(times)):
                    gap = times[i] - times[i - 1]
                    if gap > max_gap:
                        max_gap = gap
            elif len(rx) == 0 and sent:
                max_gap = max(max_gap, sent[-1][0] - sent[0][0])

    return max_gap, total_lost, total_dups


# ---------------------------------------------------------------------------
# Test Scenarios
# ---------------------------------------------------------------------------

@dataclass
class ScenarioResult:
    name: str
    passed: bool
    outage_ms: float
    lost: int
    dups: int
    detail: str


def run_scenario_1_healthy() -> ScenarioResult:
    net = RingNetwork(seed=1)
    net.start_traffic(50 * MS)
    net.sim.run_until(50 * MS)
    gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS)
    ok = (
        net.sim.hop_limit_exceeded == 0
        and dups == 0
        and lost == 0
        and gap <= 1 * MS
    )
    return ScenarioResult("1. Healthy ring", ok, gap / MS, lost, dups, "all pairs ok")


def run_scenario_2_cable_cut_all_links() -> Tuple[ScenarioResult, List[Tuple[int, str]]]:
    worst_gap = 0
    total_lost = 0
    total_dups = 0
    saved_timeline: List[Tuple[int, str]] = []

    for idx in range(DEFAULT_NUM_SWITCHES):
        net = RingNetwork(seed=10 + idx)
        if idx == 1:
            net.sim.record_timeline = True
        net.start_traffic(60 * MS)
        net.sim.schedule(20 * MS, lambda i=idx, n=net: n.set_link_fault(i, FaultMode.LOS, "BOTH"))
        net.sim.run_until(60 * MS)
        if idx == 1:
            saved_timeline = net.sim.timeline
        gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS)
        worst_gap = max(worst_gap, gap)
        total_lost += lost
        total_dups += dups
        if net.sim.hop_limit_exceeded > 0:
            return ScenarioResult("2. Cable cut (all links)", False, worst_gap / MS, total_lost, total_dups, "hop limit exceeded"), saved_timeline

    ok = worst_gap < 10 * MS and total_dups == 0
    return ScenarioResult("2. Cable cut (all links)", ok, worst_gap / MS, total_lost, total_dups, f"worst={worst_gap/MS:.2f}ms"), saved_timeline


def run_scenario_3_silent_and_one_way() -> ScenarioResult:
    worst_gap = 0
    total_lost = 0
    total_dups = 0

    for mode, direction in [
        (FaultMode.SILENT, "BOTH"),
        (FaultMode.SILENT, "A_TO_B"),
        (FaultMode.SILENT, "B_TO_A"),
    ]:
        net = RingNetwork(seed=20)
        net.start_traffic(80 * MS)
        net.sim.schedule(20 * MS, lambda m=mode, d=direction, n=net: n.set_link_fault(2, m, d))
        net.sim.run_until(80 * MS)
        gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS)
        worst_gap = max(worst_gap, gap)
        total_lost += lost
        total_dups += dups
        if net.sim.hop_limit_exceeded > 0:
            return ScenarioResult("3. Silent & one-way", False, worst_gap / MS, total_lost, total_dups, "hop limit exceeded")

    ok = worst_gap < 20 * MS and total_dups == 0
    return ScenarioResult("3. Silent & one-way", ok, worst_gap / MS, total_lost, total_dups, "all 3 modes < 20ms")


def run_scenario_4_repair() -> ScenarioResult:
    net = RingNetwork(seed=30)
    net.start_traffic(700 * MS)
    net.sim.schedule(20 * MS, lambda: net.set_link_fault(1, FaultMode.LOS, "BOTH"))
    net.sim.schedule(60 * MS, lambda: net.set_link_fault(1, FaultMode.HEALTHY, "BOTH"))
    net.sim.run_until(700 * MS)
    gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS)
    ok = (
        net.sim.hop_limit_exceeded == 0
        and dups == 0
        and gap < 10 * MS
        and net.switches[0].ports["RING_B"] == PortState.BLOCKED
    )
    return ScenarioResult("4. Repair (flap damp)", ok, gap / MS, lost, dups, "no loop, RING_B blocked")


def run_scenario_5_flapping() -> ScenarioResult:
    net = RingNetwork(seed=40)
    net.start_traffic(600 * MS)
    # Flap link 2 every 50 ms (shorter than 500 ms damp)
    for t_ms in range(20, 400, 100):
        net.sim.schedule(t_ms * MS, lambda: net.set_link_fault(2, FaultMode.LOS, "BOTH"))
        net.sim.schedule((t_ms + 40) * MS, lambda: net.set_link_fault(2, FaultMode.HEALTHY, "BOTH"))
    net.sim.run_until(600 * MS)
    gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS)
    osc = net.switches[0].manager_port_oscillations
    # Manager unblocks once on initial fault, should not oscillate during flapping
    ok = net.sim.hop_limit_exceeded == 0 and osc <= 1 and dups == 0
    return ScenarioResult("5. Flapping link", ok, gap / MS, lost, dups, f"mgr oscillations={osc}")


def run_scenario_6_non_manager_restart() -> ScenarioResult:
    net = RingNetwork(seed=50)
    surviving = [h for h in net.hosts if h.name != "H3"]
    net.start_traffic(700 * MS, active_hosts=surviving)
    net.sim.schedule(20 * MS, lambda: net.switches[2].power_off())
    net.sim.schedule(60 * MS, lambda: net.switches[2].power_on())
    net.sim.run_until(700 * MS)
    gap, lost, dups = measure_traffic(surviving, window_start_us=5 * MS)
    ok = net.sim.hop_limit_exceeded == 0 and dups == 0 and gap < 20 * MS
    return ScenarioResult("6. Non-mgr restart", ok, gap / MS, lost, dups, "surviving hosts ok")


def run_scenario_7_manager_restart() -> ScenarioResult:
    net = RingNetwork(seed=60)
    surviving = [h for h in net.hosts if h.name != "H1"]
    net.start_traffic(700 * MS, active_hosts=surviving)
    net.sim.schedule(20 * MS, lambda: net.switches[0].power_off())
    net.sim.schedule(60 * MS, lambda: net.switches[0].power_on())
    net.sim.run_until(700 * MS)
    gap, lost, dups = measure_traffic(surviving, window_start_us=5 * MS)
    ok = net.sim.hop_limit_exceeded == 0 and dups == 0 and gap < 20 * MS
    return ScenarioResult("7. Manager restart", ok, gap / MS, lost, dups, "no loop on return")


def run_scenario_8_double_fault() -> ScenarioResult:
    net = RingNetwork(seed=70)
    # Cut link 0 (SW1-SW2) and link 3 (SW4-SW5) -> segments: {SW1,SW6,SW5} and {SW2,SW3,SW4}
    seg_a = [net.hosts[0], net.hosts[4], net.hosts[5]]
    seg_b = [net.hosts[1], net.hosts[2], net.hosts[3]]
    net.sim.schedule(20 * MS, lambda: net.set_link_fault(0, FaultMode.LOS, "BOTH"))
    net.sim.schedule(25 * MS, lambda: net.set_link_fault(3, FaultMode.LOS, "BOTH"))
    net.start_traffic(100 * MS, active_hosts=seg_a)
    net.start_traffic(100 * MS, active_hosts=seg_b)
    net.sim.run_until(100 * MS)
    gap_a, lost_a, dups_a = measure_traffic(seg_a, window_start_us=35 * MS)
    gap_b, lost_b, dups_b = measure_traffic(seg_b, window_start_us=35 * MS)
    gap = max(gap_a, gap_b)
    ok = (
        net.sim.hop_limit_exceeded == 0
        and net.switches[0].partitioned
        and gap < 10 * MS
        and (dups_a + dups_b) == 0
    )
    return ScenarioResult("8. Double fault", ok, gap / MS, lost_a + lost_b, dups_a + dups_b, "PARTITIONED=True")


def main() -> int:
    r1 = run_scenario_1_healthy()
    r2, timeline = run_scenario_2_cable_cut_all_links()
    r3 = run_scenario_3_silent_and_one_way()
    r4 = run_scenario_4_repair()
    r5 = run_scenario_5_flapping()
    r6 = run_scenario_6_non_manager_restart()
    r7 = run_scenario_7_manager_restart()
    r8 = run_scenario_8_double_fault()

    results = [r1, r2, r3, r4, r5, r6, r7, r8]

    print("=== Event Timeline: Scenario 2 (Cable Cut on Link 1: SW2-SW3) ===")
    for t_us, msg in timeline:
        print(f"  {t_us / 1000:7.3f} ms | {msg}")

    print("\n=== Test Results ===")
    print(f"{'Scenario':<25} | {'Status':<6} | {'Outage (ms)':>11} | {'Lost':>6} | {'Dups':>6} | {'Detail'}")
    print("-" * 80)
    all_ok = True
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        if not r.passed:
            all_ok = False
        print(f"{r.name:<25} | {status:<6} | {r.outage_ms:11.3f} | {r.lost:6d} | {r.dups:6d} | {r.detail}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
