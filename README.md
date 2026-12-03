# TetherFlow

Run large language models on hardware you already own — by splitting a model across your laptop and an Android phone over USB.

A 14B model needs ~8.5 GB of RAM, more than most student laptops can spare. TetherFlow splits the model by layers: the laptop runs the first layers on its GPU and CPU, and an old Android phone runs the rest in its RAM, connected over a wired USB cable with llama.cpp RPC. No root, no custom ROM, no cloud, fully offline.

## Features

- **Layer-wise split** across laptop GPU, laptop CPU, and phone RAM/CPU
- **Smart planner** — reads the model's GGUF header, probes real RAM/VRAM on both devices, and writes the split (or refuses, with a plain-English reason)
- **GPU-aware** — uses GPU + CPU + phone when a GPU is present, CPU + phone otherwise
- **Mock mode** — plan and test without any hardware (`TETHERFLOW_MOCK=1`)
- **Fail-fast errors** — every error is `TF-<MODULE>-<NNN>` with what to do about it

## Requirements

- Python 3.14+
- A Windows/Linux laptop with [llama.cpp](https://github.com/ggml-org/llama.cpp) (b12887)
- An Android phone (arm64, Android 8+) with USB Debugging enabled
- ADB (Android platform-tools)

## Installation

```powershell
git clone https://github.com/Kn8-xd/TetherFlow.git
cd tetherflow
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## License

MIT — see [LICENSE](LICENSE).
