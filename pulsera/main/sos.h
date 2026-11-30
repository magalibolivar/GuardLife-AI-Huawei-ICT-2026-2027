/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * SOS (long press on the button): a voluntary request for help that doesn't
 * depend on a fall being detected. Works even while detection is paused.
 *
 * - Latched until sos_clear() (GL_CMD_RESET_ALERT), like a confirmed fall:
 *   the LED strobes the whole time.
 * - The SOS event (FALL_EVENT_SOS) is sent SOS_REPEATS times, SOS_REPEAT_INTERVAL_MS
 *   apart, all with the same ts_ms, so one lost radio packet doesn't lose the
 *   SOS. The receivers deduplicate by ts_ms.
 * - It never goes through the AI model: it's always an alert.
 *
 * Hardware-free (sender injected), unit-tested on a PC (tests_host/test_sos.c).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "fall_detector.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SOS_REPEATS 3
#define SOS_REPEAT_INTERVAL_MS 1000u

typedef void (*sos_send_fn)(const fall_event_t *event);

void sos_init(sos_send_fn send);

/** @brief Start an SOS. Ignored if one is already active (keeps the original). */
void sos_trigger(uint32_t now_ms, fall_state_t current_state);

/** @brief Send pending repeats. Call once per main-loop iteration, also while paused. */
void sos_service(uint32_t now_ms);

bool sos_active(void);

/** @brief Clear the latched SOS (on GL_CMD_RESET_ALERT). */
void sos_clear(void);

#ifdef __cplusplus
}
#endif
