# Live tactics and match review

15 December 2026 · [G–M roadmap](multicamera-blueprint.md) · Rehearsal build

**Start with a local recording and leave the program graphic off.** A Falcon following play,
a phone on a Chameleon and a handheld phone all support the image view. A moving image
cannot establish pitch metres from a stored calibration. The current all-tracking setup
can test player IDs, team colours, ball visibility, average visible tracks and match review.

## First rehearsal

1. On a new installation run `scripts/setup-ai-director.sh`. On an existing installation with
   the two models and pinned Ultralytics version, install the new tracker dependency with
   `ai-venv/bin/python -m pip install lap==0.5.12`. The usual `./start.sh` updates dashboard
   dependencies, including Pillow. Restart the Control Center between productions.
2. In **Cams** check the mount for every slot. Keep gimbals set to **Tracking**. Set up the
   match and enable **AI Director**. Start at 5 fps on a GPU or 2 fps for a single CPU trial.
   Suggestions and automatic cuts are independent.
3. In **AI Director → Live tactics** choose the camera and both shirt colours. Select
   **Start analysis**. Check the positions against the picture. Grey means unknown.
   Stop analysis before changing colours or the source. This starts a new tracking run.
4. For pitch coordinates use a stationary view. Mark at least five well-spaced known
   landmarks in **Pitch view**, check the dimensions and visually check several unused
   markings. A map with fit error above 3 m or just four points stays in image mode.
   Recheck after any movement, zoom, source change or reconnect. A good fit cannot detect
   a bumped tripod. If the registration looks wrong, stop analysis and recalibrate.
5. For two or more calibrated views start the synchronized program with measured clocks
   and choose **Aligned cameras**. Use the same physical goal as the left goal in every map.
   Fast cuts use arrival time and cannot qualify for fusion. A single chosen camera still works.
6. Start a test recording. Check possession coverage and switch between **Players**,
   **Space control**, **Home heatmap** and **Away heatmap**. Verify an occlusion, a
   camera dropout, replay, a manual cut and a return to live.
7. Only after checking the field, select **Show pitch on program** to include the mini-pitch
   in the encoded output and program recording. Check the output preview for the result.
   Clear the switch to take the graphic off. A waiting graphic can return automatically
   when a live single match view returns. Stopping analysis also removes the graphic.
   The two switches start off after a server restart.
8. In **Recordings → Review tactics** scrub the samples, inspect the layers, and download CSV
   or JSONL. A finalized MP4 can be played beside the analysis in the same dialog.
   The scrubber follows approximate recording offsets. The recorded program can show a
   different camera or replay while analytics continue to describe the live source.

## Interpretation

| Output | How to read it |
|---|---|
| Tracks | YOLO26s person detections feed ByteTrack. An ID refers to a short trajectory within one epoch. Occlusions and rapid pans can change IDs. This does not identify a named player or jersey number. |
| Team | The median upper-shirt colour in CIELAB votes against two operator-selected swatches. Small boxes and ambiguous colours abstain. Officials, spectators, keepers and patterned kits can still be misclassified. |
| Coverage | Average visible tracks by team and fraction of logged samples containing a ball detection. Counts represent detections, including possible false positives. |
| Ball and possession | Direct box2boxcam sightings only. Positions more than 3 m apart veto the ball. A player must be within 2.5 m, with a 0.75 m margin over competing teams. Aerial balls, dead balls and tackles need manual review. |
| Time | Home and away percentages divide attributed seconds only. Unknown seconds are separate. Intervals longer than 1 s, image views and changes of epoch do not add possession. No claim is made for missing time. |
| Heat and space | A 16 × 10 grid accumulates player-seconds by team. Space control uses nearest visible players, needs at least three per team, leaves ties within 1 m blank and excludes cells outside mapped views. Partial views bias estimates. |
| Team shape | Width, length, centre and counts per visible line, clustered left to right with an 8 m threshold. This describes the visible shape, without inferring an eleven-player formation or attacking direction. |
| Fusion | Same-group observations only. Compatible tracks within 1.6 m can merge once per camera. Near-ties stay separate. Shared camera IDs support continuity and a unique nearby same-team match allows short hand-offs. Duplicate counts and identity swaps remain possible. |

## Data flow and boundaries

- [Worker handoff](../tactical_feed.py) keeps one pending detection group and skips cached
  person detections. [Tracking](../tactical_tracking.py) uses the AI environment. The
  dashboard renews a 12 s lease. The worker atomically replaces `data/ai-director/tracks.json`
  with its latest result. Image mode includes a low-resolution preview in this private
  working file. It can remain there until replaced. Recording analytics exclude the preview.
- [Service](../tactical_service.py) checks run, worker PID, view timestamps, map revision,
  mount, zoom and generation. Multi-view mode also checks the active aligned session,
  clock tokens and a group age below 750 ms (three analysis periods below 4 fps). Samples expire at 900 ms, or three analysis periods below 4 fps (1.5 s at 2 fps). The dashboard and
  [estimator](../tactics.py) issue no camera commands or cuts.
- [Broadcast rendering](../tactical_graphic.py) happens on the analytics thread. The FIFO
  feeder can use a prepared frame only until expiry and while the base scoreboard is
  unchanged. After a scoreboard change it stays up to 0.3 s more, until the mini-pitch is
  drawn on the new one; otherwise it would blink with a running match clock. Score67 pixels take priority. Replay, reporter and multi-picture layouts
  suppress the live layer. Video already encoded into a replay can contain earlier graphics.
- [History](../tactical_history.py) writes `tactics-v1.jsonl` in the session directory
  while the recorder is healthy, at most 2.5 samples/s. It pauses below the recording
  reserve plus join margin. Deleting the recording deletes its analysis. Live totals
  continue from the recording's log after a recorder interruption, Stop/Start or a server
  restart. They start at zero with a new recording, or a new run without a recording. Review aggregates all logged
  runs in the recording. Keep home and away assignments consistent throughout.
- Operator endpoints are `GET/POST /api/tactics` and `GET /api/recordings/<sid>/tactics`.
  Review aggregates every valid row and returns at most 1,800 timeline samples. Use
  `?format=jsonl` for full samples or `?format=csv` for one row per track and sample.
  In pitch mode x and y are metres from centre, positive right and towards the near
  touchline. In image mode they are fractions from the upper left. Pair each ID with
  its epoch. Offsets use the joined recording timeline and wall time, without a
  frame-accurate capture-to-program delay correction.

## Local validation

Run from the Control Center root. Media scripts use synthetic local inputs and temporary
recording directories. Run the media tests one at a time for comparable load.

```sh
venv/bin/python -m unittest discover -s tests
node_modules/.bin/playwright test --workers=1
ai-venv/bin/python tests/tactical_tracking_smoke.py
venv/bin/python tests/tactical_pipeline_smoke.py
venv/bin/python tests/tactical_match_smoke.py
venv/bin/python scripts/benchmark_tactics.py
venv/bin/python tests/overlay_smoke.py
venv/bin/python tests/media_smoke.py
venv/bin/python tests/fast_smoke.py --inputs 4 --height 1080
venv/bin/python tests/aligned_smoke.py --program --inputs 2 --cuts 25
```

### Rehearsal results on 15 December 2026

All 491 Python unit tests, 47 Playwright tests and 43 local media checks passed.
Browser tests used simulated live responses. The separate pipeline test exercised the real
worker and service. Ruff passed on the new Python modules and tests.

| Check | Observation | Boundary |
|---|---|---|
| Worker and service | Both CPU models ran in the real worker. The service received image positions, switched to a checked synthetic map with a new epoch, logged samples and suppressed stale output. | Injected JPEGs, mocked readiness and simulated geometry. |
| ByteTrack | Low-confidence second association, missed detections, gap reset, distinct camera IDs, team abstention and frozen inputs passed. Four synthetic views × 22 players over 301 groups took 8.43 ms median and 10.75 ms p95 on the validation rerun. | Tracking and estimation only. Inference, decoding, transfer, storage and overlay are separate costs. |
| CPU inference | A moving crop of Ultralytics’ bundled two-person photo produced two tracks with two unique IDs across 15 frames. Median processing after warm-up was 0.30 s per frame. Pitch Replay’s animated demo produced no person tracks with the real detector. | The demo uses precomputed boxes. Neither source measures football accuracy. CUDA was unavailable. |
| Full simulated match | Two synthetic overlapping views for 10,801 half-second samples yielded 22 merged tracks and exactly 2,700 attributed seconds per side. Saved and live totals matched. History was 34.7 MB and the 4.4 MB review took 0.70 s to prepare. | Accelerated test with fixed player locations and scripted possession. It does not measure video endurance. |
| Program overlay | Encoded local output showed Score67 and the tactical field together, then returned to the underlying blue picture on expiry. A translucent field had insufficient contrast over blue in the first test. The playing surface now uses an opaque fill. | The prepared-frame guard was also tested for replay, layout changes and new scoreboard frames. No external stream. |
| Fast switching regression | Four 1080p synthetic inputs, 169 ms p95 request to viewer. Zero holds or sound fills over the 729-frame cut interval. Across the entire run including intentional failures, 30 holds and 94 audio fills in 1,480 frames. | Arrival-based cuts. This test exercises recovery and automatic switching independently of tactics. |
| Aligned regression | Two 720p sources, 25 changes, zero wrong steps or cut errors, zero switcher underruns and audio gaps. Cut p95 32.42 ms. Audio marker minus picture p95 50 ms, source p95 40 ms. | Cut timing does not establish sub-frame end-to-end A/V sync. Physical clocks, wireless links and fusion accuracy remain open. |

### Performance and recovery review

The benchmark uses synthetic positions for four views with 22 tracks each. It measures
the estimator and the graphic separately. Each graphic is 1920 × 1080 with a moving
player marker. Values below are milliseconds per update, measured locally on the CPU
before and after the changes during regression testing. They exclude inference,
transport, decoding camera footage and encoding program video.

| Workload | Previous mean | New mean | Previous p95 | New p95 |
|---|---:|---:|---:|---:|
| Four-view fusion and estimates | 2.74 | 1.31 | 4.21 | 1.56 |
| Unchanged scoreboard | 33.86 | 3.51 | 36.59 | 3.81 |
| Five updates/s with a score change each second | 34.73 | 10.86 | 39.64 | 40.15 |
| New scoreboard on every update | 35.16 | 35.94 | 38.62 | 41.98 |

The renderer caches one scoreboard and the PNG compression state before the first
mini-pitch row. Unchanged screenshots keep their modification time, so the feeder can
continue showing a valid graphic. All 33 full-frame comparisons with the original
renderer were pixel-identical. Frequently animating the scoreboard removes the cache
benefit and can increase peak latency. For the lowest load, use a static scoreboard
between clock or score changes. The next performance trial should measure the complete
pipeline on the production GPU, including frame age, inference queueing and dropped frames.

Rehearsal fixes also isolate partial log lines after interrupted writes, prevent stale
samples being reused after readiness loss and suppress tactical positions in gaps during
MP4 playback. Browser tests simulate video time changes. The Chromium and FFmpeg
overlay checks use a local scoreboard fixture and exercise score updates, transparency,
hiding the layer without restarting the encoder and failure to load the page.

**Before public use**, run a complete real-match rehearsal on the production GPU. Include
overlapping calibrated views and the intended Falcon, Chameleon and phone feeds. Measure
frame age, dropped output frames, team confusion, track switches, ball coverage, possession
error and the graphic’s lag against the recorded picture. Review match footage with permission.
