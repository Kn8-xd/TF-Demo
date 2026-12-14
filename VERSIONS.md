# Pinned versions

Everything below is pinned because the laptop and phone halves of
llama.cpp must speak the exact same RPC protocol. Mixing builds hangs
or corrupts generation.

| Piece | Version | Where it goes |
|---|---|---|
| llama.cpp (Windows) | b12887, CUDA build if NVIDIA GPU else CPU build | `llama.cpp/` (llama-server.exe inside) |
| llama.cpp (Android arm64) | b12887 | `llama-android/llama-b12887/` (ggml-rpc-server + .so files) or `android/bin/` |
| Python | 3.11+ (3.14 on the demo laptop) | `.venv/` |
| FastAPI / uvicorn / pydantic / psutil / gguf / httpx | see requirements.txt | `.venv/` |
| ADB | Android platform-tools, any recent | `platform-tools/adb.exe` |

## Models (exact filenames, do not rename)

| Model | File | Size (bytes) | Role |
|---|---|---|---|
| Qwen2.5-3B-Instruct Q4_K_M | `models/Qwen2.5-3B-Instruct-Q4_K_M.gguf` | 1,929,903,264 | test / portability |
| Qwen2.5-14B-Instruct Q4_K_M | `models/Qwen2.5-14B-Instruct-Q4_K_M.gguf` | 8,988,110,976 | demo primary |

Source: `bartowski/Qwen2.5-*-Instruct-GGUF` on Hugging Face.
`up` verifies the exact byte size before starting; a partial download
fails at the fit gate with the expected size in the message.
