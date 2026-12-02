# Module 3 Audit — Phone rpc-server (M51)

Date: 2026-12-01. Goal: `rpc-server` binary from the SAME llama.cpp build as the laptop (b12887) running on the M51, answering `--help`, surviving a 10-min screen-off soak. No root, no custom ROM, phone stays handover-ready.

## Route 1 (do this first): prebuilt Android arm64, same build b12887
- Asset confirmed on the b12887 release page (2026-12-01): **Android arm64 (CPU)**
- URL: `https://github.com/ggml-org/llama.cpp/releases/download/b12887/llama-b12887-bin-android-arm64.tar.gz`
- Note: it is a **.tar.gz, not .zip**. Windows 10+ has `tar` built in (`tar -xzf`).
- After extraction, VERIFY `rpc-server` is actually inside before pushing — the asset list is not guaranteed to include it. `Get-ChildItem llama-android -Recurse`.
- Push: `adb push llama-android/rpc-server /data/local/tmp/rpc-server` then `adb shell chmod +x /data/local/tmp/rpc-server`.
- `/data/local/tmp` needs no root (shell-writable) and is the standard spot for one-off binaries. Binary disappears on factory reset — good, handover-ready.

## Route 2 (fallback): Termux
- Install Termux, then try its llama.cpp package / build. Only if Route 1 has no rpc-server or won't run.
- Downside: extra app on the phone, second copy of the toolchain, version drift from b12887.

## Route 3 (last resort): NDK build from source
- Build llama.cpp for Android arm64 with the NDK, same commit as b12887.
- Downside: slow (first build ~30-60 min), needs NDK install, most moving parts. Only if prebuilt won't run at all.

## Loopholes to check before calling it done
1. **ABI match:** M51 Snapdragon 730G = arm64-v8a. The asset name says arm64 — confirm the binary actually runs (`--help` prints, no "Exec format error").
2. **Missing shared libs:** if it fails with a linker error, the binary needs libs the phone lacks — fall back to Route 2/3.
3. **SELinux / exec permission:** `/data/local/tmp` is executable for the shell user on stock Samsung. If `Permission denied` after chmod, try `/data/local/tmp` anyway first; do NOT remount or root.
4. **Screen-off kill:** Android may kill shell processes when the screen sleeps. The 10-min screen-off soak is the real test. If it dies, mitigations in order: keep screen on with `adb shell svc power stayon true` during demo, then investigate wakelock — never a background app/service hack.
5. **Port:** rpc-server default listens on 50052. Forward with `adb forward tcp:50052 tcp:50052` (Module 4). Nothing to open on the phone's firewall — adb forward is USB-local.
6. **Version check:** `rpc-server --version` (or `--help` header) must show the same build family as the laptop's b12887. Mismatched builds can speak a different RPC protocol — silent failures later.
7. **Phone stays plugged in:** USB debugging must stay ON; if the "Allow USB debugging?" prompt reappears, tap Allow (check "always allow").
8. **Git hygiene:** `llama-android/` is binaries — add to `.gitignore` like `llama.cpp/`, never commit.
9. **Battery/thermals:** rpc-server idle uses ~nothing. Soak test watches `adb shell dumpsys battery` temp — M51 must stay cool at idle.

## Exit check
- `adb shell /data/local/tmp/rpc-server --help` prints usage, exit 0.
- 10-min screen-off soak: process still alive afterwards (`adb shell ps -A | grep rpc-server` or `pidof rpc-server` returns a PID).
- `git status` clean after committing (binaries gitignored).
