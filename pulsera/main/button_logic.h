/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Button press classification, hardware-free (unit-tested on a PC, see
 * tests_host/test_sos.c). power_button.c feeds it the raw GPIO level.
 *
 *   short press (released before BUTTON_LONG_PRESS_MS) -> BUTTON_EVENT_SHORT, on release
 *   long press  (held BUTTON_LONG_PRESS_MS)            -> BUTTON_EVENT_LONG, while still held
 *                                                        (no SHORT on the later release)
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define BUTTON_DEBOUNCE_SAMPLES 3   /* ~30 ms at the 10 ms main-loop period */
#define BUTTON_LONG_PRESS_MS 3000u  /* hold 3 s for SOS */

typedef enum {
    BUTTON_EVENT_NONE = 0,
    BUTTON_EVENT_SHORT, /* toggle detection on/off (wear toggle) */
    BUTTON_EVENT_LONG,  /* SOS */
} button_event_t;

typedef struct {
    bool last_raw;
    bool stable_pressed;
    int stable_count;
    uint32_t pressed_since_ms;
    bool long_fired;
} button_logic_t;

void button_logic_init(button_logic_t *b);
button_event_t button_logic_update(button_logic_t *b, bool raw_pressed, uint32_t now_ms);

#ifdef __cplusplus
}
#endif
