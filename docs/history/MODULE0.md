# TetherFlow — Module 0: Prerequisites & Installations

Ready for when he's back after dinner. One small step at a time, wait for each to click before the next. No big dumps.

Project: TetherFlow (was PocketPool) — laptop + M51 over USB, split LLM by layers with llama.cpp RPC. Solo build, HP Victus 16GB / i5-13420H / RTX 4050 6GB, ~60GB free storage. M51 8GB/128GB Snapdragon 730G.

## Exit check for Module 0
- `adb devices` shows the M51
- We know real free RAM: laptop ~10-11GB, phone ~4-5GB (not totals)
- Repo folder exists, Python venv works, git works
- Nothing else installed yet — no models, no NDK build, no code

## Step 0 — Make the folder (1 min)
On his Victus, in PowerShell:
```
mkdir C:\Users\<user>\Desktop\tetherflow
cd C:\Users\<user>\Desktop\tetherflow
```
Ask him to paste back the prompt line to confirm he's inside it.

## Step 1 — Check what's already there (2 min, no installs)
Run one at a time, paste back output:
```
py --version
git --version
node --version
npm --version
```
Expected: Python 3.14.2 (already known), git any recent version, node/npm if installed. If node is missing, install from nodejs.org LTS later — don't block Module 0 on it.

## Step 2 — Python venv for TetherFlow (2 min)
Inside `C:\Users\<user>\Desktop\tetherflow`:
```
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```
Success = prompt starts with `(.venv)`. If PowerShell blocks it, use the same fix as ai-first-class:
```
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```
Then activate again. Then:
```
python -m pip install psutil requests fastapi uvicorn
```
Paste back last lines. This is the only pip install in Module 0.

## Step 3 — ADB / platform-tools (5 min)
- Download Android platform-tools zip from Google (developer.android.com/tools/adb) — Windows zip.
- Extract to `C:\Users\<user>\Desktop\tetherflow\platform-tools\` — or `C:\platform-tools\` if he prefers, but keep it inside the project folder for portability to friend's laptop.
- Test:
```
.\platform-tools\adb.exe version
```
Success = prints Android Debug Bridge version. No PATH editing needed yet — use the full path.

## Step 4 — M51: USB debugging (3 min, on the phone)
On the M51, no root, no app install:
1. Settings > About phone > tap Build number 7 times → "You are now a developer"
2. Settings > Developer options > USB debugging ON
3. Plug M51 into Victus with a data cable (not charge-only — if `adb devices` shows nothing, try another cable/port first)
4. On phone popup "Allow USB debugging?" → tick Always allow → Allow
5. Keep phone charging, uncased, screen on for this first check.

## Step 5 — Prove ADB sees it (1 min)
In PowerShell, from the tetherflow folder:
```
.\platform-tools\adb.exe devices
```
Success = one line with a serial + `device` (not `unauthorized`, not empty).
If `unauthorized`: unplug, revoke authorizations in Developer options, replug, tap Allow again.
If empty: cable/port, try another USB port.

## Step 6 — Real free RAM, both machines (3 min)
Laptop (in venv PowerShell):
```
python -c "import psutil; print(f'Total: {psutil.virtual_memory().total/1024**3:.1f} GB, Available: {psutil.virtual_memory().available/1024**3:.1f} GB')"
```
Phone:
```
.\platform-tools\adb.exe shell cat /proc/meminfo | findstr MemAvailable
.\platform-tools\adb.exe shell getprop ro.product.model
.\platform-tools\adb.exe shell getprop ro.build.version.release
```
Record both numbers — these are the real budgets for the planner. Expected roughly: laptop available ~10-11GB, phone MemAvailable ~3.5-5GB. Do NOT use total RAM (16+8) for planning.

Also check M51 free storage:
```
.\platform-tools\adb.exe shell df -h /data | findstr /data
```

## Step 7 — Git init (2 min)
```
git init
```
Don't create GitHub repo yet in Module 0 — local init only. GitHub remote comes after Module 1 contracts, so the first push is already a working skeleton.

## What NOT to do in Module 0
- No model downloads yet (3B comes in Module 1/2)
- No NDK install / rpc-server build yet (Module 3)
- No llama.cpp clone yet (Module 2/3)
- No dashboard / React yet (Module 6)

## If he gets stuck, ask for:
- Exact command he ran
- Exact last 5 lines of output / phone screen state
- Which step number

Next after Module 0 passes: Module 1 — contracts + mock mode (DeviceStatus / SplitPlan / Metrics JSONs, fake devices, no hardware needed).
