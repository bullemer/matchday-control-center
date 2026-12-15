# Matchday Control Center

A Linux dashboard for USB internet tethering, an application-owned Wi-Fi hotspot,
four match cameras and two reporting cameras, a live scoreboard, and a supervised encoder that streams to YouTube,
Facebook, Twitch and any other RTMP server at the same time, records and replays.

**XbotGo cameras:** an XbotGo Falcon connects directly, without a phone (see [below](#use-an-xbotgo-falcon-as-a-camera)). The companion phone app [Matchday Camera](https://github.com/bullemer/matchday-camera-android) (Android, formerly Chamelcon) turns an XbotGo Chameleon gimbal into a camera for this dashboard. It sends over SRT into a camera slot, reports battery and temperature, and takes tally, zoom and start/stop from here.

**New and experimental** (rehearse before a real match): [fast cuts](#fast-cuts-between-moving-cameras) in about 0.2 s between moving cameras, with optional automatic cuts; a [synchronised program](#rehearse-a-synchronized-program) of fixed cameras on one measured timeline; [live tactics](#live-tactics-and-match-review) with player positions, possession, heatmaps and a mini-pitch on the program; Falcon [SD recording and gimbal centring](#use-an-xbotgo-falcon-as-a-camera) from the dashboard.

**Scoreboard:** [Score67](https://github.com/bullemer/score67-de) ([score67.de](https://score67.de)) is a live scoreboard for football, basketball and tennis that is controlled from a phone. Its OBS overlay can replace the built-in scoreboard on the video: see [Scoreboard sources](#scoreboard-sources).

<p align="center">
  <img src="docs/screenshots/multiview.png" width="49%" alt="Main tab: program picture, output as viewers see it, and the six camera slots">
  <img src="docs/screenshots/cameras.png" width="49%" alt="Cams tab: four match cameras and two reporting cameras with their SRT links">
</p>
<p align="center">
  <img src="docs/screenshots/scoreboard.png" width="49%" alt="Scoreboard and match clock with the live overlay preview">
  <img src="docs/screenshots/recordings.png" width="49%" alt="Recordings tab: matches with highlights, clips and downloads">
</p>
<p align="center"><sub>Screenshots show demo data without cameras connected.</sub></p>

## Control a Chameleon gimbal camera

In **Cams**, select **Tracking (XbotGo, gimbal)** for the camera. On the phone, open [Matchday Camera](https://github.com/bullemer/matchday-camera-android) (formerly Chamelcon), choose **Chameleon gimbal** and, under **Send to**, **Matchday Control Center**. The app finds this laptop on the network by itself (or type its address or scan the slot's QR code); pick the matching camera slot and tap **Save**. Switch on **Follow the Control Center**. The camera card now shows controls for the phone stream, the Bluetooth gimbal connection and tracking. Connect the gimbal before starting tracking. Keep the app open on the phone while waiting for a remote stream start.

## Use an XbotGo Falcon as a camera

The Falcon films and tracks on its own. The dashboard can take its picture **directly, without a phone**: it asks the Falcon for its live stream and puts it into a camera slot unchanged (no re-encoding), where it behaves like any other camera.

1. Put the Falcon on the same network as this laptop (see below) and close the XbotGo and Matchday Camera apps: a Falcon serves one controller at a time.
2. In **Cams**, press **🦅 Use an XbotGo Falcon (no phone)** on the slot. The dashboard searches its networks and lists the Falcons it finds (id, address, firmware). Nothing has to be typed: a Falcon identifies itself.
3. Press **Use for this camera**. The picture appears within a few seconds. The slot's panel shows state, bitrate, battery, firmware and SD card, and lets you choose the **stream quality** (1080p 8 Mbit/s down to 360p; the Falcon encodes) and the **sport mode**.

   Changing between bit rates of one resolution is not noticed by anyone. Changing the **resolution** (1080p, 720p, 360p) reconnects the slot: about three seconds without a picture, like a camera that dropped off the Wi-Fi. While the Falcon is on air, cut to another camera first. Every quality choice keeps one resolution, so on a weak link the Falcon can only lower its bit rate by itself.

The assignment is saved. After a restart, a Wi-Fi dropout or switching the Falcon off and on, the dashboard finds it again and reconnects by itself, also when its address changed. While the Falcon does not send, the slot is offline like any camera that lost its connection. **📱 Use a phone for this camera instead** gives the slot back.

**Getting the Falcon onto the network.** A new Falcon only has its own hotspot. **📶 Put a Falcon on a Wi-Fi …** (in the same dialog) sends it a Wi-Fi name and password:

- A Falcon that is already reachable (home Wi-Fi, a router) gets the new network over that connection. This also works for the dashboard's own hotspot when the laptop has a second connection, for example a cable.
- A Falcon on no network is reached through its own hotspot: the laptop's Wi-Fi joins it for a moment (the hotspot password is derived from the Falcon's name) and then returns to where it was. This needs the Wi-Fi adapter free, so not while it runs the dashboard's hotspot.

The Falcon joins and saves a network only while that network is in range. With a single Wi-Fi adapter the laptop cannot run its hotspot and visit the Falcon's hotspot at once; in that case set the Falcon up once with [Matchday Camera](https://github.com/bullemer/matchday-camera-android) (**Setup → Add Wi-Fi network …**) while the dashboard's hotspot is on. After that the phone is not needed.

**SD card and gimbal.** The Falcon panel shows the SD card and how long the Falcon has been recording. **● Record on SD card** starts a recording on the Falcon itself, next to the live picture; pause, resume and **■ Stop SD recording** follow. If a pitch boundary is set on the Falcon it keeps to it, otherwise it records without one. A refusal is shown with its reason (no card, card full or unformatted, battery low, too hot, …). **Centre gimbal** lets the Falcon find its mechanical centre again: the camera turns, so it must be free to move and not on air; it is not possible while the Falcon records. The pitch boundary itself is still set in Matchday Camera. The direct connection needs the SRT library (`libsrt`, installed with ffmpeg on most systems) and the Python package `paho-mqtt`; tested with Falcon firmware 6.2.1.

**Through a phone instead.** Matchday Camera (Chamelcon 0.17.0 or later) can also forward the Falcon's picture over SRT into a slot: choose **XbotGo Falcon** in the app, tap **Connect**, send to this laptop's address and a free camera slot under **Setup**, and tap **Start sending** on the **Live** tab.

## Requirements and first launch

- Python **3.10+** on Linux, x86-64 or ARM64.
- `ffmpeg` and `ffprobe`, with libx264, AAC, drawtext, RTSP, and RTMPS support.
- NetworkManager / `nmcli`, an AP-capable Wi-Fi adapter, `iproute2`, and `ping`.
- Optional: `pactl` / PipeWire-Pulse or ALSA `arecord` for microphone discovery.
- Optional, for an XbotGo Falcon without a phone: `libsrt` (comes with ffmpeg on most systems).
- Internet is needed for the initial Python dependency and MediaMTX installation.
  The checked-in dashboard CSS and subsequent launches work without a CDN.

On Ubuntu, install the system prerequisites:

```bash
sudo apt install python3-venv ffmpeg network-manager iproute2 iputils-ping alsa-utils pulseaudio-utils
./start.sh
```

Open `http://localhost:5000`. Log in as **operator**. On first launch, a random
password is saved in `data/operator-password` with owner-only permissions. Read it
locally, or supply your own password through `MCC_OPERATOR_PASSWORD` before launch.
To change the login, edit `data/operator-user` and `data/operator-password` (one line
each) and restart, or set `MCC_OPERATOR_USER` / `MCC_OPERATOR_PASSWORD`.
Keep the password private; camera operators only need their camera publishing URL.
The application never stores a stream key on disk or intentionally logs it.

HTTP Basic authentication is intended for a trusted local network. Use a TLS
reverse proxy before exposing the control panel beyond it. To restrict the control
panel to the laptop, set `MCC_BIND=127.0.0.1`. Do not run the entire app as root;
NetworkManager operations require the user's normal NetworkManager/Polkit permission.

The launcher creates a venv and installs pinned Python dependencies when needed.
It uses Waitress with a single Python process. Do not deploy multiple independent
workers: the hardware process manager and live match state are process-local.

## Run with Docker (other Linux laptops)

The image bundles Python, ffmpeg, MediaMTX and Chromium, so a laptop only needs Docker,
NetworkManager and an AP-capable Wi-Fi adapter. It runs on Linux only: Docker on Windows
and macOS cannot control the laptop's Wi-Fi hotspot or USB tethering.

```bash
docker compose up -d --build
docker compose exec matchday cat data/operator-password
```

Open `http://localhost:5000` and log in as **operator**. Settings are kept in `./data` and
recordings in `./recordings`, next to `docker-compose.yml`; both are owned by root.

The container uses the laptop's network and its NetworkManager socket, so it runs as root
with AppArmor unconfined. Use it on a laptop dedicated to match day. USB microphones are
not passed through; use camera audio, or run `./start.sh` directly. Encoding uses the CPU,
so try a real stream before relying on a slower laptop.

## Match-day workflow

1. Connect the phone by USB and enable internet tethering. USB devices are detected
   through sysfs. USB ethernet adapters may also appear; confirm the selected device.
2. Start the hotspot. The app records the UUID of its own NetworkManager AP profile.
   Stop Hotspot only stops this profile; it never disconnects arbitrary Wi-Fi.
   Activating AP mode on an adapter currently used for Wi-Fi replaces that connection.
3. Connect camera phones to the hotspot and use the camera URLs shown in the UI.
   URLs use the detected hotspot address; previews use the host serving the dashboard.
   Use H.264 video and AAC audio for RTMP ingest. Preview audio support depends on
   the browser/codec; verify commentary at the broadcast output.
4. Select a camera and choose the sound: camera and mic audio start **Off** (the broadcast
   is silent until you pick a source), then Cam 1 commentary, Follow camera, or an available mic.
   A silent camera in Follow mode receives generated silence. If the chosen commentary
   source (Cam 1 or the USB mic) is missing or drops out, the picture stays on the
   selected camera with that camera's own audio (or silence) and the dashboard shows an
   audio warning; the chosen source is restored automatically when it returns.
   **Mute** (Main tab audio panel, Match mode, or key M in Match mode) silences every
   source on the broadcast at once — for a stoppage, an injury or a private word on the
   bench. Picture, scoreboard and the streaming connections keep running; unmuting restores
   the previous mix. Audio-source and level changes made while muted take effect on
   unmute. Mute lasts until it is switched off, including across camera cuts, and resets
   to off when the app restarts.
   **Mic noise gate** (Main tab, on by default at -45 dB): USB microphones stay about 30 dB
   down while nobody speaks, so crowd noise and stadium/PA music (GEMA → YouTube blocks)
   do not get through in the pauses. Set the threshold between the noise and your voice
   on the mic's IN meter. On/off switches live; a new threshold rebuilds the relay with a
   seamless cut (ffmpeg 6.1 ignores a live threshold change).
   **🎧 Listen in headset** (Main tab): choose the headset and switch it on.
   *Without my mic* (default) plays everything on air except the microphones — cameras,
   replays — from the MediaMTX path `monitor`, a second relay output that can never break
   the program; hear your own voice through the headset's sidetone. *Exactly YouTube*
   plays the final output (`final`), your own voice included 1-3 s late: for a quick check.
   Use a wired USB headset (or one with its own USB/DECT dongle): Bluetooth headsets drop to
   telephone quality with the microphone on and add delay; loudspeakers feed back into the
   microphones. Needs PulseAudio/PipeWire (not inside the Docker image). Gate and headset
   settings are kept in `data/audio.json`.
5. Switch on the platforms (YouTube, Facebook, Twitch, Custom RTMP), enter their stream
   keys, choose 1080p, 720p or 480p, and click GO LIVE. See *Streaming destinations*
   below. Each platform needs its own full upload (720p about 4.1 Mbps each); the panel
   shows the total. Use 720p or fewer platforms on a weak mobile connection. The app
   validates a camera relay before launching the output encoder. “Starting” is not
   “Live”: frame progress is required for live status.
6. Tap **Match mode** in the header for a one-screen sideline view: program preview
   (can be hidden), cut buttons with tally, audio source, score, clock and stream
   status. Keys 1–4 cut the match cameras, 5–6 the reporting cameras, 0 CAM REPLAY on a laptop keyboard. The mode is remembered per device,
   and hidden previews stop playing to save CPU, battery and Wi-Fi.
   Update scores and clock. Use **Scoreboard on video** in Setup or Match mode to hide
   or show the overlay without interrupting the stream. Scores and the clock continue
   while hidden, and the visibility setting is saved with the match.
   The overlay refreshes every half-second. Match state is
   saved after changes and every five seconds, and restored with the clock **paused**.
7. **Recording.** With "Also record to this laptop" on (the default), GO LIVE also
   records; **Record only** records without YouTube (no internet needed), and **Start
   recording** adds a recording to a running stream. Mark moments with **⭐ Mark
   highlight** (Main tab, Match mode, or key H in Match mode); a goal (+1) is marked
   automatically and withdrawn again by a −1 within two minutes. See *Recordings and
   highlights* below.
8. **Instant replay** (needs the recording on): **⏪ Replay** plays the last 6–20 s
   (choose in the Multiview panel), **🐢 Slow-mo** the same at half speed; in Match mode
   ⏪ / 🐢 or keys R / S. Any highlight of the running match can be replayed from the
   🎬 Recordings tab. See *Instant replay* below.
9. STOP ALL ends the broadcast on every platform (⏹ Stop on a platform's row ends only
   that one); a running recording continues until **Stop
   recording**. Stopping whichever runs last also stops the encoder and camera relay. Ctrl+C / SIGTERM also cleans up the
   managed media processes. The hotspot remains under its explicit start/stop controls.

## Media pipeline and recovery

Camera phones publish RTMP (port 1935) or SRT (UDP 8890) to `cam1`…`cam6`. A relay normalizes the
selected camera to H.264 at the stream resolution and stereo 48 kHz AAC on `program`. MediaMTX 1.21.2's
always-available program path supplies fallback video and silence when that publisher
is absent. A separate encoder reads the continuous program over loopback RTMP,
adds the scoreboard, and publishes the finished picture locally; each streaming
destination and the recorder copy it from there.

**Sound and picture.** A camera's sound and picture stay together through the whole chain: measured with a test camera that flashes and beeps at the same instant, the program, the outgoing stream, the recording and each camera's own recording are within about 30 ms of the camera itself, also after cuts and after a camera dropped out and returned. Three things matter for that, in case you change the pipeline: the dashboard reads cameras and its own finished picture over RTMP (H.264) or SRT (H.265), because ffmpeg places the two tracks of an RTSP feed apart; a relay starts a camera's sound and picture at the same instant (0.8 s after joining it); and what it publishes carries one AAC frame per packet. A cut takes about 2 s from the tap to the new picture, the same every time. Sound from a *different* source than the picture (a USB microphone, commentary from another camera) is not lined up automatically; a microphone has its own delay setting.

## Match cameras and reporting cameras

`cam1`–`cam4` are **match cameras**: they film the game, one at a time on air. `cam5` and
`cam6` are **reporting cameras** ("REP 1", "REP 2") for interviews and the surroundings.

- **Picture-in-picture / side by side** always involves a reporting camera: typically the
  game big and the interview small (Layout → main Cam 1, second Reporter 1). Two match
  cameras are never combined. Cutting to the camera in the inset shows it full screen;
  further cuts between match cameras keep the inset.
- **Sound:** the audio source (Off / Cam 1 / Follow / USB) applies to the match cameras.
  A reporting camera is heard whenever it is in the picture (full screen or inset) and
  never otherwise; untick "Sound while in picture" on its card (🎥 Cams) to keep it silent.
- **Own recording:** while recording, every publishing reporting camera is also recorded
  on its own (copy only, on air or not) into `recordings/<id>/iso/`, a new part after
  each reconnect. When the recording is saved they become MP4s, listed under
  "🎤 Reporting cameras" with their start time in the match recording.
- **Camera assignments** live on the 🎥 Cams cards. Choose a mount (fixed, tracking or
  handheld) and a shot role for each match slot. For example, use a tracking Chameleon
  as Main, a Falcon at Right goal and a fixed Tactical view as the **wide fallback**.
  Only one slot can be the fallback. Existing wide cameras start as Tactical.
- **Close-up and Mobile** are manual only. Choosing either clears that slot's fallback,
  removes it from AI suggestions and blocks automatic cuts to it. Manual cuts still work.
  Reporter slots remain manual. Other roles label the multiview and recording metadata
  and retain existing scoring. Roles stay with the slot when a phone reconnects or a
  Falcon takes its place. Assigning a role sends no movement commands.

### Remember a phone or Chameleon

1. Select the intended slot in Matchday Camera. For Chameleon choose **Tracking** on the
   dashboard and select the physical mount on Android. Verify the correct mount moves off air.
2. Open **Cams** and compare the eight-character phone code with the Android follow switch
   or iPhone dashboard status. For a Chameleon also compare the mount code with the Android
   chooser. Check the preview and click **Bind**. Each phone and mount can belong to one slot.
3. Reconnect using that slot. Control Center remembers the binding across restarts. A
   conflicting report leaves the saved assignment in place. If replacing equipment, stop
   the old publisher and use **Release** before binding the replacement. Roles stay with
   their slots. A direct Falcon uses the existing Falcon assignment and removal controls.

Legacy phones can report to unbound slots. Binding checks self-reported device IDs for
controls, settings and phone uploads. Keep the camera password enabled. SRT and RTMP still
use their own publishing credentials. Verify the preview before cutting or restoring calibration.

### Camera recovery

The **Cams** card shows on-air tally separately from input health. A phone can report
before publishing. **Discovered** means it is reporting without a binding. **Identified**
means the bound phone is reporting. Both are still waiting for video.

When a publisher starts or changes, its slot enters **Stabilizing**. The media supervisor
requires a video track, two consecutive increases in incoming bytes and at least three
seconds of observation. At the usual two-second polling interval this takes about four
seconds from detection. A stall, counter reset, replacement publisher or prolonged loss
of status removes the input from automatic selection. Other slots keep their progress.

**Checking** means a bound phone owes a fresh report or its stream has not been confirmed.
For a bound tracking Chameleon, check that the gimbal is connected and tracking is on.
Use the phone or the existing dashboard controls to resume tracking. A Falcon must have
a live bridge. **Conflict** means another device tried to use the slot. Check the assignments.
The warning clears 45 seconds after the last conflicting report.

**Ready** indicates stable input traffic. The AI Director additionally checks the age of
the decoded frame and excludes frozen pictures. These checks do not measure synchronization
or prove the camera is still aimed correctly. Manual cuts remain available. Recovery
does not initiate a new pan, zoom, tracking session or automatic cut.

### Measure camera timing before kickoff

Open **Cams → Camera timing**. Choose two to four match inputs and a reference (prefer
the fixed wide), then **Start measuring**. The inspector opens one additional read-only
RTSP decoder per selected input. Start with two on a busy laptop. It only measures timing.
It leaves the program, audio, AI reader, camera settings and cut policy unchanged.

1. With the cameras off air, aim them at one screen. Fill the center third of every
   picture with the same screen. Wait for the selected inputs to show Reference or
   Learning. **Show calibration board** alternates between light and dark for about
   13 seconds. Keep the screen visible and the browser tab in front. Esc cancels.
2. Wait for the next dashboard update. The reader needs eight recognizable transitions
   with the expected spacing. A regular blink or a missed edge is insufficient. If a
   camera stays in Learning, check framing, focus and screen brightness, then repeat.
   Outside controlled lighting, check that the board count advanced on each input.
3. Repeat with the same readers running after at least a minute for a drift estimate.
   Prefer several runs over ten minutes. Frame quantization makes small drift hard to
   distinguish over short intervals. Check again at halftime. **Stop measuring** frees
   the decoders and discards the session. Closing the panel keeps measurement running.

| Reading | Interpretation |
|---|---|
| Arrival Δ | Median difference between packet delivery times at the two probes for the last eight matched events. Positive means later than the reference. Includes reader buffering. |
| PTS correction | Add this to that reader's local media timestamp at the calibration anchor to align it with the reference. RTSP readers can have different clock origins. Never use this number as an SRT delay setting. |
| Drift | Estimated correction rate in parts per million from matched events at least 60 seconds apart. A positive value means the correction increases over time. |
| Check p95 | 95th percentile of absolute alignment errors on two held-out edges per run. With just two checks it is the larger error. A small value alone cannot demonstrate live switching accuracy. |
| Age | Time since the last matched board. Measurements expire after 15 minutes. A reconnect or timestamp reset requires a new board. |

The probe keeps the last eight recognized runs per input in memory. A pair needs both
boards to finish within four seconds of each other. Pairwise details include the worst
held-out error, raw PTS, time base, frame count and demux-to-decode time. Degraded means
at least one frame of p95 error at 30 fps or an estimated correction above 1,000 ppm.
Measurement alone leaves the program untouched. All offsets are relative to the reference.

For offline checks run `venv/bin/python scripts/benchmark_sync.py` for synthetic ±50 ppm
cases, or add two to four recording paths containing the same board runs in the same order.
The first recording is the reference for its pairs. File decoding does not measure live
arrival differences. Run `venv/bin/python tests/sync_smoke.py` for a 12-frame loopback
test with FFmpeg and the local MediaMTX binary.

### Rehearse a synchronized program

This is an experimental, opt-in mode. Keep a regular camera available and read
[the validation results](docs/multicamera-validation.md) before using it. No device
firmware updates are required.

1. Choose **Cams → Shot policy** on each match slot. Selection, coverage, box margin,
   tracking preference and dashboard zoom limits persist with the slot. The role chooses
   a default zone. Left and right refer to the calibrated pitch. Close-up, mobile and
   reporter views stay manual. Local tracking stays on the Falcon, Chameleon rig or phone.
   A coverage setting cannot constrain a physical motor. A dashboard zoom lock does
   not prevent someone touching the phone.
2. Measure two to four 16:9 feeds together. Use a fixed tactical wide as the reference.
   Under **Cams → Aligned program**, select 720p or 1080p and a delay (300–1500 ms).
   Allow extra headroom for Wi-Fi jitter. Try 1250 ms for four cameras. **Prepare buffer**
   starts a separate local encoder. Its actual delay rounds up to whole 30 fps frames
   and can increase for slow feeds. Check each preview, signed frame error, video holds
   and audio fills. Avoid using a buffer that accumulates holds or fills.
3. Disable Follow and select only the reference camera for field sound, or mute camera
   inputs. The mixer adds the buffer duration to the USB mic delay. Check it by ear. **Take aligned program** changes the
   program immediately, including an active broadcast or recording. Existing camera
   buttons cut on the shared timeline. **Return to regular program** detaches the relay.
   **Stop buffer** also releases buffered media. Stop measurement separately.
4. For analysis, restore the actual match framing after using the timing board. Set
   pitch landmarks on fixed views. Use at least five well-spaced marks and check the
   fit. Enable AI Director, then Suggest. While a buffer is running, the worker analyzes
   its time-matched views. Play shows detections, short predictions, nearby players
   or uncertainty. The half-second forecast assumes a grounded ball and steady motion.
   A goal proposal needs corroboration and room in the actual frame.
5. For a supervised rehearsal only, choose **Allow Auto** on the fixed tactical wide
   reference and at least one other fixed, mapped and ready angle. Verify the devices,
   framing and pitch maps in person. Take the aligned program, then **Arm automatic cuts**.
   **Stop Auto** disarms immediately. Permissions persist, arming is temporary. Manual
   cuts hold Auto for ten seconds. Ignore, clock changes, stale analysis, replay and
   changes to approved views cancel automation. Check status and rearm explicitly.
   Auto never sends movement commands. A moving Falcon or Chameleon can contribute
   video and be cut manually. Its moving image has no valid fixed ground projection.

Switching to a reporter, a layout, replay or a relay rebuild can return to the regular
program. Check the mode before resuming. Returning from a delayed feed can jump forward
in match time. Measurements expire after 15 minutes. A missing selected picture is
held for at most 15 frames before the aligned publisher stops. The ordinary watchdog
can restore a healthy regular feed. There is no unattended full-match failover guarantee.
A new measurement and framing check are necessary after a camera reconnects.

The local AI worker receives the latest aligned JPEG group through a private temporary
directory. Each group replaces the previous one. With a recording active and AI suggestions
enabled, the session folder can contain a sampled, versioned `director.jsonl` with
timing, play, scores and decisions. The ordinary cut log remains the record of takes.

### Material for automatic cutting

- **📹 Also record each match camera separately** (Live Stream & Recording panel, saved
  in `data/recording.json`): every publishing match camera is recorded as it arrives
  (copy only, no CPU; about 2.7 GB per hour per camera at 6 Mbit/s) next to the
  broadcast, like the reporting cameras. The recording-time estimate counts them.
- **Cut log:** every change of what is on air (camera, replay, layout) is logged in the
  session with its place on the recording timeline, wall-clock time and who chose it
  (`start`, `manual`, `auto`, `replay`). Download it as CSV from the recording's card
  (✂ … cuts logged). Together with the separate camera files these are the reference
  for testing an automatic camera choice against the operator's.
- GO LIVE starts on a match camera; a reporting camera only if no match camera publishes.

### Fast cuts between moving cameras

**Cams → Fast cuts → Switch on.** Every match camera is decoded all the time and the program
runs through one local feed, so a cut takes a fraction of a second (about 0.2 s at the viewer)
instead of two to three. Nothing has to be measured or calibrated: this works with cameras that
follow play, such as a Falcon or a phone on a Chameleon. Cameras are not aligned to each other,
so a cut can jump by the difference of their delays (typically 0.1 to 0.3 s).

- One match camera supplies the sound through every cut: the one switched on in the mixer.
  Follow and a second match camera's sound are not possible while fast cuts are on.
- Reporting cameras, replays and picture-in-picture use the regular relay; the fast program
  comes back by itself afterwards. A camera that drops out is skipped until it is back.
- **Arm automatic cuts** lets the AI Director cut on its picture scores (needs AI Director
  with Suggest). Slots set to Manual only are never chosen. A manual cut holds Auto for ten
  seconds. Auto pauses, and stays armed, during a replay, a reporting camera, a zoom or
  gimbal command, or while the analysis restarts. **Stop Auto** (bottom right) ends it.
- The setting is not kept over a restart of the Control Center. Check with
  `venv/bin/python tests/fast_smoke.py --inputs 4 --height 1080`.

### Live tactics and match review

**AI Director → Live tactics** turns the AI Director's detections into a picture of the game.
Choose a camera (or **Aligned cameras**) and both shirt colours, then **Start analysis**.

- **Any camera, including moving ones:** player tracks with short IDs and team colours,
  and the ball, drawn on the picture. Grey means the team is unknown.
- **A fixed camera with a checked pitch map** (at least five well-spaced marks, fit error up
  to 3 m): positions in metres on the pitch, ball possession, a heatmap per team, space
  control, the visible team shape, and **Show pitch on program**, a mini-pitch in the
  bottom right corner of the broadcast and the recording. With the synchronised program,
  two or more mapped cameras are merged.
- **Recordings → Review tactics:** while recording, about two samples a second are saved
  with the match. Scrub the timeline next to the video, switch the layers and download
  CSV or JSONL. The live totals continue after a recorder interruption, Stop/Start or a
  server restart, and match the saved review.

IDs follow short tracks, not named players; possession counts only clearly attributed
seconds. The analysis never moves a camera or cuts. Read the
[operator guide](docs/live-analytics.md) before using it, and the
[G–M roadmap](docs/multicamera-blueprint.md#gm--live-tactics-and-match-review) for what is planned.
Existing installations add the tracker with `ai-venv/bin/python -m pip install lap==0.5.12`.

### Camera input settings (RTMP or SRT)

Each camera card in 🎥 Cams has:

- **RTMP / SRT** — which link the card, QR dialog and tally page show. Both are always
  accepted. RTMP works with every camera app. SRT (Larix Broadcaster, Moblin, OBS,
  ffmpeg) is steadier on weak Wi-Fi: it resends lost packets within a fixed **delay**
  (80–2000 ms, default 300; more = steadier but later picture) and allows H.265.
  SRT link: `srt://<laptop>:8890?streamid=publish:camN[:camera:<password>]&latency=<µs>`;
  the QR dialog also lists the separate fields (server, stream ID, latency, passphrase).
- **🔒 Encrypt** (SRT) — the camera must send with the generated passphrase (AES); others
  are refused. Changing it reloads MediaMTX: only that camera reconnects.
- **Quality** — what to set in the camera app (resolution, 30 fps, bitrate, keyframe 1 s),
  shown on the card, in the QR dialog and on the tally page. Defaults: match cameras
  1080p · 6 Mbit/s, reporting cameras 720p · 3 Mbit/s.
- **📥 Input line** — what actually arrives: protocol, codec, picture size, bitrate, and
  for SRT the packet loss (before resends) and round trip. Amber with a hint when the
  bitrate is under half the recommended one, more than 2 % packets are lost, or the
  picture is smaller than recommended.

Settings are saved in `data/cameras.json` (mode 0600: it holds passphrases). The tally
page (no login) never shows a link that contains a password or passphrase. H.265
cameras may not show in the browser preview on every device; cuts, recording and the
stream are not affected.

## Streaming destinations

| Platform | Default server (editable under **Server**) | Key |
|---|---|---|
| YouTube | `rtmps://a.rtmps.youtube.com:443/live2` | YouTube Studio stream key |
| Facebook | `rtmps://live-api-s.facebook.com:443/rtmp` | Live Producer stream key (may contain `?`, `=`, `&`) |
| Twitch | `rtmps://ingest.global-contribute.live-video.net/app` (Twitch "Default"; regional servers from ingest.twitch.tv) | Twitch stream key |
| Custom RTMP | none: enter the `rtmp://` or `rtmps://` server | optional |

Every platform gets its own copy of the same stream (no extra encoding, so no extra CPU),
its own status (LIVE / CONNECTING / RECONNECTING / FAILED with the reason) and its own
reconnect timing: one platform failing never interrupts the others or the recording.
The header shows ON AIR while any platform is live. Platforms can be added (▶ Start on
the row) or stopped (⏹ Stop) while live. On/off choices and servers are remembered per
device; stream keys are never stored.

The stream meets the common requirements of all three platforms: H.264 up to 1080p30,
AAC 48 kHz 128 kbps, a keyframe every 2 s, constant bitrate. 720p uses 4 Mbps, the top
of Facebook's and YouTube's recommended 720p range. With Facebook, depending on how the
key was created, the broadcast may only become public after **Go live** in Live Producer.
Upload is the limit: three platforms at 720p need about 12.4 Mbps of steady upload.

**Encoder** next to the quality setting:

- *Software (CPU)* — the default.
- *Intel graphics* (VAAPI) — the final picture on the Intel/AMD chip: about a third of
  the encoder's CPU load, a slightly softer picture at the same bitrate.
- *NVIDIA GPU* (NVENC) — the camera relays (re-encoded at every cut) **and** the final
  picture on the NVIDIA GPU; cameras are also decoded on the GPU. Measured on this
  laptop (RTX 2000 Ada, two 1080p cameras, record-only): relay + encoder CPU at 1080p
  141 % → 41 % of one core, at 720p 103 % → 63 %; cut time unchanged.

The choice is tested when you pick it. Relays use it from the next cut, the final
encoder from the next start. A failing hardware encoder falls back to software at once
(an NVIDIA relay that does not start is retried in software within the same cut).

The final encoder uses two filter threads, six H.264 encoder threads, and explicit
YUV420 overlay composition to reduce CPU overhead. Resolution, bitrate, the
`veryfast` preset and the 30 fps target are unchanged. Short synthetic 1080p PiP
benchmarks on an Intel Core Ultra 7 155H measured about 35% less CPU across the
sampled media processes; actual savings depend on footage and hardware. This does
not enable hardware encoding or remove the separate relay stage.

STOP cancels an in-flight GO LIVE operation, including camera readiness checks; a cancelled
start cannot launch an encoder afterward. Duplicate starts are rejected.
Audio changes are serialized with cuts so Follow camera applies to the newly selected
camera, and meter highlights report the actual unmuted relay inputs. Compact meters
show all active mixed inputs rather than guessing an input.

The program preview is before the scoreboard overlay; its audio meter measures the
local program, not YouTube reception. Clipboard denial offers a manual copy fallback.

A cut probes the new source and starts the new relay while the old one stays on air
(relays alternate between two local control ports, so both can run briefly). Probing
and waiting for frames never block STOP, status, or other controls; a newer cut
supersedes one still in progress, and STOP aborts it. The handover itself is not
frame-accurate, but the fallback picture is no longer shown during a cut.
An invalid source leaves the existing relay intact. A failed replacement preserves
the previous selection for recovery. Audio changes also restart the relay.

Media processes run under a small watchdog, so they exit if the control app dies
(even with SIGKILL) instead of continuing to stream. MediaMTX is restarted
automatically if it exits, whether or not the stream is live.
A separate encoder watchdog checks output every half-second independently of slower
camera recovery and microphone probes. The supervisor monitors advancing frames, reports stalled output, and retries failed
encoders with bounded backoff. Active-camera loss leaves program fallback available;
the selected source is retried when it returns. The dashboard reports fallback and
connection loss explicitly. “Live” indicates the local encoder is producing output;
check YouTube Studio, Live Producer or the Twitch dashboard to confirm platform-side reception.

MediaMTX's control API and RTSP transport are loopback-only. Program publishing is
loopback-only. By default anyone on the hotspot can publish a camera. To require a password,
set `MCC_CAMERA_PASSWORD`; it is then part of every link and QR code on the dashboard, and
any saved camera link, including the Raspberry Pi's, must be updated. Preview reading is available on the LAN. A camera that reconnects
takes over its own stale session, so do not give two phones the same camera link. Publishing to the output encoder's `final` path is loopback-only too. Ports: TCP 5000 (control), 1935 (camera
RTMP), 8888 (HLS), 8889 (WebRTC signaling), and UDP 8189 (WebRTC media).
Firewall diagnostics distinguish listening sockets from verified remote reachability;
they do not claim that a matching rule or a listening socket guarantees access.

MediaMTX is downloaded for the host architecture, checked against the release's
SHA-256 manifest, and extracted as a single regular executable. An incompatible
existing binary is rejected; move it aside to provision the supported version.
Generated configuration, certificates, credentials, and match state are under `data/`.
Never commit this directory. MediaMTX is not automatically upgraded on launch.

## Recordings and highlights

The recording is the finished broadcast picture, scoreboard included, at the selected
quality (about 2 GB per hour at 720p, 2.7 GB at 1080p). Files are under `recordings/`
next to the app; set `MCC_RECORDINGS_DIR` to use another folder or drive.
Recording refuses to start with less than 3 GB free and stops (and saves) by itself
below 1 GB.

Pipeline: the output encoder publishes its finished picture to the local `final` path.
The streaming connections and the recorder only copy that stream (no second encode), so a
platform outage reconnects that platform alone and never interrupts the recording.
The recorder writes crash-safe MPEG-TS parts; if the encoder or recorder restarts, the
recording continues in a new part and the gap is short. Stopping joins the parts into
one MP4 (`<date>_<Home>-vs-<Away>.mp4`). If the app stops mid-recording, the parts are
joined automatically at the next start, or with **Finish saving**.

The **🎬 Recordings** tab lists every recording: download or watch the MP4, delete it,
and work with its highlights. Each highlight shows its time in the recording, the match
clock and the score; change its type (Goal, Chance, Save, Card, Foul, Other) or remove
it. **🎬 Clip** cuts 20 s before to 10 s after the mark without re-encoding (the cut
starts on the nearest keyframe, at most 2 s earlier); clips also work while the match is
still being recorded. **Build highlight reel** joins all clips in match order into
`highlights.mp4`. **YouTube chapters** gives a ready-to-paste chapter list for the
description of the uploaded recording (it matches this file, not YouTube's own
live-stream archive).

## Instant replay and CAM REPLAY

**CAM REPLAY** is a fourth source next to the cameras (🎬 CAM REPLAY cut button; REPLAY
and key 0 in Match mode). In the Multiview panel, choose the moment on its timeline: drag
the slider over the running recording, step with ◀ 10 s · ◀ 1 s · 1 s ▶ · 10 s ▶, jump
with ⏭ Near live, or tap a ⭐ highlight mark (5 s before it). A still preview shows the
chosen moment. **▶ Play** or **🐢 Play slow** puts CAM REPLAY on air from there; it
plays on (holding its last frame once it reaches what has been recorded) until you cut
to a camera. The quick **⏪ Replay / 🐢 Slow-mo** buttons (keys R / S) play the last
6–20 s and return to live by themselves.

A replay plays part of the running recording into the program: the picture as it was
on air (layout and the scoreboard of that moment included) with a red **REPLAY** label,
while the live commentary mix (and mute) continues over it. The live scoreboard is
hidden during the replay so the two never overlap. The replay starts 1.5 s behind the
live recording edge; a highlight replay runs from 8 s before to 4 s after the mark.
When a quick replay's clip ends, the program returns to the live camera by itself: the
live relay starts as long before the end as a cut takes on this laptop (measured), and
holds the replay's last frame if it is not ready yet. **⏹ Back to live**, any camera cut, a layout change or
STOP ends a replay at once. Camera tallies do not show ON AIR during a replay.
Replays show the angle that was on air; other angles would need per-camera recording.

For cuts and replays a new relay starts while the current one stays on air, and
MediaMTX hands the program over the moment the new relay publishes. A cut that fails
leaves the current picture on air. The fallback loop gives a new publisher 100 ms to take over
before showing the first frame of the “Back in a moment” card. Viewers keep the
previous picture across a brief handover and see the card during a sustained outage.

Highlight marks, replays and the CAM REPLAY timeline use what has actually been
written to the recording, not the wall clock, so they stay exact even if the stream
falls behind real time (for example while no camera is available).

## Video layouts

Use **Layout** above the program preview in Match mode, or beside Multiview in Setup.
Choose **Full-screen**, **Picture-in-picture**, or **Side-by-side (50 / 50)**, select
Main camera and Second camera, and apply. PiP uses half the output width and height
(one-quarter of its area) in a selectable corner. Side-by-side puts the main camera
on the left and the second on the right; both pictures fit without stretching or cropping.
Audio remains under the existing audio controls; Follow camera follows the main camera.
The scoreboard is applied over the composed output, so top corners are preferable for PiP.

If the second camera disappears, recovery rebuilds a main-only view and restores the
chosen composition when it returns. Main-camera loss uses the existing program fallback.
Layout changes replace the relay while keeping the output encoder alive; the current
picture stays on air until the new layout is ready. Layout selections are kept for the current app session.

## Scoreboard sources

“Scoreboard on video” in Match mode or Setup hides/shows the selected scoreboard
without stopping the stream. Scores and clocks keep running while hidden.
In Setup → Scoreboard & Match Clock, choose **Built-in scoreboard** or
**Score67 OBS overlay**, then click **Apply scoreboard source**.

For [Score67](https://github.com/bullemer/score67-de), paste its “Copy OBS overlay link”, for example
`https://score67.de/s/your-board/overlay`. Keep the `k` access key on private links.
The viewer link is also accepted and converted to an overlay link. Position, view,
language and delay options are preserved; `preview=1` is removed for transparency.
Control the external scores, clock and design in Score67. The local match controls
are disabled while that source is selected. The master visibility switch works
with both sources, and the choice/link are saved locally with the match.

A headless Chromium browser renders Score67 at its OBS viewport (1920 × 1080).
Transparent frames refresh about twice per second and are scaled onto the final
stream, including PiP/split layouts. This suits a scoreboard clock; it is not a
full-frame-rate browser animation source. The authenticated preview in Setup shows
the rendered overlay; the camera/program previews remain before the scoreboard.
Chromium closes when Score67 is hidden or deselected. A failed page is cleared and
retried automatically; lost state updates show a connection warning while Score67
keeps the last received scores. Score67's own hidden/no-match state also produces
an empty overlay.

`start.sh` installs the pinned Playwright runtime and Chromium when dependencies
change. Manual setup: `venv/bin/python -m playwright install chromium`.
If Chromium reports missing system libraries, install its platform prerequisites.
Built-in scoring and video streaming still work if the browser cannot start.
The private link is stored in `data/match.json` (mode 600); do not share that file.

## API

All routes require the operator login. POST requests require JSON objects and reject
cross-origin browser requests. Successful actions return `{ "ok": true, "message": ... }`;
failed actions use an error HTTP status and `{ "ok": false, ... }`.

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/status` | Nested `network`, `cameras`, `mediamtx`, `stream`, `scoreboard`, audio devices, firewall diagnostics |
| POST | `/api/network/usb-connect` | Connect detected USB ethernet |
| POST | `/api/network/hotspot-start` | Start/update owned hotspot with `ssid`, `password` |
| POST | `/api/network/hotspot-stop` | Stop owned hotspot only |
| POST | `/api/stream/start` | `destinations`: `{youtube\|facebook\|twitch\|custom: {key, server?}}` (or legacy `stream_key` = YouTube), optional `profile`: `1080p`, `720p` or `480p`, `record`: also record. While live, adds platforms not yet running |
| POST | `/api/encoder` | `encoder`: `software` (default), `intel` (VAAPI, final picture) or `nvidia` (NVENC: relays + final picture). The older `hardware`: true/false means intel/software. Falls back to software if the chip fails |
| POST | `/api/recording/match-cameras` | `on`: true/false — also record every match camera separately |
| GET | `/recordings/<id>/cuts.csv` | The session's cut log |
| POST | `/api/stream/stop` | Stop all platforms, or one with `destination` (a recording continues) |
| POST | `/api/recording/start` | Record to this laptop, optional `profile`; adds to a running stream |
| POST | `/api/recording/stop` | Stop recording and save the MP4 (streaming continues) |
| POST | `/api/replay` | Instant replay: `seconds` (3–30) and `speed` (1 or 0.5), or `marker` (highlight id); CAM REPLAY: `start` (timeline seconds), `speed`, `hold: true` |
| GET | `/api/replay/timeline` | CAM REPLAY timeline: replayable length (`edge`) and highlight marks |
| GET | `/api/replay/frame?t=` | JPEG still of the recording at a timeline position |
| POST | `/api/replay/stop` | Back to live now |
| POST | `/api/markers` | Mark a highlight now on the running recording, optional `label` |
| GET | `/api/recordings` | Recordings with highlights, chapters and free disk space |
| POST | `/api/recordings/<id>/markers/<marker>` | `label`, or `delete: true` |
| POST | `/api/recordings/<id>/markers/<marker>/clip` | Cut the highlight clip |
| POST | `/api/recordings/<id>/reel` | Join all highlight clips into `highlights.mp4` |
| POST | `/api/recordings/<id>/finalize` | Join an unfinished recording's parts |
| POST | `/api/recordings/<id>/delete` | Delete a recording with its clips |
| GET | `/recordings/<id>/<file>` | Watch a recorded file; `?download=1` to download |
| POST | `/api/switch/<cam_id>` | Operator cut to cam1…cam6. External requests cannot authorize automatic cuts. |
| POST | `/api/cameras/<cam_id>` | Save slot settings including `shot_role` and partial `shot_policy` updates in `data/cameras.json` |
| POST | `/api/production` | `action` is fast_on, fast_off, prepare, take, detach, stop, arm or disarm. Prepare accepts `profile` and `delay_ms`. |
| POST | `/api/camera-sync` | Camera timing: `{action: start, cameras: [...], reference}` or `{action: stop}` |
| POST | `/api/cameras/<cam_id>/binding` | Bind the phone or Chameleon that reports for the slot (`installation_id`, `mount_id`); `release: true` releases it |
| GET, POST | `/api/tactics` | Live tactics: state, sample and totals; POST `enabled`, `graphic`, `source`, `home`, `away` |
| GET | `/api/recordings/<id>/tactics` | Recording analysis for review; `?format=csv` or `?format=jsonl` to download |
| GET | `/api/production/preview/<cam>` | Current aligned JPEG when available |
| GET | `/api/falcon/find` | XbotGo Falcons on the laptop's networks: id, address, firmware, slot in use |
| POST | `/api/cameras/<cam>/falcon` | `{id, host?, quality?}` take a Falcon's picture directly into the slot; `{remove: true}`; `{quality}`; `{mode}` (sport mode); `{record: start\|pause\|resume\|stop}` SD recording; `{recenter: true}` |
| GET, POST | `/api/falcon/setup` | GET: Falcons that can be put onto a Wi-Fi; POST `{id, route: network\|hotspot, host?, ssid, password}` sends the network to the Falcon |
| POST | `/api/layout` | `mode`: single/pip/split, `main`, `secondary`, `position`: top-left/top-right/bottom-left/bottom-right |
| POST | `/api/audio/mute` | `muted`: true/false — master mute of every source, mixer kept |
| POST | `/api/audio-source` | `mode`: `cam1`, `active`, or `usb:<device id>` |
| GET | `/api/audio/devices` | Audio devices |
| POST | `/api/scoreboard/update` | Names/scores, atomic `team` + `delta`, `visible`, `source` (builtin/score67), `overlay_url` |
| POST | `/api/scoreboard/clock` | `action`: start/pause/reset/set_half; `half`: 1 or 2 |
| GET | `/api/scoreboard` | Match state and overlay render status |
| GET | `/api/scoreboard/preview` | Authenticated transparent Score67 PNG |

Network/audio/firewall diagnostics are collected in a shared background worker;
opening additional dashboards does not start additional probe subprocesses.

## Development and validation

```bash
venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
npm ci
npm run build:css
npx playwright install chromium
npx playwright test
PATH="$PATH" venv/bin/python tests/media_smoke.py
PATH="$PATH" venv/bin/python tests/monitor_smoke.py   # gate + headset monitor, ~1 min
```

`monitor_smoke.py` also needs `pactl`: it loads two temporary null sinks (a fake
microphone playing a test tone and a stand-in headset — nothing is audible) and unloads
them at the end.

The media smoke test requires a provisioned `mediamtx` binary plus ffmpeg/ffprobe.
It uses synthetic cameras and private loopback test ports (21935, 28554, 29997).
The simulated YouTube destination is another local MediaMTX path and a local ffmpeg RTMP
server stands in for a second platform: it never contacts a platform or changes networking. It checks startup, repeated cuts with the same output
encoder PID, active-camera disconnect/fallback, recovery to another camera, and automatic restart after encoder failure.
Browser tests run a separate fixture on port 25000 with mocked hardware.

A real venue rehearsal is still required for physical USB tethering, AP driver/Polkit
behavior, microphone capture, phone WebRTC compatibility, and reception on YouTube,
Facebook and Twitch (keys, upload bandwidth).
Local recording, audio meters, QR onboarding, and adaptive bandwidth control remain
possible future features; they are not implemented by this reliability repair.

Optional browser/encoder integration check: `venv/bin/python tests/overlay_smoke.py`.
Pass a local `score67-de/backend` path to exercise its actual OBS template and scripts.
