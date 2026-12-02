# Module 3 Lock Audit — post-lock review (wild thinking)

Date: 2026-12-02. Reviewer: Muse. Method: re-examine every Module 3 claim against
the evidence in the terminal transcripts, the same way MODULE2_LOCK_AUDIT.md did
for Module 2. This is a review of the locked state, not a re-run on the laptop.

## Verdict: LOCK STANDS. No P0.
Module 3 met its own exit criteria exactly as written in MODULE3_AUDIT.md:
`--help` prints usage, binary runs on the M51, survives the 10-min screen-off soak.
Nothing below invalidates the lock. The gaps are small verifications and things
that were always Module 4's job — but they must be named, not assumed.

## Close-out results — 2026-12-02 (checks run, gaps resolved)
- `--help` exit code: **0** — P2 CLOSED.
- `--version`: does NOT exist (`unknown argument`). RESOLVED as "no such flag":
  Module 4 version matching must use the log line `Starting RPC server v10.0.2`
  or the recorded b12887 source build.
- Server log read: **P1 listen gap CLOSED.** The log proves the server is
  listening on 127.0.0.1:50052 over TCP, cache off, CPU device 7520 MiB total /
  7520 MiB free. What remains unproven is only an RPC request being answered
  (Gate 1). The log also gives us the version string v10.0.2.
- `public` branch: CONFIRMED still exists. Delete only after `git branch
  --merged master` shows it as merged.
- Planning docs in repo: CONFIRMED ABSENT. `git ls-files` shows only MODULE3.md
  of the docs; PLAN.md, ARCHITECTURE.md, all audits live only in the assistant
  workspace. Fix: copy them into the repo root and commit as a docs commit.

## What was verified (with evidence)
- Binary identity: `ggml-rpc-server`, b12887 Android arm64 tarball, 83,414,824 bytes
  (curl HEAD + BITS download size match), 1,248,040 bytes, pushed as
  `/data/local/tmp/rpc-server`, `chmod +x`. Upstream rename caught, not missed.
- ABI: runs on Snapdragon 730G (arm64-v8a). Proven by execution, not by filename.
- Backends load: `--help` output shows RPC backend (libggml-rpc.so) + CPU backend
  (libggml-cpu-android_armv8.2_2.so) loaded from /data/local/tmp.
- LD_LIBRARY_PATH mandatory: proven by the earlier `libggml.so not found` failure
  without it, and success with it. Root cause understood (Android linker does not
  search the exe's own folder), not just worked around.
- Soak: PID 27088 alive after 10 min screen-off, same PID, battery 28.2C.
  Android does NOT kill the shell server on screen-off — the `stayon` workaround
  is NOT needed. (Audit loophole #4 resolved in the good direction.)
- Defaults confirmed from `--help`: host 127.0.0.1, port 50052, threads 4.
- Git hygiene: `llama-android/` + `llama-android.tar.gz` gitignored, verified via
  `git status --short`; commit e804302 (master) has exactly 3 files, status clean.
- Phone handover-ready: no root, no ROM, no app; everything in /data/local/tmp.

## Gaps found
### P1 — serving is unproven (belongs to Module 4, must be its entry criterion)
- `--help` proves the binary RUNS. It does not prove it SERVES: nothing has ever
  connected to port 50052, no RPC request has ever been answered, the listen
  socket was never checked. The real proof is Gate 1 (Module 4). Do NOT let
  anyone (including future-us) describe Module 3 as "the phone works as a
  server" — it is "the phone runs server code and stays alive".
- `--version` was never run on the phone binary. The audit required a version
  check (same build family as laptop b12887). It came from the b12887 tarball,
  so it almost certainly IS b12887 — but Module 4's version-mismatch refusal
  depends on knowing what `--version` actually prints. Run it now; if it prints
  nothing useful, Module 4 falls back to the recorded source build.
- The soak server's log was never read: `/data/local/tmp/rpc-server.log`
  (nohup redirect) may contain warnings. Cheap check, should have been done.
- `.so` completeness under load is unproven. `--help` loads 2 backends; real
  inference may dlopen more. All 21 were pushed, so the files are THERE — but
  "present" is not "proven sufficient". Gate 1 is the real test.

### P2 — small verifications never done
- `--help` exit code was never explicitly checked (usage printed, exit 0 assumed).
  `adb shell` propagates the remote exit code — `$LASTEXITCODE` after the run
  settles it in one line.
- PLAN's "-m memory cap" instruction is STALE: this binary has NO `-m` flag
  (`--help` lists -h/-t/-d/-H/-p/-c only). The real phone-side control is the
  planner's max-50%-share cap, not a server flag. PLAN.md Module 3 section
  needs a correction note.
- `-c` (local file cache) was never used and its relevance is unknown. Do not
  enable it in Module 4 until someone checks what it caches.
- Threads default 4 vs M51's 6 online cores. Probably fine; Module 4 should set
  `-t` explicitly rather than inherit a default nobody chose.
- Soak temp (28.2C) is IDLE temp. It says nothing about load thermals — Module 7's
  30-min soak is the real thermal test. MODULE3.md says "cool at idle", which is
  honest; keep it that way in every later retelling.
- The tetherflow repo's README.md content was never Select-String-verified
  (the pushed copy in tetherflow-readme-only WAS). Same source file, same copy
  commands, low risk — but unverified is unverified.
- Reboot wipes /data/local/tmp on many devices. Module 3's setup is NOT
  reboot-persistent. Module 4's `up` must check-and-repush (PLAN already says
  "push binary if missing" — good, but now it is load-bearing, not a nicety).

### P2 — repo hygiene, adjacent to Module 3
- The stale `public` branch still exists locally (full codebase + commit 9beb7a2
  "README: trim usage section", never pushed). Master now has everything it has.
  It is a landmine: a wrong checkout/merge resurrects the old README and the
  pre-cleanup history. Delete it once nothing on it is needed — but verify first.
- UNKNOWN whether PLAN.md / ARCHITECTURE.md / the audit docs are tracked in the
  user's repo at all. They were written to the assistant's workspace copy; the
  user's repo commits were code + MODULE3.md + README. If the docs are not in
  the repo, the final-day push ships code without its own design record — bad
  for the viva. Check with `git ls-files`.

## Alternatives reconsidered
- Termux (Route 2) / NDK (Route 3): correctly not taken. Route 1 worked fully.
- A phone-side start script (`start-rpc.sh` in /data/local/tmp setting
  LD_LIBRARY_PATH): NOT in the audit, worth adding in Module 4 — it makes every
  launch one command instead of a flag everyone must remember. Cheap, no downside.
- Full llama-server on the phone instead of rpc-server: wrong tool, heavier,
  never considered seriously. Correctly absent.
- `adb reverse` instead of `adb forward`: wrong direction (laptop connects to
  phone, so forward is right). Correctly absent.

## What Module 3 did NOT do (correctly — these are Module 4's job)
- Prove an RPC request is served (Gate 1).
- Prove layers land on the phone (the 3B GPU trap — see MODULE4_AUDIT.md).
- `tetherflow doctor` / `status` / `up` / `down` (Module 4).
- Any load/thermal measurement (Module 7).

## Close-out checks (run now, cheap)
```
.\platform-tools\adb.exe shell LD_LIBRARY_PATH=/data/local/tmp /data/local/tmp/rpc-server --help > $null
$LASTEXITCODE
.\platform-tools\adb.exe shell LD_LIBRARY_PATH=/data/local/tmp /data/local/tmp/rpc-server --version
.\platform-tools\adb.exe shell cat /data/local/tmp/rpc-server.log
git branch
git ls-files | Select-String -Pattern 'PLAN|MODULE|AUDIT|ARCHITECTURE'
```

## Bottom line
Module 3 is done and the lock is honest — but only if we keep its claim narrow:
"the phone runs rpc-server code and stays alive." The moment anyone upgrades
that to "the phone works as a server", they are claiming Gate 1, which has not
happened yet. Run the five close-out checks above, fold the results into
MODULE3.md, and Module 3 is closed for real.
