# TetherFlow

**Your laptop doesn't have enough RAM for this model. Your phone, sitting on your desk, does.**

TetherFlow splits a large language model by layers across a laptop and an
Android phone over a USB cable. The laptop runs its layers on GPU/CPU; the
phone holds and computes the rest in its RAM, via llama.cpp RPC. No root, no
custom ROM, no app needed on most phones (auto companion APK fallback if the
phone's OS blocks shell sockets), no cloud — fully offline after one-time setup.

A 14B model at Q4 takes 8.37 GiB (8.99 GB) on disk plus KV/runtime overhead. Most student laptops can't spare that. An
old phone in a drawer has 4+ GB sitting idle. TetherFlow pools them.

## Measured, not claimed

On an HP Victus (RTX 4050 6 GB, 16 GB RAM) + Samsung Galaxy M51 (8 GB):

| What | Number |
|---|---|
| 3B split run (GPU 33 + phone 3 layers) | **10.95 tok/s median**, TTFT 0.43–0.94 s (`bench`) |
| 14B split + speculative decoding (GPU 24 + CPU 20 + phone 4) | **6.27 tok/s median** cool OnePlus Nord 4 (`4.65–5.49` warm), `5.77` Nord CE4, `5.01` Galaxy M51, `4.21` iQOO Z9; phone proof ~638–651 MB |
| 14B laptop-only + speculative decoding (GPU 24 + CPU 24) | **8.51 tok/s median** (`bench`, 0.5B draft pinned `CUDA0`) |
| `up` to first token (14B force-split + warm phone RPC cache) | **15.9–20.4 s** (~40 s cold uncached); 3B split **14.5–16.9 s** |
| `doctor` (12 checks, parallel) | **2.7–3.0 s** |
| Phone compute proof | M51 burned 31.24 CPU-seconds generating 50 tokens with 12/36 layers |

TetherFlow adds **capacity, not speed**: generation is bottlenecked by the
slowest device in the layer sequence. The win is running a model that
doesn't fit at all.

## How it works

1. **Planner** reads the model's GGUF header, probes real free RAM/VRAM on
   both devices, and computes a three-way split (GPU / laptop CPU / phone)
   that minimizes phone layers — or refuses, with a plain-English reason.
2. **Orchestrator** pushes a standalone `rpc-server` binary to the phone
   over ADB (no install, `/data/local/tmp`), forwards the port over USB,
   and starts `llama-server` with exactly the planner's split.
3. **Self-proof**: `up` reads the phone process's resident memory and
   prints how many MB of model weights the phone actually holds.
4. **Dashboard**: one offline HTML file — preflight checklist, live split
   map, instant tok/s, streaming chat, presenter mode, demo-safe toggle.

Every error is `TF-<MODULE>-<NNN>` with what to do about it. `down` cleans
up everything `up` started, including restoring the phone's stay-awake
setting.

## Requirements

- Windows or Linux laptop, Python **3.11+**
- Android phone (arm64, ~2018 or newer, 3–4 GB free RAM), USB cable,
  Developer Options + USB Debugging on
- llama.cpp **b12887** both sides (see [VERSIONS.md](VERSIONS.md) — the
  builds must match or the RPC protocol breaks)
- ADB (Android platform-tools)

## Setup

```powershell
git clone https://github.com/Kn8-xd/TetherFlow.git
cd TetherFlow
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Then place the big files (exact paths matter):

- `llama.cpp\llama-server.exe` — Windows b12887 build (CUDA if NVIDIA, else CPU)
- `llama-android\llama-b12887\ggml-rpc-server` + `.so` files — Android arm64 b12887
- `platform-tools\adb.exe`
- `models\Qwen2.5-3B-Instruct-Q4_K_M.gguf` — from
  [bartowski/Qwen2.5-3B-Instruct-GGUF](https://huggingface.co/bartowski/Qwen2.5-3B-Instruct-GGUF)

Step-by-step with download links: [TEAM_SETUP.md](TEAM_SETUP.md).

## Run

Double-click **`start.bat`** (backend + dashboard), or from a terminal:

```powershell
python tetherflow.py doctor          # 12 checks, ~3s
python tetherflow.py up --model 3B   # split across laptop + phone
python tetherflow.py bench           # fixed prompts, JSON evidence
python tetherflow.py down            # clean shutdown
```

Dashboard: `http://127.0.0.1:8000/` while the backend runs.
No phone handy? `TETHERFLOW_MOCK=1` runs the whole flow against a fake
phone; `up --dry-run` prints the plan and exact split, starting nothing.

## Troubleshooting

- **Phone not seen** — cable, USB Debugging on, tap *Allow* on the phone,
  then `platform-tools\adb.exe devices`. Two devices attached? Pin one:
  `[phone] serial` in `tetherflow.toml` or `TETHERFLOW_SERIAL`.
- **Model does not fit** — close browser tabs/apps (the dashboard's Free
  RAM tool lists what it would close first), or pick a smaller model.
- **Port busy** — `python tetherflow.py down --force`, then retry.
- **Partial model download** — `up` checks exact byte size for known
  models and tells you the expected size. Re-download; don't rename.

## Layout

`planner/` fit + split · `orchestrator/` up/down/doctor/bench ·
`backend/` FastAPI + dashboard · `contracts/` JSON schemas ·
`mock/` hardware-free mode · `tests/` hermetic suite (`python tests/run_all.py`)

Design rules: [ARCHITECTURE.md](ARCHITECTURE.md). Demo runbook:
[DEMO.md](DEMO.md).

## License

MIT — see [LICENSE](LICENSE).
