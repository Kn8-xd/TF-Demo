# Contracts — TetherFlow v1.0

Single source of truth: contracts/models.py (Pydantic).
JSON Schemas in this folder are generated from it — never edit them by hand.
Regenerate: python gen_schemas.py
Check sync: python check_schemas.py

## The 3 contracts

- **DeviceStatus** — one device (laptop or phone): RAM total/free/usable, CPU, temp, battery, connection, transport. Optional GPU fields: gpu_name, gpu_vram_total_gb, gpu_vram_free_gb, gpu_available.
- **SplitPlan** — how a model is split: model, total_layers, assignments (contiguous, sum = total), context_gb, total_est_gb. Assignments can be 3-way: gpu + cpu + phone, via compute field.
- **Metrics** — one run sample: tokens_per_sec (measured, never predicted), time_to_first_token_ms, per_device RAM/temp/layers, status.

## Rules

- All keys snake_case, all producers include schema_version: "1.0".
- Consumers ignore unknown fields, reject missing / major-version mismatch.
- v1.x is additive only — new fields must be optional. Renaming / removing / changing a type needs v2.0.
- Invariants are enforced in code: usable <= free <= total, layers contiguous + sum = total, total_est = assignments + context (±0.6GB), tokens_per_sec >= 0.
- Units are in field names: _gb, _ms, _c. Never guess.
- Mock data lives in mock/mock_devices.py with real Module 0 numbers. Fixtures live in 	ests/fixtures/.
