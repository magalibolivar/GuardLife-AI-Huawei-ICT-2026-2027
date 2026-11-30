/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * See button_logic.h.
 */
#include "button_logic.h"

#include <string.h>

void button_logic_init(button_logic_t *b)
{
    memset(b, 0, sizeof(*b));
}

button_event_t button_logic_update(button_logic_t *b, bool raw_pressed, uint32_t now_ms)
{
    if (raw_pressed != b->last_raw) {
        b->last_raw = raw_pressed;
        b->stable_count = 0;
        return BUTTON_EVENT_NONE;
    }

    if (b->stable_count < BUTTON_DEBOUNCE_SAMPLES) {
        b->stable_count++;
        if (b->stable_count == BUTTON_DEBOUNCE_SAMPLES && raw_pressed != b->stable_pressed) {
            /* Just reached a new stable level. */
            b->stable_pressed = raw_pressed;
            if (raw_pressed) {
                b->pressed_since_ms = now_ms;
                b->long_fired = false;
                return BUTTON_EVENT_NONE;
            }
            return b->long_fired ? BUTTON_EVENT_NONE : BUTTON_EVENT_SHORT;
        }
    }

    if (b->stable_pressed && !b->long_fired &&
        (uint32_t)(now_ms - b->pressed_since_ms) >= BUTTON_LONG_PRESS_MS) {
        b->long_fired = true;
        return BUTTON_EVENT_LONG;
    }
    return BUTTON_EVENT_NONE;
}
