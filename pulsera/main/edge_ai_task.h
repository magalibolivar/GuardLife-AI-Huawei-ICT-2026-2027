/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Runs edge_ai.c in a low-priority FreeRTOS task, so classifying a window
 * (~173k multiply-adds, software float on the ESP32-C3) never delays the
 * 100 Hz sampling loop.
 *
 * Flow, all from the main loop:
 *   1. the state machine rejects an impact (false_alarm_not_still);
 *   2. edge_ai_task_request() copies that window and wakes the task;
 *   3. a few loop iterations later edge_ai_task_poll() returns the result.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "edge_ai.h"
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    edge_ai_result_t result;
    uint32_t impact_ts_ms; /* pendant uptime at the impact sample */
    uint32_t elapsed_us;   /* time the classification took on the device */
} edge_ai_task_result_t;

/** @brief Create the task. Call once at startup. */
esp_err_t edge_ai_task_init(void);

/**
 * @brief Classify the window window_capture.c just resolved.
 * @return false if it couldn't (the task is still busy with the previous one,
 *         or the window was already overwritten). Never blocks.
 */
bool edge_ai_task_request(void);

/** @brief Non-blocking: true (and *out filled) once per finished classification. */
bool edge_ai_task_poll(edge_ai_task_result_t *out);

/** @brief Drop any pending or finished result (detection paused / re-armed). */
void edge_ai_task_cancel(void);

#ifdef __cplusplus
}
#endif
