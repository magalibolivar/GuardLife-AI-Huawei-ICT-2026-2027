/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * On-board BOOT button (GPIO9):
 *   - short press: wear/detection toggle (one press arms fall detection,
 *     "me puse el collar", the next one pauses it);
 *   - hold 3 s: SOS (see sos.h), works even while paused.
 * Pin assignment documented in PINOUT.md. Press classification lives in
 * button_logic.c (hardware-free, unit-tested).
 */
#pragma once

#include <stdbool.h>

#include <stdint.h>

#include "button_logic.h"
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Configure the button GPIO (input, internal pull-up; the button
 *        pulls it to ground when pressed).
 */
esp_err_t power_button_init(void);

/**
 * @brief Poll the button. Call once per main-loop iteration (~10 ms).
 *
 * @return BUTTON_EVENT_SHORT once per short press (on release),
 *         BUTTON_EVENT_LONG once when the button has been held 3 s,
 *         BUTTON_EVENT_NONE otherwise.
 */
button_event_t power_button_poll(uint32_t now_ms);

#ifdef __cplusplus
}
#endif
