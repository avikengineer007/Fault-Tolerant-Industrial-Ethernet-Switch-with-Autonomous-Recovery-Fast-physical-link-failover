"""Unit tests for the fault-tolerant industrial Ethernet switch simulator."""

import random
import unittest

from ftswitch.config import MS
from ftswitch.frames import FaultMode
from ftswitch.network import RingNetwork
from ftswitch.scenarios import (
    run_scenario_1_healthy,
    run_scenario_2_cable_cut_all_links,
    run_scenario_3_silent_and_one_way,
    run_scenario_4_repair,
    run_scenario_5_flapping,
    run_scenario_6_non_manager_restart,
    run_scenario_7_manager_restart,
    run_scenario_8_double_fault,
)
from ftswitch.traffic import measure_traffic


class TestFailoverScenarios(unittest.TestCase):
    def test_01_healthy_ring(self) -> None:
        self.assertTrue(run_scenario_1_healthy().passed)

    def test_02_cable_cut_all_links(self) -> None:
        res, _ = run_scenario_2_cable_cut_all_links()
        self.assertTrue(res.passed, res.detail)

    def test_03_silent_and_one_way(self) -> None:
        res = run_scenario_3_silent_and_one_way()
        self.assertTrue(res.passed, res.detail)

    def test_04_repair(self) -> None:
        res = run_scenario_4_repair()
        self.assertTrue(res.passed, res.detail)

    def test_05_flapping(self) -> None:
        res = run_scenario_5_flapping()
        self.assertTrue(res.passed, res.detail)

    def test_06_non_manager_restart(self) -> None:
        res = run_scenario_6_non_manager_restart()
        self.assertTrue(res.passed, res.detail)

    def test_07_manager_restart(self) -> None:
        res = run_scenario_7_manager_restart()
        self.assertTrue(res.passed, res.detail)

    def test_08_double_fault(self) -> None:
        res = run_scenario_8_double_fault()
        self.assertTrue(res.passed, res.detail)

    def test_random_fault_times_across_seeds(self) -> None:
        for seed in (101, 202, 303, 404, 505):
            rng = random.Random(seed)
            link_idx = rng.randrange(6)
            fault_time_ms = rng.randint(15, 35)
            net = RingNetwork(seed=seed)
            net.start_traffic(80 * MS)
            net.sim.schedule(fault_time_ms * MS, lambda i=link_idx, n=net: n.set_link_fault(i, FaultMode.LOS, "BOTH"))
            net.sim.run_until(80 * MS)
            gap, _, dups = measure_traffic(net.hosts, window_start_us=5 * MS, window_end_us=79 * MS)
            self.assertEqual(net.sim.hop_limit_exceeded, 0)
            self.assertEqual(dups, 0)
            self.assertLess(gap, 10 * MS, f"seed={seed} link={link_idx} gap={gap}")

    def test_failover_fails_when_recovery_disabled(self) -> None:
        res2, _ = run_scenario_2_cable_cut_all_links(recovery_enabled=False)
        self.assertFalse(res2.passed, "Cable cut should fail when recovery is disabled")
        res3 = run_scenario_3_silent_and_one_way(recovery_enabled=False)
        self.assertFalse(res3.passed, "Silent failure should fail when recovery is disabled")


if __name__ == "__main__":
    unittest.main()
