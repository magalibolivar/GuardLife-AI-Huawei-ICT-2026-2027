# GuardLife ESP-NOW protocol (pendant ⇄ master)

This document is the contract between **this repo** (the pendant, the ESP-NOW *slave*) and a
**separate master project** (not part of this repo — plugged in at home, forwards data to the
existing webapp, sends a few remote commands back down). It's written so that project can be built
in a different session with zero memory of this one.

Implementation on this side: `main/espnow_protocol.h` (wire format), `main/espnow_link.c`
(transport). This link is **in addition to**, not instead of, the existing USB-serial/NDJSON path
(`main/telemetry.c`, contract in `WEBAPP_COMPANION.md`) — that keeps working unchanged for local
dev with a cable plugged in.

## 1. Transport basics

- ESP-NOW, not WiFi/MQTT/HTTP: no AP/router involved, connectionless sends. Both devices run
  WiFi in **station mode without ever associating to an access point** — `esp_wifi_start()` then
  straight to `esp_now_init()`, no `esp_wifi_connect()`.
- **Both ends must be on the same WiFi channel.** There's no AP to derive one from, so this is
  fixed via Kconfig on both projects: `GUARDLIFE_ESPNOW_CHANNEL` here (`main/Kconfig.projbuild`,
  default **1**), the master project needs the matching setting. If they don't match, packets
  silently never arrive — nothing will look "broken", just nothing will happen.
- **Both ends must be ESP32 running ESP-IDF with the same struct packing (`#pragma pack(1)`) and
  byte order.** Packets are sent as a raw memory image of `gl_espnow_packet_t`
  (`memcpy`/cast, no field-by-field serialization) — this is *not* portable to a non-ESP32 receiver
  without adding real serialization.
- Every message fits in ~30 bytes; ESP-NOW v1's 250-byte cap is not a concern here, no chunking.

## 2. Wire format

Copy `main/espnow_protocol.h` verbatim into the master project — that header *is* the spec. Summary:

```c
#define GL_ESPNOW_MAGIC   0x474C   // "GL"
#define GL_ESPNOW_VERSION 2   // v2: variable-length packets + GL_MSG_WINDOW_FRAG

typedef enum { GL_MSG_ANNOUNCE=0, GL_MSG_SAMPLE, GL_MSG_EVENT, GL_MSG_STATUS, GL_MSG_CMD,
               GL_MSG_WINDOW_FRAG } gl_msg_type_t;
typedef enum { GL_CMD_SET_ACTIVE=0, GL_CMD_SET_DEBUG_MODE, GL_CMD_RESET_ALERT } gl_cmd_type_t;

#pragma pack(push, 1)
typedef struct {
    uint16_t magic;   // GL_ESPNOW_MAGIC -- reject anything else outright
    uint8_t  version; // GL_ESPNOW_VERSION
    uint8_t  type;    // gl_msg_type_t
    union {
        struct { uint8_t active; uint8_t debug_mode; } announce;
        struct { uint32_t seq; float ax,ay,az,gx,gy,gz,temp; uint8_t fall_state; } sample;
        struct { uint8_t event; uint8_t state_after; uint32_t ts_ms;
                 float svm_g, peak_impact_svm_g, peak_gyro_dps, tilt_change_deg; } event;
        struct { uint8_t active; } status;
        struct { uint8_t cmd; uint8_t bool_arg; } cmd;
        gl_window_frag_t window_frag;   // v2, see section 8
    } body;
} gl_espnow_packet_t;
#pragma pack(pop)
```

**v2: packets are variable-length.** Each one goes on the air as the 4-byte header plus *that
type's* body (`gl_packet_size(type)`), not `sizeof(gl_espnow_packet_t)` -- otherwise every 100 Hz
sample would be padded to the 250-byte size of a window fragment.

Every received packet must be validated before trusting `type`/`body`: call
`gl_packet_is_valid(data, len)`, which checks `magic == GL_ESPNOW_MAGIC`, `version ==
GL_ESPNOW_VERSION`, a known `type`, and `len == gl_packet_size(type)`. Anything else (including any
other device's unrelated ESP-NOW traffic, which will land in the same recv callback) gets silently
dropped. Copy only `len` bytes into a zeroed `gl_espnow_packet_t`.

v1 and v2 don't interoperate (different version byte, different lengths): flash the pendant and
the master together.

### `fall_state` / `event` integer mapping

These two fields carry the exact same enum values as `fall_state_t` / `fall_event_type_t` in this
repo's `main/fall_detector.h` (not `#include`d into the protocol header, to keep it portable —
just duplicate the mapping):

| `fall_state` (sample.fall_state, event.state_after) | value |
|---|---|
| warmup | 0 |
| idle | 1 |
| free_fall | 2 |
| impact_confirm | 3 |
| fall_confirmed | 4 |

| `event` (event.event) | value |
|---|---|
| free_fall_suspected | 0 |
| impact_detected | 1 |
| false_alarm_freefall_timeout | 2 |
| false_alarm_not_still | 3 |
| fall_confirmed | 4 |
| sos | 5 |
| ai_fall | 6 |

`sos` (5) is not a fall-detector transition: it's the SOS button (hold 3 s, `main/sos.c`). It
travels as a regular `GL_MSG_EVENT` with `peak_*`/`tilt` = 0, `fall_state` = whatever state the
detector was in, and is **sent 3 times, 1 s apart, with the same `ts_ms`** (ESP-NOW has no
delivery guarantee). Receivers deduplicate by `ts_ms`. It works even while detection is paused
and stays latched (LED in alert mode) until `GL_CMD_RESET_ALERT`.

`ai_fall` (6) is not a state-machine transition either: it's the on-pendant model (`main/edge_ai.c`,
the same MindSpore CNN the cloud serves) classifying the window of an impact the state machine
rejected (`false_alarm_not_still`) as a fall. It reuses that event's `ts_ms`, `peak_*` and `tilt`
(so receivers can match it with the window, whose `impact_ts_ms` is 0-8 s earlier), comes with
`state_after` = 4 and latches exactly like `fall_confirmed`: LED in alert mode until
`GL_CMD_RESET_ALERT`. It arrives a few tens of ms after the `false_alarm_not_still` (the model runs
in a background task). Same packet size as every other event: no protocol version change.

These line up with the string names already used in the existing UART JSON contract
(`WEBAPP_COMPANION.md` section 3/3.1) if the master wants to re-emit matching JSON for the webapp.

## 3. Discovery / pairing (broadcast, no hardcoded MAC)

Neither side hardcodes the other's MAC address — there's nothing to hardcode yet, since this
protocol was written before the master project exists. Instead:

1. On boot, the pendant adds the ESP-NOW broadcast address (`FF:FF:FF:FF:FF:FF`) as an
   unencrypted peer and starts broadcasting `GL_MSG_ANNOUNCE` every ~3s (only while it doesn't yet
   have a known master).
2. **The master project must**, on receiving a valid `GL_MSG_ANNOUNCE`, learn the pendant's MAC
   from the packet's source address (`esp_now_recv_info_t.src_addr`), add it as an ESP-NOW peer,
   and may start sending `GL_MSG_CMD` unicast to it.
3. The pendant, on receiving **any** valid `GL_MSG_CMD` (regardless of who sent it — see Security
   below), adds that sender as a peer if not already present and remembers its MAC as "the known
   master" for all future unicast sends (`GL_MSG_SAMPLE`/`EVENT`/`STATUS`). It re-learns on every
   valid command received, not just the first, so a master that gets reflashed with a new MAC is
   picked up without rebooting the pendant.
4. Once a master is known, the pendant stops broadcasting `ANNOUNCE`. **There is no re-announce if
   the known master goes silent/reboots** — accepted MVP limitation (see §6). If that turns out to
   matter in practice, the fix is either a periodic low-rate ANNOUNCE even once paired, or a
   pendant-side timeout that forgets the master after N seconds of no commands received.
5. Telemetry (`SAMPLE`/`EVENT`/`STATUS`) sent before a master is known is silently dropped, not
   queued — same lossy-telemetry philosophy as the existing UART decimation.

`GL_MSG_ANNOUNCE.body.announce.active` reflects the pendant's current wear/pause state at the time
of the broadcast (useful since the button can be pressed before any master exists to hear about
it). `debug_mode` in `ANNOUNCE` is always `0` — it can only become `1` after a master has already
set it via `GL_CMD_SET_DEBUG_MODE`, and by then announcing has already stopped.

## 4. Commands (master → pendant, `GL_MSG_CMD`)

| `cmd` | `bool_arg` | Effect on the pendant |
|---|---|---|
| `GL_CMD_SET_ACTIVE` (0) | 1 = arm, 0 = pause | Same code path as the physical power button (`set_active()` in `main/hello_world_main.c`): wakes/sleeps the MPU-6050, resets the fall-detector baseline on arm, updates the status LED, and re-broadcasts `GL_MSG_STATUS`. |
| `GL_CMD_SET_DEBUG_MODE` (1) | 1 = on, 0 = off | While on, every sample is sent over ESP-NOW (not just the decimated ~10Hz UART rate) — this is "modo debug", intended for live analysis on the webapp via the master. Doesn't affect the existing UART decimation at all. |
| `GL_CMD_RESET_ALERT` (2) | ignored | Clears a latched `FALL_CONFIRMED` state (`fall_detector_reset()`) — until now this existed in the firmware with nothing calling it. This is the remote equivalent of the manual reset described in `WEBAPP_COMPANION.md` section 4, without needing to power-cycle the pendant. |

## 5. Telemetry (pendant → master)

- `GL_MSG_SAMPLE`: one sensor reading + current `fall_state`. Sent at the same ~10Hz decimation as
  the UART path, or every sample (~100Hz) while `debug_mode` is on.
- `GL_MSG_EVENT`: sent immediately (never decimated) on every fall-detector phase transition —
  same events as `WEBAPP_COMPANION.md` section 3.1, same field meanings.
- `GL_MSG_EVENT` with `event` = 5 (`sos`): SOS button, see the mapping table in section 2.
- `GL_MSG_EVENT` with `event` = 6 (`ai_fall`): fall found by the on-pendant model, see section 2.
- `GL_MSG_STATUS`: sent whenever `active` changes (short button press or `GL_CMD_SET_ACTIVE`).
- `GL_MSG_WINDOW_FRAG` (v2): fragments of the signal window around each impact -- section 8.

## 6. What's explicitly not covered here

- **No encryption, no authentication.** No PMK/LMK, no check beyond the 4-byte magic+version
  header. Anything in radio range sending a well-formed packet can control the pendant, including
  resetting a fall alert. Acceptable for a home hobby prototype between two devices you own, not
  for anything shipped. ESP-NOW natively supports PMK (primary) + per-peer LMK (local) encryption
  (see `esp_now_set_pmk()`) as the documented upgrade path when this needs to be taken seriously.
- **No re-discovery if the known master disappears** (see §3.4).
- **No multi-slave / multi-master support.** One pendant, one master, first-command-sender wins.
- **No persistence across pendant reboot.** Every boot starts back at "no master known" and
  re-broadcasts `ANNOUNCE` from scratch.
- **No deep-sleep / wake-window integration** (`esp_now_set_wake_window` etc.) — stage 2
  (low-power) work hasn't started yet; this only adds the transport. Worth revisiting together
  later, since duty-cycled ESP-NOW is a natural fit for that stage.
- **Current draw**: turning the radio on at all raises the pendant's power draw substantially
  versus the previous radio-off firmware. Inherent to adding *any* wireless comms, not specific to
  this design — flagged here so it isn't a surprise during battery testing.

## 7. What the master project still needs to do

Not built here (separate project/session) — but no longer unspecified either: **`MASTER_COMPANION.md`**
in this repo is the full spec + starter code for it (WiFi/ESP-NOW bring-up, the `ANNOUNCE`/peer
handling, a working `esp_now_recv_cb`, and the serial bridge to the webapp). The matching webapp
side (new buttons, the `{"cmd":...}` lines it writes, the `{"type":"link",...}` message it now
reads) is `WEBAPP_COMPANION.md` section 10.

## 8. Signal window (v2, GuardLife AI)

Every time the fall detector resolves an impact (`IMPACT_CONFIRM` -> `fall_confirmed` or
`false_alarm_not_still`), the pendant sends the raw signal around it so the cloud model can decide
on **every impact**, not only on the ones the state machine confirms (see `modelo/README.md`: on
FallAllD that raises recall from 59 % to 82 % at 96 % precision).

- **Window:** 1.5 s before + 2.5 s after the impact at 100 Hz = 400 samples (`GL_WINDOW_PRE_SAMPLES`
  = 150, `GL_WINDOW_TOTAL_SAMPLES` = 400). It ends exactly when the state machine resolves, because
  the confirmation window is also 2.5 s.
- **Samples:** raw MPU-6050 counts, int16, 6 axes (ax, ay, az, gx, gy, gz). Divide by
  `accel_lsb_per_g` (4096 at ±8 g) and `gyro_lsb_per_dps_x10 / 10` (65.5 at ±500 °/s).
- **Fragments:** 19 samples each -> 22 fragments of 250 bytes (the ESP-NOW maximum). Every
  fragment repeats the window metadata (`window_id`, `impact_ts_ms`, `total_samples`,
  `pre_samples`, `outcome`, scales), so any one of them describes the window.
- **Pendant side** (`main/window_capture.c`): ring buffer of the last 512 samples (~6 KB). One
  fragment per 10 ms main-loop iteration (~220 ms per window), retried if the TX queue is full, so
  sampling never blocks. A newer window replaces one still being sent. If the master is unreachable
  long enough for the ring to overwrite the window, it's dropped.
- **Master side** (`master/main/window_reassembly.c`): rebuilds the window and prints one line:

```json
{"type":"window","id":7,"impact_ts_ms":123456,"outcome":"fall_confirmed","hz":100,
 "pre":150,"n":400,"accel_lsb_per_g":4096,"gyro_lsb_per_dps":65.5,"data":"<base64>"}
```

  `data` = n x 6 int16 little-endian, sample after sample. Reference decoder:
  `modelo/window_format.py`. If a fragment is missing when the next window starts, or after 2 s:
  `{"type":"window_incomplete","id":7,"received":21,"expected":22}`.
- **Tests:** `tests_host/` builds the real C code (fall detector + capture + reassembly) on a PC and
  checks it against FallAllD, including retries and a lost fragment.
