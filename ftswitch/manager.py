"""Ring manager logic: failover, partition detection, and acknowledged restoration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Set, Tuple

from .frames import FrameType, PortState

if TYPE_CHECKING:
    from .switch import Switch


class RingManager:
    """Coordinates ring-wide recovery when attached to SW1."""

    def __init__(self, switch: "Switch") -> None:
        self.sw = switch
        self.active_faults: Set[Tuple[str, str]] = set()
        self.partitioned: bool = False
        self.port_oscillations: int = 0
        self.last_block_state: PortState = switch.ports["RING_B"]
        self.pending_restore_acks: Set[Tuple[str, str]] = set()

    def set_ring_b(self, new_state: PortState) -> None:
        if not self.sw.is_manager:
            return
        if self.sw.ports["RING_B"] != new_state:
            self.sw.ports["RING_B"] = new_state
            if new_state != self.last_block_state:
                self.port_oscillations += 1
                self.last_block_state = new_state

    def on_link_down(self, link_id: Tuple[str, str]) -> None:
        if not self.sw.is_manager or not self.sw.recovery_enabled:
            return
        is_new = link_id not in self.active_faults
        self.active_faults.add(link_id)
        if len(self.active_faults) >= 2 and not self.partitioned:
            self.partitioned = True
            self.sw.sim.log(f"{self.sw.name}: PARTITIONED (faults: {sorted(self.active_faults)})")
        if is_new:
            if not self.sw.port_failed["RING_B"] and self.sw.ports["RING_B"] == PortState.BLOCKED:
                self.set_ring_b(PortState.FORWARDING)
                self.sw.sim.log(f"{self.sw.name}: UNBLOCKED RING_B -> FORWARDING")
            self.sw.mac_table.clear()
            self.sw.send_control_both_ways(FrameType.FLUSH_MAC)

    def try_restore(self, link_id: Tuple[str, str]) -> None:
        if not self.sw.is_manager or not self.sw.recovery_enabled:
            return
        # Block RING_B BEFORE requesting restore acknowledgment
        if not self.sw.port_failed["RING_B"]:
            self.set_ring_b(PortState.BLOCKED)
            self.sw.sim.log(f"{self.sw.name}: BLOCKED RING_B before restoring {link_id}")
        self.pending_restore_acks.add(link_id)
        self.sw.send_control_both_ways(FrameType.PREPARE_RESTORE, link_id=link_id)

    def on_restore_ack(self, link_id: Tuple[str, str]) -> None:
        if not self.sw.is_manager or not self.sw.recovery_enabled:
            return
        if link_id not in self.pending_restore_acks:
            return
        self.pending_restore_acks.discard(link_id)
        self.active_faults.discard(link_id)
        if len(self.active_faults) < 2:
            self.partitioned = False
        self.sw.mac_table.clear()
        self.sw.send_control_both_ways(FrameType.FLUSH_MAC)
        self.sw.send_control_both_ways(FrameType.ALLOW_FORWARD, link_id=link_id)
