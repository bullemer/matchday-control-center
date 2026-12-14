# Multicamera rehearsal report

14 December 2026 · Control Center · local branch `feature/multicamera-roles`

**Use for supervised rehearsal.** Automatic directing remains disabled on startup.
No camera firmware, live configuration or broadcast destination was changed. The
[operating instructions](../README.md#rehearse-a-synchronized-program) cover setup and rollback.

See [Live tactics validation](live-analytics.md#local-validation) for the G–M follow-up on 15 December.

## Scope

| Milestone | What is implemented | What remains to prove |
|---|---|---|
| C | A bounded per-input frame buffer, clock corrections, continuous 30 fps video, fixed reference audio, preview, program attachment, frame-boundary cuts and tally | Full-match stability, reconnect timing under field Wi-Fi, actual receiver and commentary delay |
| D | Saved role, director permission, zone, approach margin, zoom and tracking preferences for each match slot | Physical framing and local tracking on each rig. Dashboard limits apply to operator commands only |
| E | Same-tick observations, one vote per camera per cluster, conflict handling, estimated ground position, velocity, forecast and role-aware suggestions | Held-out match comparison and aerial-ball performance |
| F | Session-only arming, guarded automatic cuts, manual priority, disarm and sampled recording diagnostics | Reviewed match footage, operator sign-off and end-to-end trials with the actual cameras |

The worker uses the newest private group of aligned frames. It ignores moving mounts for
ground projection. A checked map needs more than four landmarks and a fit error at most
3 m. This is an in-sample error. It cannot verify a displaced tripod. A single sighting,
conflict, inferred player cluster or prediction cannot authorize a goal view. Two approved
views must agree for a confirmed automatic attack. A tactical wide view can win when
evidence is weak. The 500 ms forecast and scoring bonuses are initial heuristics.

## Method

The test starts an isolated MediaMTX process and synthetic FFmpeg publishers on loopback.
Each 30 fps image carries a camera ID and a 12-bit frame counter. The encoded feeds have
known relative delays of 0, 3, 6 and 9 frames. An asymmetric board supplies calibration.
The verifier decodes the captured recording and checks every counter increment across
wraps, every camera change and both audio and video packet spacing. A separate RTSP
subscriber timestamps the first decoded image of each new angle on the same monotonic
clock as the request. This includes local publishing, relay and decoding. It excludes
camera capture delay, the selected playout buffer, final platform encoding and viewer
delivery. The shorter mux time displayed in Cams is an internal measurement.

The audio fixture carries a continuous tone with a louder marker every second. Its source
already has a measurable offset. The marker timing is quantized by the AAC block length
and video frame interval. A small end-of-file A/V difference alone cannot establish lip sync.
The tests use software encoding on this host. CUDA was unavailable.

## Reproduce

Run from the Control Center checkout with local MediaMTX, FFmpeg and the project environments.
Run the high-load tests separately.

```sh
venv/bin/python -m unittest discover -s tests
npm run build:css
node_modules/.bin/playwright test
venv/bin/python scripts/benchmark_sync.py
venv/bin/python tests/sync_smoke.py
venv/bin/python tests/media_smoke.py
venv/bin/python tests/aligned_smoke.py --program --director --cuts 100
venv/bin/python tests/aligned_smoke.py --program --director --inputs 4 --height 1080 --delay 1250 --cuts 100
venv/bin/python tests/aligned_smoke.py --program --inputs 4 --height 1080 --delay 1250 --cuts 100 --interval 6
venv/bin/python tests/aligned_smoke.py --program --detector --inputs 2 --cuts 100
```

The director exercise injects controlled detections into a live, calibrated test program.
It checks an automatic goal take, manual takeover, hold and disarm before the recorded
sequence. The detector exercise separately runs local model weights. A barcode fixture
cannot validate ball recognition or editorial quality.

## Results

**Final ten-minute check** with four 1080p30 feeds, a 1267 ms buffer, software encoding
and 100 scheduled cuts. The [machine-readable results](multicamera-results.json)
include both local receivers. The source generator draws the counters at low resolution
and scales before H.264 encoding to reduce test-fixture CPU load.

| Measurement | Final result |
|---|---|
| Program recording | 18,097 frames, all 100 changes, zero missing or repeated counter steps |
| Video holds and audio fills | 0 and 0 |
| Internal cut p95 | 28.00 ms |
| Aligned stream decode p95 | 62.83 ms |
| Program decode p95 / worst | **164.05 / 166.20 ms** |
| Source / program marker offset p95 | 40 / 43 ms across 603 program markers |
| Peak Python test process RSS | 1.33 GiB, excluding child processes |

The program receiver exceeded the 150 ms goal by 14.05 ms at p95. The test measures
continuity across the recorded section, including the 100 takes. It excludes attachment
and detachment of the relay. The automated test asserts continuity and internal cut
timing. The separate receiver gate requires reviewing the measured latency.

### Other checks

- 453 Python tests passed, including identity changes, stall and recovery, camera policy,
  time drift, conflicts, map changes, loss of a contributing camera, disarm at the frame
  boundary and low-disk handling. The CSS build and 44 Chromium tests passed.
- The separate regular-program media suite passed 42 checks with local sinks. These
  include recording, replay, overlays, commentary loss, ISO capture, SRT/H.265,
  encoder restart and stop during a cut. This suite does not establish seamless
  replay or ISO recovery during an aligned broadcast.
- The synthetic calibration benchmark recovered ±50 ppm over ten simulated minutes.
  A two-input loopback recovered the inserted 12-frame difference as 400 ms.
  The real-time load test used fixed frame delays. It did not inject independent
  physical clock drift.
- Four 1080p30 publishers, a 1267 ms effective buffer and 100 cuts at six-second
  intervals produced **18,092 decoded program frames, 100 changes, zero missing or
  repeated counter steps, zero video holds and zero audio fills**. Largest video and
  audio timestamp gaps were 34 and 22 ms. The internal cut p95 was 25.57 ms. This run
  began before the relay latency and AAC priming changes. It used the continuous tone
  fixture without per-second markers or a second latency receiver.
- A two-input 720p30 program after the audio change had 100 changes in 580 decoded
  frames with zero counter errors. Internal p95 was 30.27 ms, aligned receiver p95
  64.38 ms and program receiver p95 **198.99 ms**. The absolute marker offset p95
  was 40 ms on the original input and 28 ms on program over 19 markers. This is one
  sample of real-time behavior. An earlier run measured 138.43 ms at the program
  receiver and 71 ms marker offset before the priming change.

- The four-input 1080p30 rerun on the updated relay used a 1267 ms buffer. It
  accepted the controlled automatic take and manual override, then recorded 100/100
  manual changes in 580 frames. No missed or repeated frame steps, holds or audio
  fills. Receiver p95 was **170.89 ms** and the worst case was 172.30 ms. The internal
  p95 was 36.06 ms. The 18 marker checks gave the same 40 ms p95 on source and program.
  For four high-resolution synthetic encoders, show the timing board only after the
  inputs have settled. The earlier board often coincided with RTSP clock resets.

- With both local PyTorch models analyzing two 720p streams, the worker used the
  calibrated group and reported unknown play on the barcode fixture. Its busy ratio
  was 2.21 at a requested 2 Hz, about 1.1 s per batch. This exceeds the 750 ms
  freshness limit. Automatic switching should stay disabled on this CPU. All 100
  manual changes survived and program receiver p95 was 170.45 ms.
- The two existing local recording sessions had no overlapping ISO footage from two
  different match angles. No held-out accuracy improvement is claimed.

### Failures and operating limits

An experimental direct RTMP reader crashed in the native decoder during development.
The final camera readers use RTSP/TCP. The FFmpeg program relay can read the local
publisher over RTMP. The timer test initially failed because its polling loop let the
input status expire. The final harness refreshes status independently of cuts.
Under simultaneous CPU workloads a 767 ms four-input test exhausted its buffer after
87 cuts. A second overloaded run lost calibration when input clocks reset. The
switcher now checks real-time pacing before starting. Use additional headroom and
watch the hold and fill counts. Late input, dropped frames, inadequate hardware
or a changed calibration can still interrupt the aligned branch.

The **150 ms program receiver target remains unproven**. Do not equate program
receiver latency with end viewer latency. The 15-minute calibration expiry also
precludes a full unattended match from a single setup. A held-out match comparison,
a full-duration test on the target GPU and hardware trials of phone, Falcon and
Chameleon cameras remain release gates. Check the camera angle, reconnect identity,
lens, microphone timing and SD recording independently on site. Rehearse manual
fallback before considering a public broadcast.
