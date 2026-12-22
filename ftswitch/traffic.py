"""Traffic generation and receiver-side outage/loss/duplicate measurement."""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from .config import DEFAULT_HOP_LIMIT, TRAFFIC_INTERVAL_US
from .frames import Frame, FrameType
from .simulator import Simulator

if TYPE_CHECKING:
    from .switch import Switch


class Host:
    """End host attached to a switch's HOST port."""

    def __init__(self, name: str, mac: str, switch: "Switch", sim: Simulator) -> None:
        self.name = name
        self.mac = mac
        self.switch = switch
        self.sim = sim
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


def start_traffic(sim: Simulator, targets: List[Host], end_us: int) -> None:
    seq_counter = 0

    def send_burst() -> None:
        nonlocal seq_counter
        if sim.now_us >= end_us:
            return
        seq_counter += 1
        for src in targets:
            if not src.switch.powered_on:
                continue
            for dst in targets:
                if src is not dst and dst.switch.powered_on:
                    src.send_data(dst, seq_counter)
        sim.schedule(TRAFFIC_INTERVAL_US, send_burst)

    sim.schedule(TRAFFIC_INTERVAL_US, send_burst)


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

            end_t = window_end_us if window_end_us is not None else sent[-1][0]
            if len(rx) >= 2:
                times = sorted(t for t, _ in rx)
                for i in range(1, len(times)):
                    gap = times[i] - times[i - 1]
                    if gap > max_gap:
                        max_gap = gap
                # Also account for traffic that never resumes
                if end_t > times[-1]:
                    max_gap = max(max_gap, end_t - times[-1])
            elif len(rx) == 1:
                max_gap = max(max_gap, end_t - rx[0][0])
            else:
                max_gap = max(max_gap, sent[-1][0] - sent[0][0])

    return max_gap, total_lost, total_dups
