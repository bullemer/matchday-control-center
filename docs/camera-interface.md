# Matchday camera interface (version 1)

How a camera app (Matchday Camera for Android, Matchday Camera for iPhone, or any other app)
finds the Matchday Control Center, sends its picture and reports to it.
The Control Center owns this interface; the camera apps follow it.

Version 1 describes what the Control Center does today. Rules for changes are at the end.

## 1. Finding the Control Center

The Control Center announces itself on the local network with Bonjour / mDNS (DNS-SD):

| Item | Value |
|---|---|
| Service type | `_matchday._tcp` |
| Instance name | `Matchday Control Center on <computer name>` (at most 63 bytes) |
| Port | the HTTP port of the Control Center (5000) |
| TXT `path` | `/` |
| TXT `api` | version of this interface: `1` |
| TXT `srt` | SRT port for all camera slots: `8890` |
| TXT `rtmp` | RTMP port: `1935` |

Camera apps:

- Search when the screen opens and again regularly (every 15 s is fine): the laptop can get a new
  address on the same network, or the phone can move between the field router, the laptop's
  hotspot and a home network.
- Use the **IPv4** address of the found service. The laptop announces itself on every network
  interface it has (also virtual ones that phones cannot reach); a phone only sees the
  announcement on the network it shares with the laptop.
- Take the SRT and RTMP ports from the TXT record. If a TXT entry is missing (older Control
  Center), use 8890 and 1935.
- If `api` is higher than the version the app knows, keep working with what it knows: newer
  versions only add things (see "Changes").
- Never need the search: an address typed in by hand, or a link from the slot's QR code, must
  always work as well. Bonjour does not reach across every router, and some networks block it.
- If more than one Control Center answers, let the operator choose; never switch on your own
  while a stream is running.

## 2. Camera slots

The Control Center has six slots: `cam1` … `cam4` film the match, `cam5` and `cam6` are for
reporters. A camera uses exactly one slot; two cameras on one slot disturb each other.
The operator chooses the slot in the app (or the QR code carries it).

## 3. Sending the picture

### SRT (preferred)

The camera is the SRT caller, the Control Center (MediaMTX) listens.

```
srt://<host>:8890?streamid=<stream id>&latency=<latency>[&passphrase=<passphrase>]
```

| Part | Value |
|---|---|
| stream id | `publish:<slot>`, or `publish:<slot>:camera:<camera password>` when a camera password is set in the Control Center |
| latency | SRT latency. Links made by the Control Center give it in **microseconds** (ffmpeg style, e.g. `400000`); apps may write milliseconds. A value above 10000 is microseconds. The Control Center uses 80–2000 ms per slot. |
| passphrase | only when the slot has encryption on: 10–79 characters `A-Z a-z 0-9 _ -`, AES |
| video | H.264 or H.265, one keyframe every 1–2 s |

The stream id is URL-encoded in links (`publish%3Acam3`). The QR code and "Copy link" of each
slot carry exactly this link; an app that receives it fills address, slot, latency, camera
password and passphrase from it.

### RTMP (fallback)

```
rtmp://<host>:1935/<slot>[?user=camera&pass=<camera password>]
```

H.264 only. Used by cameras that cannot send SRT.

## 4. Reporting to the Control Center

While it is connected to a slot, the app reports its state and receives what the operator wants:
on-air light, settings, zoom and commands. The phone always calls out; the Control Center never
connects to the phone.

```
POST http://<host>:<HTTP port>/api/camera-report/<slot>
Content-Type: application/json
X-Camera-Password: <camera password>       (only when one is set)
```

The body is at most 4 KB. The answer is JSON: `{"ok": true, …}`.

### Long poll

1. The first report gets an answer at once. It contains the current `zoom_seq`, `tally` and,
   for apps that follow the Control Center, `config` and `config_key`.
2. Every following report sends back what the app already has (`zoom_seq`, `tally`,
   `config_key`, `tuning_key`) and `"wait": true`. The Control Center then holds the request
   until something changes (operator zoom, on-air light, settings, command), at most 28 s.
   While the app reports a control session (gimbal screen), at most 4 s.
3. The app sends the next report as soon as the answer arrives. On an error it waits about 10 s.
4. Without contact the app must not keep showing the on-air light: the state is unknown.

Use a read timeout of at least 40 s.

### Fields the app sends

All fields are optional unless marked. Unknown fields are ignored; wrong values are refused
with HTTP 400.

| Field | Type | Meaning |
|---|---|---|
| `installation_id` | UUID string | Random persistent ID for this app installation. Keep it across control sessions and network changes. |
| `mount_id` | UUID string | Selected Android Chameleon in gimbal mode, including while disconnected. Requires `installation_id`. |
| `app` | string | `<app id> <version>`: `matchday-camera 1.0.0` (Android), `matchday-camera-ios 1.0.0` or `touchline 0.3` (iPhone). At most 40 characters. |
| `mode` | string | `gimbal`, `fixed` or `reporter` |
| `battery` | number | 0–100 % |
| `charging` | bool | |
| `temp_c` | number | battery temperature, °C |
| `thermal` | string | `none` `light` `moderate` `severe` `critical` `emergency` `shutdown` (Android thermal status) |
| `headroom` | number | Android thermal headroom, 0–10 (1.0 = slowing down starts) |
| `zoom`, `zoom_min`, `zoom_max` | number | current zoom ratio and the camera's range |
| `remote_zoom` | bool | the operator may zoom this camera |
| `settings` | object | the operator changed settings **in the app**: `mode`, `width`, `height`, `kbps`, `latency_ms`. The Control Center takes them over (last change wins). Send once, until an answer arrives. |
| `wait` | bool | hold the answer (see Long poll) |
| `zoom_seq` | int | number of the last zoom request the app has |
| `tally` | string | on-air word the app has |
| `config_key` | string | key of the settings the app has |
| `control_session`, `stream`, `gimbal`, `tracking`, `gimbal_error` | | see "Remote control" |
| `action_ack`, `action_error` | string | see "Remote control" |

### Fields in the answer

| Field | Meaning |
|---|---|
| `tally` | `live` (on air), `returning` (back on air next), `secondary` (in the picture, e.g. picture-in-picture), `selected` (chosen as next camera), `""` (not in the picture). Missing = unknown. |
| `zoom_seq`, `zoom` | a zoom request from the operator: apply `zoom` when `zoom_seq` differs from the app's. `zoom` can be null. |
| `config`, `config_key` | what the slot asks of the camera: `mode`, `width`, `height`, `kbps`, `fps`, `latency_ms`. Apply when `config_key` differs and the operator has "Follow the Control Center" on. A running stream is only restarted when `tally` is `""` or `selected`. |
| `supports_actions` | the Control Center understands remote commands |
| `action` | a remote command, see below |
| `rating`, `tuning`, `tuning_key`, `detector` | iPhone app only, see section 5 |

### Binding a device

The operator dashboard reads `camera_reports[slot].device` and `camera_bindings[slot]` from
`GET /api/status`. To bind, send the full IDs from a fresh report to the operator-only
`POST /api/cameras/<slot>/binding`. Include `"release": true` with those same IDs to release
even when offline. An Android gimbal needs a selected mount. The iPhone binding identifies
the phone only. Direct Falcons use the existing Falcon assignment endpoint.

Bindings persist in `data/camera-bindings.json`. Both IDs must match a bound rig. Reinstalling
the app or changing the mount identifier can require release and another binding. A released
slot accepts legacy clients. Removing a binding, changing devices or assigning a direct Falcon
discards pending actions, zoom and cached stills. The slot retains its role and operator settings.
A slot's zoom limit and "Stationary" setting are enforced through the ordinary answers: when
a report shows more zoom than the limit (and `remote_zoom` is true) the answer carries a zoom
request back to the limit; when it shows tracking on a stationary slot, the answer carries the
`stop_tracking` action. No new fields: an app that follows zoom requests and actions complies.
IDs prevent accidental mix-ups. They are self-reported and do not authenticate the media stream.

For iPhone still and recording uploads send `X-Installation-ID` with the same UUID as the
report. Bound slots reject uploads with a missing or mismatched ID.

### Remote control (gimbal cameras)

On the gimbal screen the app opens a control session: a random id (1–64 characters) for as
long as the screen is open, and reports with every request:

| Field | Values |
|---|---|
| `control_session` | the session id; requires `mode` = `gimbal` |
| `stream` | `stopped`, `connecting`, `live` |
| `gimbal` | `disconnected`, `connecting`, `ready` |
| `tracking` | true / false |
| `gimbal_error` | why the gimbal is disconnected (at most 120 characters) |

A command arrives as `"action": {"id": "...", "name": "...", "valid_ms": 9000}`. Names:
`start_stream`, `stop_stream`, `connect_gimbal`, `disconnect_gimbal`, `start_tracking`,
`stop_tracking`. The iPhone app gets no gimbal connect / disconnect (iOS pairs the gimbal itself).

The app carries out a command once (same `id` = same command), skips it when `valid_ms` has
passed since its request was sent, and reports `action_ack` = the id and `action_error` =
why it failed (empty when it worked). The Control Center shows the command as done when the
reported state matches.

## 5. iPhone app extras

These exist for the iPhone app's own AI follow and are optional for other apps:

| What | How |
|---|---|
| Wide picture for drawing the pitch lines | `POST /api/camera-report/<slot>/still`, JPEG body; headers `X-Heading-Deg`, `X-Fov-Deg`, `X-Pitch-Mount` |
| Wide-lens recording and session log after the match | `POST /api/camera-report/<slot>/recording`, file body (at most 900 MB, `.mov` or `.jsonl`); headers `X-Recording-Session`, `X-Recording-File` (letters, digits, `._-`) |
| Tuning numbers | report `tuning_key` (also `""`) to receive `tuning` (name → number) and `tuning_key`; report what was applied as `tuning_active` |
| Detection model | report `models` (names on the phone), `detector`, `detector_problem`; the answer's `detector` names the model to use (`""` = built-in) |
| Follow quality | report `quality` (name → number); the answer's `rating` summarises the last minute |

## 6. Errors

| HTTP | Meaning |
|---|---|
| 400 | a field has a wrong value |
| 401 | camera password missing or wrong |
| 404 | unknown slot |
| 409 | conflicting device, direct Falcon, stale binding request or changed assignment |
| 413 | report, picture or file too large |
| 507 | the laptop's recordings disk is nearly full |

## 7. Changes

- New fields and new values may be added at any time without a new version. Apps and the
  Control Center ignore what they do not know.
- A change that would break an existing app (a field removed or its meaning changed) needs
  `api` = 2, and the Control Center keeps answering version-1 apps as before.
- The Swift package `MatchdayCore` (iPhone) and the Android app keep their tests for stream
  links and slots in step with this document.
