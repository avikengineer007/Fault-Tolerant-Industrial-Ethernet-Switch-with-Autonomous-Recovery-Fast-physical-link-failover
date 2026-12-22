"""Deterministic discrete-event simulator with virtual microsecond clock."""

from __future__ import annotations

import heapq
import random
from typing import Callable, List, Tuple


class Simulator:
    """Discrete-event simulator using a min-heap priority queue."""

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
