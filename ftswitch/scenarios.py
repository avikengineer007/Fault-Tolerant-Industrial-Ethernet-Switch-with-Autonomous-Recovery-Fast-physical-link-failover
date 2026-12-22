"""Demo scenarios and PASS/FAIL report."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from .config import DEFAULT_NUM_SWITCHES, MS
from .frames import FaultMode, PortState
from .network import RingNetwork
from .traffic import measure_traffic


@dataclass
class ScenarioResult:
    name: str
    passed: bool
    outage_ms: float
    lost: int
    dups: int
    detail: str


def run_scenario_1_healthy(recovery_enabled: bool = True) -> ScenarioResult:
    net = RingNetwork(seed=1, recovery_enabled=recovery_enabled)
    net.start_traffic(48 * MS)
    net.sim.run_until(50 * MS)
    gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS)
    ok = net.sim.hop_limit_exceeded == 0 and dups == 0 and lost == 0 and gap <= 1 * MS
    return ScenarioResult("1. Healthy ring", ok, gap / MS, lost, dups, "all pairs ok")


def run_scenario_2_cable_cut_all_links(
    recovery_enabled: bool = True,
) -> Tuple[ScenarioResult, List[Tuple[int, str]]]:
    worst_gap = 0
    total_lost = 0
    total_dups = 0
    saved_timeline: List[Tuple[int, str]] = []

    for idx in range(DEFAULT_NUM_SWITCHES):
        net = RingNetwork(seed=10 + idx, recovery_enabled=recovery_enabled)
        if idx == 1:
            net.sim.record_timeline = True
        net.start_traffic(60 * MS)
        net.sim.schedule(20 * MS, lambda i=idx, n=net: n.set_link_fault(i, FaultMode.LOS, "BOTH"))
        net.sim.run_until(60 * MS)
        if idx == 1:
            saved_timeline = net.sim.timeline
        gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS, window_end_us=59 * MS)
        worst_gap = max(worst_gap, gap)
        total_lost += lost
        total_dups += dups
        if net.sim.hop_limit_exceeded > 0:
            return (
                ScenarioResult("2. Cable cut (all links)", False, worst_gap / MS, total_lost, total_dups, "hop limit exceeded"),
                saved_timeline,
            )

    ok = worst_gap < 10 * MS and total_dups == 0
    return (
        ScenarioResult("2. Cable cut (all links)", ok, worst_gap / MS, total_lost, total_dups, f"worst={worst_gap / MS:.2f}ms"),
        saved_timeline,
    )


def run_scenario_3_silent_and_one_way(recovery_enabled: bool = True) -> ScenarioResult:
    worst_gap = 0
    total_lost = 0
    total_dups = 0

    for mode, direction in [
        (FaultMode.SILENT, "BOTH"),
        (FaultMode.SILENT, "A_TO_B"),
        (FaultMode.SILENT, "B_TO_A"),
    ]:
        net = RingNetwork(seed=20, recovery_enabled=recovery_enabled)
        net.start_traffic(80 * MS)
        net.sim.schedule(20 * MS, lambda m=mode, d=direction, n=net: n.set_link_fault(2, m, d))
        net.sim.run_until(80 * MS)
        gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS, window_end_us=79 * MS)
        worst_gap = max(worst_gap, gap)
        total_lost += lost
        total_dups += dups
        if net.sim.hop_limit_exceeded > 0:
            return ScenarioResult("3. Silent & one-way", False, worst_gap / MS, total_lost, total_dups, "hop limit exceeded")

    ok = worst_gap < 20 * MS and total_dups == 0
    return ScenarioResult("3. Silent & one-way", ok, worst_gap / MS, total_lost, total_dups, "all 3 modes < 20ms")


def run_scenario_4_repair(recovery_enabled: bool = True) -> ScenarioResult:
    net = RingNetwork(seed=30, recovery_enabled=recovery_enabled)
    net.start_traffic(700 * MS)
    net.sim.schedule(20 * MS, lambda: net.set_link_fault(1, FaultMode.LOS, "BOTH"))
    net.sim.schedule(60 * MS, lambda: net.set_link_fault(1, FaultMode.HEALTHY, "BOTH"))
    net.sim.run_until(700 * MS)
    gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS, window_end_us=699 * MS)
    ok = (
        net.sim.hop_limit_exceeded == 0
        and dups == 0
        and gap < 10 * MS
        and net.switches[0].ports["RING_B"] == PortState.BLOCKED
    )
    return ScenarioResult("4. Repair (flap damp)", ok, gap / MS, lost, dups, "no loop, RING_B blocked")


def run_scenario_5_flapping(recovery_enabled: bool = True) -> ScenarioResult:
    net = RingNetwork(seed=40, recovery_enabled=recovery_enabled)
    net.start_traffic(600 * MS)
    for t_ms in range(20, 400, 100):
        net.sim.schedule(t_ms * MS, lambda: net.set_link_fault(2, FaultMode.LOS, "BOTH"))
        net.sim.schedule((t_ms + 40) * MS, lambda: net.set_link_fault(2, FaultMode.HEALTHY, "BOTH"))
    net.sim.run_until(600 * MS)
    gap, lost, dups = measure_traffic(net.hosts, window_start_us=5 * MS, window_end_us=599 * MS)
    osc = net.switches[0].manager.port_oscillations
    ok = net.sim.hop_limit_exceeded == 0 and osc <= 1 and dups == 0 and gap < 10 * MS
    return ScenarioResult("5. Flapping link", ok, gap / MS, lost, dups, f"mgr oscillations={osc}")


def run_scenario_6_non_manager_restart(recovery_enabled: bool = True) -> ScenarioResult:
    net = RingNetwork(seed=50, recovery_enabled=recovery_enabled)
    surviving = [h for h in net.hosts if h.name != "H3"]
    net.start_traffic(700 * MS, active_hosts=surviving)
    net.sim.schedule(20 * MS, lambda: net.switches[2].power_off())
    net.sim.schedule(60 * MS, lambda: net.switches[2].power_on())
    net.sim.run_until(700 * MS)
    gap, lost, dups = measure_traffic(surviving, window_start_us=5 * MS, window_end_us=699 * MS)
    ok = net.sim.hop_limit_exceeded == 0 and dups == 0 and gap < 20 * MS
    return ScenarioResult("6. Non-mgr restart", ok, gap / MS, lost, dups, "surviving hosts ok")


def run_scenario_7_manager_restart(recovery_enabled: bool = True) -> ScenarioResult:
    net = RingNetwork(seed=60, recovery_enabled=recovery_enabled)
    surviving = [h for h in net.hosts if h.name != "H1"]
    net.start_traffic(700 * MS, active_hosts=surviving)
    net.sim.schedule(20 * MS, lambda: net.switches[0].power_off())
    net.sim.schedule(60 * MS, lambda: net.switches[0].power_on())
    net.sim.run_until(700 * MS)
    gap, lost, dups = measure_traffic(surviving, window_start_us=5 * MS, window_end_us=699 * MS)
    ok = net.sim.hop_limit_exceeded == 0 and dups == 0 and gap < 20 * MS
    return ScenarioResult("7. Manager restart", ok, gap / MS, lost, dups, "no loop on return")


def run_scenario_8_double_fault(recovery_enabled: bool = True) -> ScenarioResult:
    net = RingNetwork(seed=70, recovery_enabled=recovery_enabled)
    seg_a = [net.hosts[0], net.hosts[4], net.hosts[5]]
    seg_b = [net.hosts[1], net.hosts[2], net.hosts[3]]
    net.sim.schedule(20 * MS, lambda: net.set_link_fault(0, FaultMode.LOS, "BOTH"))
    net.sim.schedule(25 * MS, lambda: net.set_link_fault(3, FaultMode.LOS, "BOTH"))
    net.start_traffic(100 * MS, active_hosts=seg_a)
    net.start_traffic(100 * MS, active_hosts=seg_b)
    net.sim.run_until(100 * MS)
    gap_a, lost_a, dups_a = measure_traffic(seg_a, window_start_us=35 * MS, window_end_us=99 * MS)
    gap_b, lost_b, dups_b = measure_traffic(seg_b, window_start_us=35 * MS, window_end_us=99 * MS)
    gap = max(gap_a, gap_b)
    ok = (
        net.sim.hop_limit_exceeded == 0
        and net.switches[0].manager.partitioned
        and gap < 10 * MS
        and (dups_a + dups_b) == 0
    )
    return ScenarioResult("8. Double fault", ok, gap / MS, lost_a + lost_b, dups_a + dups_b, "PARTITIONED=True")


def run_all_scenarios() -> Tuple[List[ScenarioResult], List[Tuple[int, str]]]:
    r1 = run_scenario_1_healthy()
    r2, timeline = run_scenario_2_cable_cut_all_links()
    r3 = run_scenario_3_silent_and_one_way()
    r4 = run_scenario_4_repair()
    r5 = run_scenario_5_flapping()
    r6 = run_scenario_6_non_manager_restart()
    r7 = run_scenario_7_manager_restart()
    r8 = run_scenario_8_double_fault()
    return [r1, r2, r3, r4, r5, r6, r7, r8], timeline
