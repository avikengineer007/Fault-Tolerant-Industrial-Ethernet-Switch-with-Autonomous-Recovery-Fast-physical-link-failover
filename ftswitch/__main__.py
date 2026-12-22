"""CLI entrypoint for `python -m ftswitch`."""

from __future__ import annotations

import sys

from .scenarios import run_all_scenarios


def main() -> int:
    results, timeline = run_all_scenarios()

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
