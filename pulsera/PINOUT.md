# Pinout — MPU-6050 + status LED + power button (ESP32-C3)

Wiring used by `main/mpu6050.c` / `main/mpu6050.h`, `main/status_led.c` / `main/status_led.h`, and
`main/power_button.c` / `main/power_button.h`. Target: `esp32c3`.

| Signal          | ESP32-C3 GPIO | Direction (from ESP32-C3)   | Notes |
| --------------- | ------------- | ---------------------------- | ----- |
| MPU-6050 SCL    | GPIO6         | Output (open-drain, I2C)     | I2C clock, `I2C_NUM_0`, 100 kHz (see "Why 100kHz" below). |
| MPU-6050 SDA    | GPIO7         | Bidirectional (open-drain)   | I2C data, `I2C_NUM_0` |
| On-board LED    | GPIO8         | Output                       | Plain on/off LED (not addressable). Used by `status_led.c` to show app state. |
| Power button    | GPIO9         | Input, internal pull-up      | The devkit's on-board **BOOT** button. Polled (not ISR-driven) by `power_button.c` as a wear/detection toggle — press once to arm detection ("me puse el collar"), press again to pause it; **hold 3 s = SOS**. ⚠️ GPIO9 is one of the ESP32-C3's boot-mode strapping pins (see below) — using it as the button is safe precisely because it's what this pin is already wired for on the devkit. |
| MPU-6050 AD0    | GPIO10        | Output                       | Driven **low** by firmware at boot → I2C address `0x68`. Wire to VCC instead (and update `MPU6050_I2C_ADDR`/pin config) if `0x69` is needed. |
| MPU-6050 INT    | GPIO3         | Input                        | Not yet wired to an ISR. Read on demand via `mpu6050_int_pin_level()`. Reserved for the upcoming wake-on-motion / deep-sleep work. **Not GPIO20/21** — those are the console UART pins (used by `idf.py monitor` and the webapp's Web Serial connection); wiring INT there would break both. |
| VCC             | 3V3           | —                             | MPU-6050 breakout boards are typically 3.3 V-tolerant; check your specific module. |
| GND             | GND           | —                             | Common ground. |

AD0 and INT used to live on GPIO9/10; they were moved to GPIO10/3 to free GPIO9 for the power
button (the devkit's BOOT button), since a GPIO can't simultaneously be an output (AD0, held low)
and a button input.

## ⚠️ GPIO9 is a strapping pin

On ESP32-C3, GPIO9 is sampled at reset to choose the boot mode: internal weak pull-up = normal boot (runs the app), pulled low = UART download/bootloader mode. That's exactly how the devkit's BOOT button is already wired, and it's why `power_button.c` can just read it as a plain input after boot with no extra wiring — holding it down *during* power-up still enters the bootloader (same as it always did), and pressing it *after* boot (normal operation, past the strapping-sample window) is what gets read as a toggle press. No conflict, because those are two different points in time. (This used to be where AD0 lived — if you ever move AD0 back onto GPIO9, re-read this section, since an address-select pull-down before boot can force the chip into download mode.)

## Why 100kHz, not 400kHz

The I2C bus runs at 100kHz (standard mode) rather than 400kHz (fast mode). With only the ESP32's
weak internal pull-ups (`flags.enable_internal_pullup = true`) fighting breadboard/dupont-wire
capacitance, 400kHz transactions were measured taking anywhere from ~50ms up to nearly 1000ms to
complete instead of the sub-millisecond a healthy bus needs — a marginal-signal-integrity symptom,
not a code bug (see the README's I2C troubleshooting section for the full story). 100kHz gives the
bus enough slack to be reliable on this wiring. If you add external 4.7kΩ pull-ups from SDA/SCL to
3V3, 400kHz should become viable again — the internal pull-ups alone are weak regardless of speed.

## Status LED

`status_led.c` drives GPIO8 from a small background task, with four modes:

- **Slow blink (~0.8 s period)** — `STATUS_LED_MODE_AWAKE`: last read from the MPU-6050 succeeded.
- **Medium blink (~0.1 s period)** — `STATUS_LED_MODE_RECOVERING`: the last sample came back all-zero (sensor looked asleep/reset) or the I2C transaction failed; the driver just re-sent the wake-up sequence.
- **Fast strobe (~0.05 s period), latched** — `STATUS_LED_MODE_FALL_ALERT`: the fall-detection state machine (`main/fall_detector.c`) confirmed a fall. This mode takes precedence over the other two regardless of that cycle's I2C outcome — `main/hello_world_main.c` checks `fall_detector_get_state() == FALL_STATE_FALL_CONFIRMED` first, so a transient I2C hiccup right after a fall doesn't visually downgrade the alert back to "recovering". Stays latched until a manual reset (see `WEBAPP_COMPANION.md` for the reset-via-DTR/RTS approach) — there's no accept/cancel gesture yet.
- **Very slow blink (~3 s period)** — `STATUS_LED_MODE_STANDBY`: detection is paused (device not currently "worn") — see "Power button" below. The device starts in this mode at boot; press the button to arm it.

## Power button (wear toggle + SOS)

`power_button.c` polls GPIO9 (the devkit's BOOT button, internal pull-up, pressed = low) once per
main-loop iteration with a ~30ms software debounce; the press classification is in
`main/button_logic.c` (hardware-free, tested in `tests_host/test_sos.c`):

- **Short press** (released before 3 s) — fires on release: wear toggle, below.
- **Hold 3 s** — fires while still held, no need to release: **SOS** (`main/sos.c`). Sends an
  `sos` event over serial and ESP-NOW (3 times, 1 s apart, same `ts_ms`), works even while
  detection is paused, and the LED goes to `FALL_ALERT` until the master sends
  `GL_CMD_RESET_ALERT`. Releasing after a long press does *not* also toggle.

Each short press toggles `app_main`'s `active` flag in `main/hello_world_main.c`:

- **Turning on**: `mpu6050_wake()` re-enables the sensor, `fall_detector_init(NULL)` resets the
  state machine to `WARMUP` (a fresh rest-orientation baseline for however the pendant is
  currently sitting/worn), LED goes to `AWAKE`.
- **Turning off**: `mpu6050_sleep()` sets the MPU-6050's own `SLEEP` bit (far lower current draw
  on the sensor side), LED goes to `STANDBY`.

Either way, a `{"type":"status","active":true|false}` line is emitted over serial (see
`WEBAPP_COMPANION.md` section 3) so the webapp can show "not worn" instead of assuming a
disconnect when sample lines stop arriving.

Note on power: this only sleeps the MPU-6050 itself — the ESP32 stays fully awake polling the
button and running the main loop either way, so the actual battery-life win here is modest. Real
power savings need ESP32 deep-sleep (project stage 2, not implemented yet).

## Why readings could drop to all-zero, and how the sensor gets woken back up

The MPU-6050 powers up with its `SLEEP` bit set (register `PWR_MGMT_1`, default `0x40`). `mpu6050_init()` clears that bit once at startup. If the sensor loses power momentarily (a brownout on its VCC — common with long/thin wires, a marginal power source, or a breadboard connection) it resets and comes back up in that same default sleep state. While asleep, the accelerometer/gyro output registers stop updating, and since they were never written, they read back `0x00 0x00 ...` for all 14 bytes.

`mpu6050_read()` now detects that all-zero pattern, re-runs the wake-up + configuration sequence (`wake_and_configure()` in `main/mpu6050.c`), and returns `ESP_ERR_INVALID_STATE` for that cycle instead of reporting fake zeros. `main/hello_world_main.c` treats that return value as "recovering", switches the LED to the medium blink, and picks up real readings again on the next ~10 ms sample cycle (the loop runs at ~100 Hz for fall detection; see `WEBAPP_COMPANION.md` section 3 for how the ~10 Hz telemetry decimation relates to that). If the LED stays in that blink for a long time, that's a sign of a persistent I2C/power problem (check wiring, pull-ups, and the sensor's power supply) rather than a one-off glitch.

## Deep sleep notes (future work)

ESP32-C3 has no dedicated RTC/low-power GPIOs, so `esp_sleep_enable_ext0_wakeup()` / `ext1` (used on classic ESP32/S2/S3) **do not apply here**. Wake-from-deep-sleep on any GPIO — including GPIO3 (INT) — instead uses the generic peripheral-power-down GPIO wakeup:

1. Configure the MPU-6050 motion-interrupt registers (e.g. `INT_ENABLE`, motion threshold/duration) so INT pulses on movement.
2. Before sleeping: `gpio_wakeup_enable(MPU6050_INT_GPIO, GPIO_INTR_LOW_LEVEL)` (or `HIGH_LEVEL`, depending on the MPU-6050's INT polarity/config) then `esp_sleep_enable_gpio_wakeup()`, then `esp_deep_sleep_start()`.
3. Keep AD0 (GPIO10) driven to a stable level across sleep so the I2C address doesn't float — `gpio_hold_en()` may be needed, since a regular GPIO's output level is not retained through deep sleep by default.
4. The power button (GPIO9) is a natural second wake source for deep sleep once this is implemented — same `gpio_wakeup_enable()` mechanism, so the same press-to-toggle gesture could double as "wake the whole chip up", not just "resume sampling".

Not implemented yet — this file exists to keep the pin assignment and reasoning stable while that work is planned.
