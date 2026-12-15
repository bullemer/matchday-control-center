# Matchday Control Center
**A multi-camera director for football**

Implementation blueprint · Based on revision `4d3ebe1` · 13 December 2026

**Build a director that can explain a proposed cut and show the same moment from another angle.** Start with two fixed cameras and one operator. Keep both feeds live, measure their timing, and make the output switch without skipping or repeating play. Only then add predictive shot selection and automatic camera movement.

The first useful release gives the operator a reliable wide shot, a calibrated second angle, a visible sync indicator and an explanation of why the director prefers one view. The operator makes every cut. All thresholds below are proposed starting values unless explicitly described as current behavior.

## 1. The setup I would take to the pitch

For a four-camera match, place the main camera high near halfway. Keep a second fixed camera wide enough to see the whole pitch. Put two fixed cameras at opposite ends with overlapping coverage of the penalty areas and their approaches. If only two cameras are available, use the fixed wide view and a second overlapping fixed angle for development. For normal two-camera production, pair wide with a tracking main once timing is proven.

| Slot | Example source | Job | What the director can assume |
|---|---|---|---|
| cam1 | XbotGo Chameleon with Android phone or tracking Falcon | Main | Follows open play. Judge its current image directly. |
| cam2 | Fixed phone covering the left box | Left goal | Candidate when play enters its calibrated coverage. |
| cam3 | Fixed phone covering the right box | Right goal | Same behavior at the opposite end. |
| cam4 | Fixed elevated wide camera | Tactical and fallback | Always available for uncertain play if healthy. Provides a stable pitch reference. |
| cam5 | Operator with a phone | Mobile reporter | Manual interviews and sidelines. |
| cam6 | Second operator or unused | Mobile reporter | Manual close-ups, bench or crowd. |

These assignments are examples. Do not overwrite an existing lineup. A dedicated close-up match camera can replace an end camera. Keep the existing limit of four match inputs and two reporter inputs for the first release. Six role choices do not imply six automatically directed match inputs.

### Mixed lineup with two Chameleons and a Falcon

Use this preset when you want three moving angles and can spare the fixed end views. Keep one phone, one Chameleon and one match slot together as a labelled rig. Each rig counts as one video input.

| Slot | Placement | Operating plan |
|---|---|---|
| cam1 · Chameleon A | Elevated at halfway | Main. Start with a broad tracking range and auto zoom off so the next pass stays visible. |
| cam2 · Chameleon B | High near the left penalty area, facing the approach | Left goal. Aim locally with a narrower range. Suggest only when the live picture contains the action. If it keeps following play away, stop tracking and lock the composition. |
| cam3 · Falcon | Opposite end | Right goal when framed appropriately. Use its own tracking controls. Never assume it will stay in the box. |
| cam4 · Fixed wide | High on the main stand | Tactical, pitch reference and fallback. Keep the whole field visible even if both gimbals chase the same player. |

For a two-input field trial use Chameleon A and the fixed wide. For three inputs add B to test independent control. Add the Falcon fourth. If both moving views lose a cross, stay wide until one actually recovers the ball.

**Define left and right once from the main stand.** Left goal is negative pitch x, right goal is positive x. At halftime swap the attacking team labels. Keep the physical camera roles and pitch calibration unchanged.

## 2. Make roles independent of the equipment

The current `media_engine.camera_role()` already distinguishes match and report slots. Preserve that contract. Add `shot_role` alongside `mount`, `wide`, position and label. A role expresses the desired shot. A mount describes physical behavior. Capabilities determine which commands are possible.

| Shot role | When it should win | Tracking and zoom policy | Default cut permission |
|---|---|---|---|
| Main | Open play, transitions, return from a detail shot | Local follow if available. Keep the ball and next passing options in view. | Suggest |
| Left goal | Confirmed left-side attack with the ball and goal area visible | Prioritize the left box plus an approach margin. Prefer a fixed composition. | Suggest |
| Right goal | Mirrored right-side attack | Mirror the left policy in pitch coordinates. | Suggest |
| Tactical | Uncertain location, long ball, restarts or loss of the current shot | Fixed full view. Lock physical zoom and pan. | Suggest and fallback |
| Close-up | Stoppages, celebrations or an explicitly selected player | Track only a selected subject with an operator release. | Manual |
| Mobile | Interviews, bench or sideline | Operator controls aim and zoom. | Manual |

### Chameleon setup and control

**Current Android path.** The Chameleon tracks play onboard. Matchday Camera on Android controls the gimbal over Bluetooth Low Energy (BLE), applies its zoom targets to the phone lens when enabled and sends phone video and audio over SRT to Control Center. Control Center exchanges reports and actions with the phone. Keep this path separate from the direct Falcon bridge and the iPhone DockKit integration.

1. Label the phones and mounts A and B. Open Chameleon mode on A, choose Matchday Control Center, verify its slot and enable “Follow the Control Center”. Power up only the intended unpaired gimbal. Connect and check its movement against A's preview off air.
2. Keep A connected while setting up B on a different slot. Verify each separately before going live. The current Android `GimbalBle.kt` scan accepts the first matching name prefix. If both drop, reconnect one at a time with the other disconnected rig powered off. A slot identifies the phone feed, which can remain correct even if the wrong mount moves.
3. Set sport, aim, range, speed and auto zoom on each phone. Range limits the sweep around its aim. It cannot guarantee coverage of a pitch polygon. Start both feeds, check sound and verify one common visible timing event before enabling suggestions.

**Proposed additions.** Add a device chooser and remembered binding in Android. Report a confirmed opaque rig ID, binding status and supported controls alongside the phone installation ID. If identification is ambiguous, prompt locally and disable unattended reconnection. Keep movement disabled until the operator confirms the pairing. Give local manual aim priority and suspend automatic zoom during a manual adjustment until explicitly resumed.

Use the current `mode=gimbal` report with `control_session`, `stream`, `gimbal`, `tracking` and `gimbal_error`. Route `connect_gimbal` / `disconnect_gimbal`, `start_tracking` / `stop_tracking` and `start_stream` / `stop_stream` through the active phone session. Require a ready gimbal to start tracking. Respect `valid_ms`, deduplicate by action ID and check `action_ack`, `action_error` and fresh reported state. Verify decoded video and framing independently. A tracking acknowledgement cannot establish ball visibility.

| Event | Control Center response to implement |
|---|---|
| BLE drops while video continues | Keep preview, recording and valid timing. Mark tracking unknown, suppress automatic selection and offer wide. Allow manual use of the surviving picture. |
| Phone control session changes | Expire old actions and ignore late replies. Restore the role, check binding and read fresh state before offering tracking. Preserve timing if media is continuous. |
| SRT reconnects or timestamps reset | Keep the role and read current gimbal state. Reset only this feed's timing, pending cuts and observations. Require a new timing lock and stable picture before automatic use. |
| Phone or mount is replaced | Confirm the new pairing, lens and aim. Invalidate geometry and recheck timing. Never restart movement from saved intent alone. |

### Persist the setup

Extend the existing `POST /api/cameras/<cam_id>` and the settings validation in `media_engine.py`. Keep role and policy optional for existing clients. Example of proposed new fields together with existing settings for one match slot:

```json
{
  "label": "Left goal",
  "mount": "fixed",
  "wide": false,
  "shot_role": "left_goal",
  "shot_policy": {
    "selection": "suggest",
    "zone": "left_penalty_area",
    "approach_m": 8,
    "zoom": "locked",
    "remote_motion": false
  }
}
```

- **Migration.** Preserve old fields. Default unconfigured match slots to unassigned with current scoring, wide to tactical, and reporters to mobile/manual. Do not infer motion permission from mount or role. Keep exactly one designated wide fallback when automatic mode is armed. Changing it atomically clears the previous designation.
- **Validation.** Reject auto-selection on reporter slots. Allow duplicated end roles for alternate angles. Warn about an uncovered end. Reject remote motion without a current capability report and explicit operator permission. A fixed camera can have a zone for scoring without accepting movement.
- **Identity.** Store the slot's intended shot separately from the physical device identity, current stream generation and calibration revision. Use the existing Falcon assignment ID. Add an optional random persistent installation ID to Matchday Camera reports. A changing IP, phone model, label or control session cannot establish a trusted device match. For legacy publishers require operator confirmation before restoring geometry or motion.
- **Reconnect.** Use the MediaMTX source change in `media_engine._paths()` plus disconnect and PTS discontinuity events to increment a generation. Clear queued commands, old observations, timing lock and pending cuts. Restore the slot's policy immediately. Restore calibration only after confirming the same device, lens, crop, orientation, mounting position and landmarks. Never replay a previous pan or zoom command.
- **Ownership.** Add a visible Release Falcon action. A released assignment keeps its role but stops the direct bridge from reclaiming the camera. Two controllers can compete for the same Falcon. Reconnection must respect release state.

Snapshot roles, policy, identity aliases and calibration revisions into the recording session through `_camera_source_info()`. Keep passwords, stream secrets and raw hardware serials out of logs.

## 3. Establish a common match clock

Three measurements answer different questions. Display them separately.

| Measurement | Question | First target |
|---|---|---|
| A/V offset | Is sound aligned with the picture from this camera? | Preserve the existing flash/beep result within about 30 ms of the source. |
| Angle skew | Are different cameras showing the same instant? | Pairwise p95 below one output frame, 33.3 ms at 30 fps. |
| Cut response | How long after Take does the new image appear? | p95 below 150 ms for an already buffered, eligible angle. |

The current README reports about two seconds per cut. `_replace_relay()` starts a candidate FFmpeg relay while the old one remains live. That protects continuity, but it makes last-second switches difficult. The existing per-input SRT latency is a transport setting. The existing microphone delay affects audio. Neither measures cross-camera alignment.

### Give every frame an identity

Create `sync_clock.py` with a clock per input generation. Preserve source presentation timestamps (PTS) and their time base before converting to pixels. Record receive and decode times against the Control Center's monotonic clock. Use UTC for audit and correlation across restarts only.

```text
FrameRef = slot, generation, sequence, pts, time_base,
           received_ns, decoded_ns, match_ns, uncertainty_ns, clock_revision
match_time = anchor_match + rate × (source_time − anchor_source)
source_time = pts × time_base
```

Today `ai_director_worker.Reader` reads raw BGR frames after an FFmpeg fps filter and timestamps them on arrival. That pipe discards original frame timing. Prototype a PTS-aware reader on recorded inputs first. Use a decoder that returns frames and PTS together, or a framed IPC stream. Keep one frame ID from ingest through inference and output. Never assign the inference completion time to the action it detected.

**Chameleon timing.** Use the phone's video presentation timestamps and the same visible event as the Falcon and fixed wide. BLE reports and tracking acknowledgements have no frame identity. Keep an independent clock model per phone. A pan or auto zoom invalidates static pitch mapping even when the video clock remains stable.

### Calibrate on a visible event

1. Choose the fixed wide camera as time reference. Before kickoff, show a common flashing board or changing timecode to overlapping cameras. Collect at least five distinct transitions. Use chained overlaps only when necessary and accumulate uncertainty. If cameras share no event, label the relationship unverified.
2. Fit the initial offset using the median difference between matching events. For footage with a visible event at 10.000 s on A and 9.600 s on B, add 400 ms to B's local time. At match time 10.000 s show A at 10.000 and B at 9.600.
3. Repeat at intervals over the match. Fit a robust line over recent reliable event pairs. If that difference grows from 400 to 430 ms over 600 seconds of B time, the correction rate is 1.000050, or +50 ppm. Apply small corrections gradually. On a time jump, restart calibration for that input.
4. Use correlated audio only when both cameras hear a suitable common signal. A whistle reaches microphones at different distances at different times. Prefer a shared electronic audio feed or visual reference. Scoreboard overlays added after ingest cannot measure capture skew.
5. Keep independent validation events out of the fit. Report residuals, sample count, age and confidence. Pipeline arrival jitter alone cannot prove clock drift. With insufficient evidence, keep manual control and mark the feed unverified.

**Clock states.** Start in Learning. Enter Locked after reliable event agreement and a healthy buffer. Mark Degraded when residuals, uncertainty or accumulated drift exceed one frame. Return to Learning on reconnect or discontinuity. A 15-minute-old initial offset without drift evidence should not silently retain perfect confidence. Use measured oscillator bounds or require another check. Re-anchor the reference without reversing the program clock if the wide camera drops.

## 4. Switch on a continuous timeline

```text
Chameleon phones, Falcon and other RTMP or SRT sources
           │
        MediaMTX ───────────────► original per-camera ISO recordings
           │
  PTS-aware input workers
           ├──► small timestamped frames ─► observations ─► director
           │                                                   │
           └──► short per-camera buffers ────────────────► frame selector
                                                               │
                    aligned audio ─────────────────────► continuous program
                                                               │
                                      scoreboard and overlays ─► final
                                                               │
                                              recording and destinations
```

Build an opt-in persistent switcher on a separate local test path. Keep the current relay as the production fallback. Start with two 720p30 feeds, then profile four at 1080p30. Use a long-running media process with one output clock, continuous audio and one program encoder. Keep the Python dashboard out of per-frame copying. A reasonable first prototype is a PTS-aware PyAV reader and selector for recorded clips. Benchmark before choosing the live CPU or GPU implementation.

- **Buffer.** Start with a two-second bounded ring per camera and 750 ms of target live delay. Measure each feed's age at decode. Set the shared delay from the slowest eligible feed's p99 age plus a scheduling margin, initially 100 ms. Exclude a chronically late input rather than continually delaying every healthy camera. Show the real delay to the operator.
- **Selection.** At each 30 fps tick advance program time by one frame. For every candidate select the nearest buffered frame to that same match time. Require a target error within half a frame for normal auto cuts, and reject stale generations. If the destination lacks a frame, keep the current angle. Never jump the program timeline to the newest frame of the selected camera.
- **Preview.** Show an aligned multiview for decisions and a separate, clearly marked low-latency monitor for aiming. A cut changes which source supplies the next output tick. It does not restart the encoder or change the chosen match instant.
- **Audio.** Initially pin one healthy field microphone or the main camera's audio. Map its samples onto the same timeline and preserve commentary delay controls. With Follow enabled, switch aligned audio with a short crossfade. Do not mix multiple delayed copies of field sound. Test mute, USB mic, Follow, PiP and return from replay.
- **Cost.** Four full-HD 30 fps rings holding two seconds of 8-bit NV12 need about 712 MiB for pixels alone. The same rings in BGR need about 1.39 GiB. Keep inference frames small, bound queues by time and bytes, and benchmark decoder surfaces, GPU copies and encoder load separately.
- **Failure.** On late frames report underruns. If a valid current shot exists, hold it. Otherwise take a healthy locked wide view when automatic failover is permitted. With no suitable feed retain the existing fallback card and alert the operator. Preserve independent ISO capture and the existing MediaMTX `program` → `final` contract.

Route manual and automatic cuts through a single arbitration function. Preserve the existing stop generation and switch lock. The current `automatic` argument also has supervisor semantics. Add a dedicated director request with expected stream generation, expiry and reason, and recheck all guards under lock immediately before committing. Drive tally and cut history from the first frame actually presented. Do not mark a request as a successful cut.

## 5. Combine observations into one estimate of play

Keep the current detector interface. `pitch_map.PitchBall` currently chooses the highest-confidence mapped sighting and remembers it for 1.5 s. Preserve it as the baseline. Add a pure, replayable estimator in `play_state.py`. Run it in the AI worker at detection cadence. The existing once-per-second suggestion loop is suitable for the dashboard, but too slow for short predictions.

### What each camera contributes

| Camera state | Accepted evidence | Avoid |
|---|---|---|
| Calibrated fixed view | Pitch position, player feet, coverage polygon and local shot quality | Using the map after any shift, crop or optical zoom |
| Moving or uncalibrated view | Ball visibility, framing, motion, sharpness and player density in image space | Treating a pixel coordinate as a pitch location |
| Moving view with verified live geometry, later phase | Per-frame pitch projection with a validity interval and uncertainty | Applying current gimbal angles to old frames |
| Reporter or manual-only source | Health and operator preview | Automatic match tracking and cuts |

Use the existing pitch dimensions, landmarks, fences and `PitchMap.view()`. Four non-collinear points are the mathematical minimum. Aim for six to ten spread across the visible grass and reserve independent landmarks for validation. A proposed initial gate is a median held-out error under 2 m in the intended zone. Warn when the penalty area lies outside the calibrated region. Invalidate the map when line alignment changes. Lock the tactical camera's lens and crop.

**Example attack.** The fixed wide predicts play entering the left box. Raise the priority of Chameleon B, then check its time-aligned image for the ball, usable framing and a settled pan. If B has zoomed onto a defender and lost the ball, retain A or the wide. Two gimbals following the same player provide no independent pitch coordinates. Permit fixed-view projection from B only after tracking and automatic zoom are off, the mount is stationary and landmarks have been revalidated.

### One update at match time T

1. **Collect.** Keep several ball candidates per view before choosing one. Attach camera ID, generation, frame time, geometry revision, confidence and uncertainty. Use the closest observation per camera within ±50 ms of T as a first pass. Do not mix stale cached players with a fresh ball without tracking their ages.
2. **Project.** Map player feet and the bottom of a likely grounded ball to metres. Use the pitch fence to suppress sidelines and spare balls. Downweight projections near poorly calibrated edges. An airborne ball violates the ground-plane assumption. Keep its image evidence but widen uncertainty or suppress precise ground fusion.
3. **Associate.** Predict the previous reliable position to T. Group plausible candidates within a starting radius of 3 m, enlarged by clock and calibration uncertainty. Count one vote per camera per group. Favor cross-view agreement and continuity. Penalize sudden implausible jumps. Keep a second hypothesis during disagreement instead of averaging two distant balls into midfield.
4. **Estimate.** Use a robust weighted centroid for the winning group and a simple constant-velocity filter. Weight by calibrated detector confidence, geometry quality, time uncertainty and age. Cap the influence of a single source. Compare against a no-velocity baseline, especially on rebounds and reversals. Keep measured, predicted and inferred evidence distinct.
5. **Recover.** For the first 300 ms of a miss, allow a short prediction. From 300 ms to 1.5 s use the player cluster near the last credible play to estimate a broader action area. Fall back to the wide view when uncertainty grows. A player cluster alone must never be shown as a confirmed ball position.
6. **Forecast.** Estimate where the action will be when the proposed shot becomes visible. Use measured observation-to-presentation time. If the program buffer already contains evidence for that instant, use it. Extrapolate only the uncovered interval, initially capped at 500 ms. Disable prediction if confidence falls. Keep the forecast separate from the trace of actual detections.

Sample internal event for a replayable decision. All coordinates are metres in the existing pitch convention. Values are illustrative.

```json
{
  "match_ms": 72400,
  "evidence": "two_fixed_views",
  "ball_xy": [-32.0, 3.0],
  "velocity_mps": [-9.0, 1.0],
  "uncertainty_m": 1.8,
  "contributors": ["cam2", "cam4"],
  "candidate": "cam2",
  "reason": "left_box_approach",
  "action": "prepare",
  "expires_ms": 72900
}
```

At 105 m pitch length, the left box begins at x = −36 m. With an 8 m approach margin, x = −32 m already warrants preparing the angle. At the example velocity, a 500 ms forecast reaches x = −36.5 m. Confirm that the projected play fits the actual view before recommending a cut. An approach zone alone cannot trigger a switch.

## 6. Turn the estimate into a shot decision

### Filter before scoring

Require an eligible match slot, current generation, healthy moving picture, supported layout, sufficient buffer and valid timing for automatic cuts. Reject a camera while it is repositioning, stale, frozen or unavailable. For automatic goal views require valid geometry and a recent view of the relevant action. Manual operators can still choose an unverified live source with a warning.

Keep the existing `director_scoring.rate()` result as the baseline. It already weights ball 35%, nearby action 45% and picture quality 20%. For an initial offline challenger, normalize all terms to 0–1 and use this score:

```text
score = 100 × (0.50 × existing_score / 100
             + 0.25 × predicted_play_coverage
             + 0.15 × composition
             + 0.10 × role_fit)
```

- Coverage measures the probability that the play and its uncertainty region fit inside the usable view. Project through the map and leave edge margin. For moving cameras estimate coverage from recent in-frame framing and motion. Mark unobservable terms unknown, use a neutral 0.5 for experiments and record the missing evidence.
- Composition rewards room ahead of motion, visible passing options and a visible goal during a shot. Penalize clipped action, excessive zoom and abrupt pan. Never treat a larger player count by itself as better framing.
- Role fit rewards a suitable shot for the current phase. A side label alone cannot override poor video or absent play. On low confidence prefer stable wide coverage.

### Director state and operator control

Use one decision state machine. Keep `Recommender` as a baseline for comparison and `Suggester` for current operator tests. Do not stack their confirmation delays with a third hold timer.

| State | Behavior | Exit condition |
|---|---|---|
| Observe | Score and log, no operator interruption | Operator enables Suggest |
| Hold | Stay on the current healthy shot | Challenger clears the lead threshold |
| Prepare | Highlight next angle, check buffer and framing | Take, sustained advantage, or cancellation |
| Take | Select destination at a program frame boundary | Confirm the first displayed frame and tally |
| Manual hold | Suppress director changes | At least 10 s after a manual cut, or explicit unlock for pinned shots |
| Recover | Cancel stale choices, protect a healthy view | Valid replacement or operator takeover |

Start in Suggest. Preserve today's 10-point lead for 2 s, minimum score 35, 8 s on air and 30 s snooze after Ignore. In recorded experiments compare a faster policy of 12 points for 600 ms and 4 s minimum on air. Allow emergency loss of signal to bypass ordinary dwell only under an explicit failover policy. During a shot on goal, keep a good angle through the finish and initial reaction. Do not insert close-ups on inferred stoppages.

**Operator priority.** Cancel pending director decisions on a manual cut, manual lock, replay, reporter shot, PiP, split screen, source replacement or stop. Existing direct switch requests must obey the same guards. A stale worker disables automation without stopping the broadcast. Automatic switching and automatic motion should be separate permissions, both off by default.

### Camera steering comes last

First let the devices track locally and select the best actual view. Next, allow an off-air phone to pre-position inside a configured zone. Use a single motion owner per device. Require the current control session, command sequence, expiry, an acknowledgement and a settled image before eligibility. Cancel on disconnect or operator intervention. Never issue continuous steering through the existing phone long-poll interface. Add a low-latency, capability-negotiated control path only if measurements justify it. Never assume a standard consumer Falcon accepts Fleet commands.

## 7. What the operator sees

**Chameleon card.** Show the assigned slot, phone and verified mount alias together. Give video, control session, BLE, tracking, framing and sync separate indicators. For example, “B · left goal · video live · BLE lost · tracking unknown · sync locked · manual only”. Offer Connect, Start tracking and Go live independently when available. Put pairing confirmation on the phone where the operator can see the mount.

**Setup → Cameras.** Extend each current card with a shot role dropdown, fallback toggle, selection permission, calibration status and current device identity. Show only supported zoom and follow controls. A replacement phone should say “Confirm new camera” before inheriting geometry. Put Release Falcon beside its connection state.

**Setup → Sync.** Show all inputs against the selected reference, a short loop of the same event, frame-step controls, uncertainty, time since calibration and a Recheck button. Separate the estimated correction from the remaining error. Display “Unverified” when evidence is missing. Never represent a missing measurement as 0 ms.

**Match.** Keep the existing mobile layout usable at 390 × 844. One compact recommendation is enough. Put the pitch view, timing plots and decision history in an expandable desktop inspector. Example during an attack:

```text
ON AIR    Main           12 s
NEXT      Left goal      +16 points
          Ball entering box · two views agree
          Sync locked · 14 ms residual
          [ Take ]   [ Ignore ]   [ Lock main ]
```

**After the match.** Add a timeline with requested and actual cuts, rejected candidates, operator overrides, calibration events, dropouts and source generations. Open a ±5 s comparison of aligned ISO angles at any event. Allow “good cut”, “late”, “wrong angle”, “lost play” and “sync jump”. Keep these labels separate from ball detection training data.

## 8. Implementation backlog

Each row should be independently reviewable and reversible. Keep new media processing behind a feature flag. Existing installations must keep their current behavior until opted in.

| Order | Work package | Main files | Acceptance test |
|---|---|---|---|
| 01 | Role fields and slot migration | `media_engine.py`, `app.py`, camera cards, `tests/test_cameras.py` | Old configuration loads unchanged. Roles survive restart. Reporters remain manual. Only one fallback. |
| 02 | Identity and reconnect lifecycle | `camera_control.py`, `falcon_cameras.py`, `docs/camera-interface.md`, `media_engine._paths()` | A new publisher on the same slot cannot inherit stale commands, timing or geometry. Released Falcon stays released. |
| 02a | Two independent Chameleon rigs | Android `GimbalBle.kt` and `DashboardSync.kt`, `camera_control.py`, `tests/test_camera_control.py`, camera cards | Concurrent sessions cannot cross-control. Ambiguous pairing blocks movement. BLE loss alone preserves video timing. |
| 03 | Offline timing laboratory | New `sync_clock.py`, `scripts/benchmark_sync.py`, `tests/test_sync_clock.py` | Recover known offsets and drift from synthetic events. Detect timestamps resetting. Report pairwise residuals. |
| 04 | PTS-aware ingest and sync inspector | `ai_director_worker.Reader`, new `frame_timeline.py`, `app.py`, setup UI | Frame timestamps agree with source test counters. Clock estimates survive wall-clock changes and invalidate on reconnect. |
| 05 | Two-input buffered switcher | New `aligned_switcher.py`, `media_engine.py`, `tests/test_av_sync.py` | 100 planned cuts on a local test output. Continuous video and audio. No program clock reversal. Compare residuals with baseline. |
| 06 | Four-camera production integration | `media_engine.py`, `recordings.py`, `tests/media_smoke.py` | Record, replay, cut back, lose a source and reconnect. Verify tally, clean overlays, ISO continuity and watchdog recovery under load. |
| 07 | Shared play estimate in observation mode | New `play_state.py`, `pitch_map.py`, `ai_director_worker.py` | Beat the existing best-sighting baseline on held-out match footage. Reject a spare ball and preserve uncertainty on high balls. |
| 08 | Role-aware suggestions and operator review | `director_scoring.py`, `ai_director.py`, `app.py`, Match UI | Each proposal shows a reason, timing and expiry. Ignore, replay, manual lock and app stop cancel it correctly. |
| 09 | Guarded automatic cuts | `media_engine.switch_camera()`, new director policy tests | Disabled by default. No automatic reporter, stale, off-time, replay or operator-conflicting cut in fault tests. |
| 10 | Optional off-air steering | `camera_control.py`, phone clients, capability tests | Unsupported sources receive no motion requests. A late acknowledgement cannot make an old session eligible. |

**First merge.** Ship 01 with the existing camera API, setup controls, migration and tests. No media command changes. Begin 03 in parallel with 02. Do not wait for a new detector or four physical cameras to test timing.

### G–M · Live tactics and match review

15 December 2026 · First implementation in the existing Control Center. The
[operator guide and validation record](live-analytics.md) distinguish local checks from field acceptance.
These build on C–F. They can run with automatic cutting switched off. Live tactics and
the broadcast graphic both start off.

| Milestone | Available for rehearsal | Field acceptance still required |
|---|---|---|
| G · Player tracking | Per-camera ByteTrack on fresh AI Director detections, bounded queue, gap and reconnect handling | Label runs with crossings, fast pans and partial occlusions. Report ID switches, lost tracks and p95 input age for each rig. |
| H · Team and identity | Operator shirt colours, temporal voting and unknown team, IDs scoped to tracking epochs | Check similar kits, referee and keeper confusion across lighting changes. Measure coverage alongside precision. |
| I · Operator view | Tracked image for moving cameras, mini-pitch for checked fixed views, ball and team coverage | Rehearse on the actual laptop and phone. Confirm unmapped, frozen and disconnected feeds never imply live pitch positions. |
| J · Match estimates | Time-weighted possession, unknown time, team heatmaps, nearest-player control and visible formation lines | Compare with manual labels over held-out match intervals. Evaluate dead balls, duels and narrow angles separately. |
| K · Broadcast graphics | Independently armed mini-pitch in the output overlay with expiry and scoreboard priority | Verify legibility, delay and fallback against venue video and the chosen scoreboard. Rehearse replay, PiP and network loss. |
| L · Multi-view fusion | Measured aligned groups, one player observation per camera per cluster, clock and calibration checks, disagreement handling | Verify correspondence through overlap, hand-off and recalibration against ground truth. Arrival-only fast cuts cannot establish spatial alignment. |
| M · Match review | Recording-scoped samples, timeline, MP4 seek, totals, CSV and JSONL exports | Compare offsets at match start, halftime, recorder restart and end. Validate storage headroom and report usability on a real match. |

**Moving-camera follow-up.** The current Falcon, Chameleon and phone lineup can run G, H,
image-space I and M with coverage summaries. For pitch-space J–L with an all-moving lineup,
the next dependency is independently checked per-frame registration. Label pitch markings
during pans, zoom and occlusion. Require map confidence, immediate loss detection and
reacquisition tests before enabling ground coordinates. A stationary calibration is unsafe
once a gimbal moves.

### Data and observability

Add a versioned per-session `director.jsonl` alongside the existing cut and ISO metadata. Record timebase, generation, input PTS, mapped time, confidence, buffer age, clock residual, selected angle, score components, rejects, command acknowledgements and cut result. Store compact sampled observations and every transition. Keep writing off the critical media path. Redact network credentials. On disk pressure drop diagnostic samples before disrupting program recording.

Expose read-only timing and decision summaries through `GET /api/director`. Proposed additions are `sync`, `play`, `eligible`, `blocked_reason` and `next_shot`. Keep the existing camera report clients compatible. Save configuration in the existing camera settings store and keep ephemeral clock models out of reusable settings.

## 9. Test plan and release gates

### Chameleon field checks

Run these off air with both phones, both mounts, the fixed wide and then the Falcon. Record slot, session, generation, action ID, measured timing and observed physical response for each step.

1. Start and stop tracking on A while B stays live, then reverse. Verify the intended physical mount responds and the other picture remains unaffected. Repeat after restarting both phones in reverse order. Require zero wrong-mount actions.
2. Turn off B's mount while its phone streams. Verify preview and recording continue, timing stays locked and B drops out of automatic selection. Restore BLE and confirm the binding before resuming.
3. Reopen A's control screen and inject a delayed acknowledgement from its old session in a test fixture. It must leave the new session unchanged. Interrupt A's SRT feed separately. Only A should need timing recalibration.
4. Trigger auto zoom and manual aim on B during a simulated attack. Check that stale pitch coordinates disappear, manual control wins and no cut occurs during the adjustment. Repeat a shared flash before and after the interruption and score the resulting cuts using the gates below.

### Repeatable test footage

Generate a 30 fps master with visible frame numbers, a moving object crossing a cut boundary and periodic flash/beep marks. Derive camera variants with known offsets, missing frames, distinct crops, variable frame rates, drift and a mid-stream restart. Keep the ground-truth clock independent of the estimator. Run the same cut list through the current relay and the new switcher. Compare the rendered output against the master, not merely the internal timestamps.

For a real media smoke test, the December 12 home recording contains a 1080p H.264 angle and a 720p H.264 reporter. Their first video timestamps are 0 and 0.910 s respectively. That 910 ms difference is a file property and cannot be used as the true camera offset. Use copies in an offline harness. Keep reporter eligibility unchanged in the live product.

For field evaluation collect overlapping fixed views of real play. Include midfield transitions, high balls, corners, crowded goalmouths, spare balls, occlusions, halftime changes and camera bumps. Split evaluation by match. Use a small independently reviewed set to validate AI-assisted labels and obtain permission before reusing recordings for training.

| Test | Proposed release gate |
|---|---|
| Timing | Over 10 minutes with ±50 ppm drift and 100 cuts, held-out pairwise p95 below 33.3 ms at 30 fps. Report worst case and unlocked duration separately. |
| Switching | p95 Take-to-first-new-program-frame below 150 ms for warm inputs. No backward time jump or repeated goal event. Report viewer delivery latency separately. |
| Audio | Preserve the existing single-camera A/V baseline across cuts. No double field audio, mute leaks or missing commentary. |
| Faults | Inject a 2 s stall, 500 ms offset jump, changing source ID, out-of-order frames, detector outage and lost wide view. Zero cuts to known invalid generations. |
| Resources | Four 1080p30 feeds for a full match plus halftime. Bound memory, maintain output cadence and measure actual AI fps, p95 decode age, GPU memory and buffer underruns. Repeat at 720p for lower-power hardware. |
| Tracking | Compare median and p95 ground-location error, valid coverage, false jumps and time to reacquire. Report aerial and occluded sequences separately. Do not improve apparent accuracy by dropping hard frames. |
| Directing | Blind-review equal sequences against current suggestions and a wide-only baseline. Measure lost-play seconds, bad cuts per 10 minutes, missed goals and operator overrides. Require no additional missed goals before enabling supervised automatic trials. |
| Operator | At 390 × 844, Take, Ignore and Lock remain reachable. A manual cut wins every race. Replays, reporting and layout changes are preserved. |

**Decision after the first field test.** If the second camera is correctly timed but rarely offers a useful shot, improve mounting and coverage. If both shots look good individually but cuts repeat motion, fix alignment before tuning the detector. If cuts are smooth but consistently late, inspect observation age, dwell and command-to-air time independently.

## 10. Repository references

- [Media pipeline and current measured behavior](../README.md#media-pipeline-and-recovery) and [sound/picture regression tests](../tests/test_av_sync.py)
- [Camera and phone control contract](camera-interface.md), [phone control](../camera_control.py) and [Falcon assignment lifecycle](../falcon_cameras.py)
- [Pitch geometry](../pitch_map.py), [AI worker](../ai_director_worker.py), [scoring](../director_scoring.py) and [operator suggestions](../ai_director.py)
- [Program switching and audio](../media_engine.py), [session and ISO recording](../recordings.py) and [dashboard API](../app.py)

The proposed modules, fields, metrics and release gates above are design work. The baseline descriptions refer to the revision at the top. No hardware-specific multi-camera mode is required.

## Fast cuts (moving cameras)

Switched on under Cameras → "Fast cuts". `fast_switcher.FastSwitcher` decodes every match camera
all the time and publishes one continuous local feed; the program relay reads that feed, so a
cut is a change of picture at the next frame, not a new relay (about 0.2 s at the viewer instead
of about 2.6 s). The clock is this computer's: a frame is placed by when it arrived, with the
smallest delay seen per camera, so jitter does not shake the picture. There is no reference
camera and nothing to calibrate; a camera that drops out is not available until it is back, and
the program keeps running. Cameras are not aligned to each other: a cut can jump by the
difference of their delays (typically 0.1 to 0.3 s).

- Sound: one match camera (the one switched on in the mixer) through every cut.
- Reporting cameras, replay, picture-in-picture and split use the regular relay; the supervisor
  puts the fast program back afterwards.
- Auto ("Arm automatic cuts"): executes the AI suggestions (picture scores, no pitch maps, so
  Falcon and Chameleon cameras that follow play are fine). The operator's cut wins and holds
  Auto for 10 s; Auto waits, and stays armed, during replay or a reporting camera.
- Check: `venv/bin/python tests/fast_smoke.py --inputs 4 --height 1080`.
- The setting is not kept over a restart of the Control Center.
