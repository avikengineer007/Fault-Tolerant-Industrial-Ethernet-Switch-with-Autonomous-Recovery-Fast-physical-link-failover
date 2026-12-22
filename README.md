# Fault-Tolerant Industrial Ethernet Switch with Autonomous Recovery

A deterministic discrete-event simulation (Python 3.10+, standard library only) of an industrial Ethernet ring of switches that detect physical and silent link failures and restore communication autonomously without human intervention.

> **Note:** All timings in this project are simulated on a virtual microsecond clock, not measured on physical hardware. The ring-protection design is inspired by MRP (IEC 62439-2) and does not claim compliance.

## Architecture

```
        [H1]              [H2]              [H3]
         |                 |                 |
      (HOST)            (HOST)            (HOST)
  +----SW1----+     +----SW2----+     +----SW3----+
  |  (Mgr)    |=====|           |=====|           |
  +-----------+     +-----------+     +-----------+
     || (BLOCKED)                         ||
     ||                                   ||
  +-----------+     +-----------+     +-----------+
  |           |=====|           |=====|           |
  +----SW6----+     +----SW5----+     +----SW4----+
      (HOST)            (HOST)            (HOST)
         |                 |                 |
        [H6]              [H5]              [H4]
```

- **`ftswitch/config.py`**: All timings and limits (`1 ms` LOS, `1 ms` heartbeat, `3,200 us` 3-miss timeout, `5 ms` `LINK_DOWN` repeat, `500 ms` flap damping, `5 us` link delay).
- **`ftswitch/simulator.py`**: Virtual microsecond clock, `heapq` event queue, fixed RNG seed, hop-limit tracking.
- **`ftswitch/frames.py`**: `DATA`, `HEARTBEAT`, `LINK_DOWN`, `FLUSH_MAC`, `LINK_UP_READY`, `PREPARE_RESTORE`, `RESTORE_ACK`, and `ALLOW_FORWARD` frames.
- **`ftswitch/link.py`**: Full-duplex links with two independently failable directions (`HEALTHY`, `LOS`, `SILENT`).
- **`ftswitch/switch.py`**: 3-port switch (`RING_A`, `RING_B`, `HOST`) with MAC learning/aging/flush and `FORWARDING` / `BLOCKED` / `DOWN` port states.
- **`ftswitch/detection.py`**: Loss-of-signal (`1 ms`), heartbeat TX/RX, and `500 ms` flap-damping timers.
- **`ftswitch/manager.py`**: Ring manager (`SW1`) failover, `PARTITIONED` detection, and acknowledged restoration.
- **`ftswitch/network.py`**: Ring topology builder and fault injection.
- **`ftswitch/traffic.py`**: Sequenced `0.5 ms` traffic generator and receiver-side outage/loss/duplicate measurement.
- **`ftswitch/scenarios.py`**: 8 verification scenarios and PASS/FAIL table.

## How to Run

```bash
python -m ftswitch
python -m unittest discover -v
```

## Actual Results

| Scenario | Status | Outage (ms) | Lost | Dups | Detail |
| :--- | :--- | ---: | ---: | ---: | :--- |
| 1. Healthy ring | PASS | 0.500 | 0 | 0 | all pairs ok |
| 2. Cable cut (all links) | PASS | 2.010 | 360 | 0 | worst=2.01ms |
| 3. Silent & one-way | PASS | 4.020 | 318 | 0 | all 3 modes < 20ms |
| 4. Repair (flap damp) | PASS | 2.010 | 63 | 0 | no loop, RING_B blocked |
| 5. Flapping link | PASS | 2.010 | 72 | 0 | mgr oscillations=1 |
| 6. Non-mgr restart | PASS | 2.000 | 46 | 0 | surviving hosts ok |
| 7. Manager restart | PASS | 0.500 | 20 | 0 | no loop on return |
| 8. Double fault | PASS | 0.500 | 12 | 0 | PARTITIONED=True |

`python -m unittest discover -v`: **10 tests ran, OK**.

## Limitations

- Simulated virtual clock only; no real NIC/PHY hardware timing or jitter.
- Single-ring topology with `SW1` statically assigned as ring manager.
- Simplified MAC table without VLANs, QoS queues, or line-rate serialization delays.
