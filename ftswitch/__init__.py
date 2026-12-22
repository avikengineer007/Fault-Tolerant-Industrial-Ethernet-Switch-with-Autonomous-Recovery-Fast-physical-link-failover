"""Fault-Tolerant Industrial Ethernet Switch with Autonomous Recovery."""

from .network import RingNetwork
from .scenarios import run_all_scenarios

__all__ = ["RingNetwork", "run_all_scenarios"]
