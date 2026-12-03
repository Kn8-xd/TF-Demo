# mock/

Deterministic mock devices for testing without hardware. The mock returns
the real Module 0 numbers (laptop 15.6 GB total / 11.1 GB free, phone
8 GB / 4.57 GB free) so the planner and orchestrator behave the same in
mock as on real hardware.

## Public interface

- `get_mock_devices()` — `[laptop, phone]` as `DeviceStatus`.
- `get_mock_devices_chaos()` — same devices under load: laptop free
  9.8 GB with a browser warning, phone free 3.9 GB, temp 48.5C.
- `get_mock_latency_ms()` — seeded latency, 50–150 ms.
- `get_mock_split_plan()` — a 24B `fits_split` plan (GPU 10 + CPU 10
  + phone 12 layers).
- `get_mock_metrics()` — a mock `Metrics` run (4.5 tok/s).
- Failure drills: `mock_unplug()`, `mock_kill_phone()`,
  `mock_overheat()` (phone 52.0C, over the 50C max).

## How to test

```powershell
$env:TETHERFLOW_MOCK = "1"
python tests\test_module1.py
python tetherflow.py fit --model 3B --mock
```

## How to swap

Replace `mock_devices.py` with a provider that returns the same
`DeviceStatus` / `SplitPlan` / `Metrics` contracts. Nothing else changes:
the mock is only read at the data-source layer, never in rendering, so
the planner, orchestrator, and (later) dashboard behave identically in
mock and live. Mock to live is one config change (`mode = "live"`).
