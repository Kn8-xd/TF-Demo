# TetherFlow demo runbook (HackWithAditya, Dec 18-20)

## Morning-of checklist (15 min, before judges)

1. Laptop plugged in, Battery Saver OFF, Windows Update paused.
2. Close browser tabs except ONE dashboard tab. Free RAM is fit headroom.
3. Phone charged >60%, cooled below **33 C** before live demo (`>= 35 C` risks clock throttling), USB Debugging on, cable that worked in rehearsal.
4. `python tetherflow.py doctor --model 14B` — 12/12 PASS (~2.7s; fit-params WARN is OK).
5. One full rehearsal: `up --model 14B --force-split --spec` (~15.9–20.4s warm cache), one chat, `bench`, `down` (~2.8s).
6. Dashboard: Demo-safe ON (effects off, Ink, 14B), Presenter mode tested once.
7. Airplane mode ON for the demo itself — proves offline. (Turn it on
   AFTER rehearsal; ADB over USB does not need network.)
8. Backup video on the desktop, bench JSON from rehearsal open in a tab.

## Live demo script (60s core + Q&A; top-8 finals = 3-min demo + 2-min Q&A)

1. **Hook (10s):** "This 14B model needs 8.5 GB. My laptop can't spare
   it. This old phone can." Show preflight: fits_split, phone connected.
2. **Start (live):** press Start in Presenter. Narrate the split map:
   "The planner probed real RAM on both devices and wrote this split."
   Point at the proof line / phone layers when READY lands.
3. **Chat (30s):** preset "Where are you running?" — watch tok/s move,
   tokens crossing the tether. Then one judge prompt if offered.
4. **Proof (20s):** phone RAM bar + temp live; `bench` median number;
   "capacity, not speed — the phone is the bottleneck and that's the
   honest trade: a model that didn't fit at all now runs."
5. **Close (10s):** Stop. "Down cleans up everything, phone back to
   normal — no root, no cloud (shell mode on most phones, companion APK fallback only if shell bind is blocked)."

## Fallback ladder (in order, no panic)

1. 14B fit fails (RAM) -> Free RAM tool, retry once.
2. Still fails -> 3B split demo (same story, proven 10.95 tok/s).
3. Phone dies/unplugs -> watchdog alert shows; `down`, re-plug, `up`.
   If no recovery in 60s -> cpu-only 3B + bench evidence + video.
4. Dashboard dies -> CLI is the product: doctor/up/bench/down in terminal.
5. Everything dies -> backup video + bench JSON + architecture talk.

## Numbers to have ready (viva)

- Split semantics: -ngl = offloaded layers (GPU+phone), tensor-split
  divides offloaded layers [phone, GPU]; remainder on laptop CPU.
- Why USB not Wi-Fi: latency + reliability; phone CPU is the bottleneck,
  not bandwidth (M51 USB 2.0 is enough).
- Why b12887 pinned: RPC protocol must match both sides; build stamp on
  the phone catches stale binaries.
- Planner minimizes phone layers: phone only takes what laptop RAM
  cannot hold (capped 50%).
- Measured: 14B split+spec **6.27 tok/s** median cool Nord 4 (`4.65–5.49` warm; `5.77` Nord CE4, `5.01` Galaxy M51, `4.21` iQOO Z9), phone proof **~638–651 MB**, warm `up` **15.9–20.4s** (~40s cold); laptop-only 14B+spec **8.51 tok/s**; 3B split **10.95 tok/s** (TTFT ~0.5s, proof 162 MB @ 3 layers / 567 MB @ 12 layers); `doctor` **2.7–3.0s**.


## Speculative decoding ("guessing model") — keep/kill criteria

`up --spec` (or dashboard "Guess model" toggle): Qwen2.5-0.5B draft
pinned to laptop GPU (`-devd CUDA0 -ngld 99`), target verifies.
Needs the draft .gguf in `models/` (TF-SPEC-001 if missing).

Keep it ONLY if all hold, measured on the Victus:
- bench median >= 1.3x unspec baseline (14B split `2.99` -> `5.57–6.27 tok/s` cool Nord 4; laptop-only `5.02` -> `8.51 tok/s`)
- startup grows by <= 5s
- phone proof unchanged (~640MB for 14B force-split; a jump means
  draft layers leaked onto the phone — placement bug, stop)
- temp-0 output unchanged vs spec off

Otherwise leave `[spec] enabled = false` and do not demo it.
