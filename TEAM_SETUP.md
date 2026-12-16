# TetherFlow — Team Setup Guide

For the team. If you can follow a recipe, you can run this. No coding needed — your job is to set it up, run it, and report what happens. You do everything yourself, start to end, using the links below.

## What is TetherFlow?

Your laptop can't fit a big AI model in RAM. TetherFlow borrows your phone's RAM over a USB cable so the model can run. The laptop does the fast work, the phone holds the extra layers. Everything runs offline on your own machines — no cloud, no internet needed after setup. The phone needs no root, and no app install on most phones (a small companion APK installs automatically only if the phone blocks shell sockets).

## What you need

- A Windows PC (Windows 10 or 11)
- Python 3.11 or newer (3.14 works) — download it from https://www.python.org/downloads/ and tick "Add Python to PATH" during install
- An Android phone (any phone from 2018 or newer, with 3–4 GB of free RAM) plus a USB cable
- About 10 GB of free disk space
- The project folder from the Drive link Ashrafullah shared (code only — you download the big files yourself below)

## Download the big files yourself

The project folder from Drive has only the code. The big files are too big for GitHub, so you download them yourself from the official sources. Download each one and put it in the exact place below — the folder names matter, because the program looks for these exact paths.

**Important:** the Windows file and the Android file must both be build **b12887** — the laptop and the phone talk to each other on that exact version, so don't mix a newer build on one side with b12887 on the other.

1. **llama.cpp for Windows (the engine), build b12887**
   - Go to: https://github.com/ggerganov/llama.cpp/releases/tag/b12887
   - Download the Windows file that matches your PC:
     - If your PC has an NVIDIA graphics card (GPU): the CUDA file (its name starts with `llama-b12887-bin-win-cuda-` and ends with `.zip`).
     - If your PC has no GPU (most of you): the CPU file (its name starts with `llama-b12887-bin-win-cpu-` and ends with `.zip`).
   - Extract the zip. Inside you'll see files like `llama-server.exe`. Copy ALL of those files into a new folder called `llama.cpp` inside the project folder. (So you end up with `llama.cpp\llama-server.exe`.)
   - The CPU build is slower than the CUDA one (the laptop does its layers on the processor instead of the graphics card), but it works — the program detects there's no GPU and splits the model between the laptop CPU and the phone.
2. **llama.cpp for Android (the phone server), build b12887**
   - Same page: https://github.com/ggerganov/llama.cpp/releases/tag/b12887
   - Download the Android file (its name starts with `llama-b12887-bin-android-arm64-` and ends with `.tar.gz`).
   - Extract it. Inside you'll see a folder called `llama-b12887`. Copy that whole folder into a new folder called `llama-android` inside the project. (So you end up with `llama-android\llama-b12887\ggml-rpc-server` and the `.so` files.)
   - Windows can't open a `.tar.gz` by just double-clicking it. Use 7-Zip (free, from https://www.7-zip.org/) — right-click the file, then 7-Zip, then Extract Here.
3. **platform-tools (ADB — the tool that talks to the phone)**
   - Download: https://dl.google.com/android/repository/platform-tools-latest-windows.zip
   - Extract the zip. Inside you'll see a folder called `platform-tools`. Copy that whole folder into the project folder. (So you end up with `platform-tools\adb.exe`.)
   - This is the step that lets your laptop see the phone. Without it, nothing works.
4. **The 3B test model**
   - Download: https://huggingface.co/bartowski/Qwen2.5-3B-Instruct-GGUF/resolve/main/Qwen2.5-3B-Instruct-Q4_K_M.gguf
   - This is about 1.9 GB, so it'll take a while. Create a folder called `models` inside the project folder and put the downloaded file in it. (So you end up with `models\Qwen2.5-3B-Instruct-Q4_K_M.gguf`.)
5. **The 14B model (the demo primary) + optional 0.5B draft (for `--spec`)** — `Qwen2.5-14B-Instruct-Q4_K_M.gguf` (8,988,110,976 bytes = 8.37 GiB / 8.99 GB) from `bartowski/Qwen2.5-14B-Instruct-GGUF` (copy from USB drive if already shared), and optionally `Qwen2.5-0.5B-Instruct-Q4_K_M.gguf` (~0.37 GiB) into `models\` if testing speculative decoding (`--spec`).

After all that, your project folder should look like this:

- `tetherflow.py`, `orchestrator/`, `planner/`, `contracts/`, `mock/`, `tetherflow.toml`, `requirements.txt`, `TEAM_SETUP.md` (the code, already from Drive)
- `llama.cpp\` (with `llama-server.exe` inside)
- `llama-android\llama-b12887\` (with `ggml-rpc-server` and the `.so` files inside)
- `platform-tools\` (with `adb.exe` inside)
- `models\` (with the 3B `.gguf` file inside)

## Setup (do these in order)

1. Download the project folder from the Drive link Ashrafullah shared, and put it somewhere easy to find (for example, your Desktop).
2. Download the big files (the section above) and put them in the right places.
3. Go into the folder:
   `cd <the path to the folder you downloaded>` (for example, `cd C:\Users\YourName\Desktop\tetherflow`)
4. Create a Python virtual environment (this keeps the project's packages separate from your system Python):
   `python -m venv .venv`
5. Activate it:
   `.\.venv\Scripts\Activate.ps1`
   (If PowerShell blocks it, run `Set-ExecutionPolicy -Scope Process RemoteSigned` first, then try again.)
6. Install the Python packages:
   `pip install -r requirements.txt`
7. On your phone: go to Settings, then About phone, then tap "Build number" 7 times. This turns on Developer options. Then go to Settings, then Developer options, and turn on "USB debugging". Plug the phone into the PC with the USB cable and tap "Allow" when the phone asks.
8. Check the phone is connected:
   `.\platform-tools\adb.exe devices`
   You should see your phone's serial number and the word "device". If it says "unauthorized", tap Allow on the phone and run the command again.

## Running it in VS Code (optional)

If you'd rather run it from VS Code instead of a plain terminal, it works the same — the commands don't change.

1. Open the project folder in VS Code: File → Open Folder → pick the project folder.
2. Open a terminal inside VS Code: Terminal → New Terminal (or press Ctrl+`). It should open in the project folder.
3. Activate the venv and run the commands exactly like in the Setup section above:
   `.\.venv\Scripts\Activate.ps1`
   `python tetherflow.py doctor`
   (and so on for `fit`, `up`, `down`, and `status`.)
4. If VS Code asks you to pick a Python interpreter, choose the one in the `.venv` folder (`.venv\Scripts\python.exe`). If it doesn't ask, don't worry about it — activating the venv in the terminal is enough.
5. Don't just press VS Code's "Run" button on `tetherflow.py` — the commands need arguments (like `up --model 3B`), so run them from the terminal instead.
6. The watchdog runs quietly in the background (no console popup needed) and exits when you run `down`. If your phone blocks shell sockets (some OnePlus/Motorola builds), `up` will automatically install `agent\TetherFlowAgent.apk` — just watch the phone screen and tap Install/Allow if prompted.

## What each command does

- `python tetherflow.py doctor` — Runs 12 health checks (Python, config, ADB, phone, temperature, ports, server, phone files, agent app, model, fit-params, logs). If it says 0 FAIL (advisory WARN on `agent app` or `fit-params` is normal on shell phones), you're good to go. Run this first whenever something seems wrong.
- `python tetherflow.py fit --model 3B` — Asks the planner: does the 3B model fit, and how will it be split? It prints the answer (fits on the laptop, fits split across laptop + phone, or doesn't fit) and the reason. This doesn't start anything — it's just a check.
- `python tetherflow.py up --model 3B` — Starts everything: checks the plan, runs laptop-only when it fits (add `--force-split` to force layers onto the phone over USB), starts `llama-server`, and proves the phone holds real weights (`proof: phone holds ... MB`). For the dashboard (model dropdown, live tok/s, chat), double-click `start.bat` and use http://127.0.0.1:8000/ — models can live in any folder via **+ Folder**. (14B takes ~30–60s to load — that's normal.)
- `python tetherflow.py down` — Stops everything the `up` command started and frees the ports. Always run this when you're done.
- `python tetherflow.py status` — Shows whether the stack is up or down.

## Your job as a tester

You're testing, not coding. Here's what helps most:

1. Run `doctor` — does it report 0 FAIL (`12/12 PASS` or `10-11/12 PASS` with `WARN` only on `agent app` / `fit-params`)? If not, copy the exact output and send it to Ashrafullah.
2. Run `.venv\Scripts\python.exe tetherflow.py up --model 14B --force-split --spec` (or `--model 3B --force-split`) — does it reach READY? How long did it take? Copy the full output.
3. Open the dashboard (start.bat → http://127.0.0.1:8000/) and ask the model a few questions in the built-in chat. Does it answer? Is it slow? Does it make sense?
4. Run `down` — does it say "down: clean"?
5. If anything fails, don't try to fix the code. Copy the exact error message (the full text) and send it to Ashrafullah along with what you were doing when it happened.

## Troubleshooting (common problems)

- **"No device found"** — the phone isn't connected or USB debugging is off. Check the cable, turn on USB debugging, tap Allow on the phone, then run `adb devices` again.
- **"Model does not fit"** — the model is too big for the free RAM right now. Close apps (especially the browser) to free RAM, then try again.
- **"Port 8080 in use"** — something else is already using that port. Run `down` first, or close the program using the port.
- **"Phone too hot"** — let the phone cool down for a few minutes, then try again. Don't run it with the phone in direct sunlight or under a pillow.
- **"File not found" for llama-server, the model, or adb** — a file is in the wrong place. Check the folder layout in the "Download the big files yourself" section: `llama-server.exe` must be in `llama.cpp\`, the model must be in `models\`, and `adb.exe` must be in `platform-tools\`.
- **The terminal opens in C:\WINDOWS\system32** — that's normal for a new tab. Run `cd <path to the project folder>` first, then activate the venv.
- **A new terminal tab forgets the venv** — the virtual environment only stays active in the tab where you activated it. Run the Activate command again in any new tab.

## Rules (so we don't break the submission)

- This Drive folder is our team working copy. The OFFICIAL repo (Kn8-xd/TetherFlow on GitHub) is separate and stays as-is until the final day — do not push anything there.
- The core code is Ashrafullah's. If you want to change something, talk to him first — don't edit the code directly.
- If you find a bug, report it (copy the error and what you did). That's the most useful contribution right now.
