# TetherFlow Agent (companion app)

Some phones block adb-shell from binding a listening socket
(OnePlus/OxygenOS, Motorola Android 17 — proven). On those phones the
shell `rpc-server` cannot start, so this app runs the same llama.cpp
b12887 ggml RPC server **in-process** (JNI) instead. Samsung/Vivo/iQOO
phones work over shell and never need the app.

You normally do nothing: `python tetherflow.py up` detects the blocked
shell bind, installs this APK once (watch the phone screen and tap
Install/Allow if asked), starts the agent, and labels the run
`phone_transport: agent` in status/run.json/bench. `down` stops it.
Force a path with `up --phone-transport auto|shell|agent` or
`[phone] transport` in `tetherflow.toml`.

## Security, honestly

ggml RPC has no authentication. The agent binds loopback first; only
if the OS refuses does it fall back to `0.0.0.0`, and even then a
native accept filter only lets loopback peers (the adb forward) in —
LAN connections are closed and counted (`rejected_count`). The
fallback has a 20-minute auto-stop TTL (60 min in loopback mode).
Residual risk: other apps on the phone, and anyone with ADB access,
can still connect via loopback. Prefer Wi-Fi off + USB, stop when done.

## Manual fallback

```powershell
.\platform-tools\adb.exe install -r agent\TetherFlowAgent.apk
.\platform-tools\adb.exe shell am start-foreground-service -n com.tetherflow.agent/.RpcService -a com.tetherflow.agent.START --ei port 18080
.\platform-tools\adb.exe shell cat /sdcard/Android/data/com.tetherflow.agent/files/agent-status.txt
.\platform-tools\adb.exe shell am start-foreground-service -n com.tetherflow.agent/.RpcService -a com.tetherflow.agent.STOP
```

Or open the TetherFlow Agent app and tap Start. STOP kills the app
process (ggml has no stop API), so the next START is a clean relaunch.

## Versioning

`agent/VERSION` stamps the agent version, its `versionCode`, and the
llama.cpp build. The CLI upgrades a phone whose installed versionCode
is below `required_version_code` before START. New APK builds must use
the same signing key or Android will refuse the upgrade (uninstall
first in that case). The keystore is deliberately not in this repo.

Proven on OnePlus Nord 4 (2026-12-15): `state=running host=127.0.0.1
filter=got-accept`, 14B/4-layer split `proof_delta_kb=693636`, bench
median 3.03 tok/s.
