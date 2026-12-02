/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Serial telemetry, decoupled from the 100Hz sensor-read loop via a queue +
 * background task so that however slow/blocking the console UART TX path
 * turns out to be, it never stalls fall detection. Owns the actual
 * printf/JSON formatting -- callers just hand over data.
 *
 * JSON contract documented in WEBAPP_COMPANION.md section 3.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#include "fall_detector.h"
#include "mpu6050.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Create the telemetry queue and its background printing task.
 */
esp_err_t telemetry_init(void);

/**
 * @brief Queue a "type":"sample" line (human-readable + NDJSON).
 *        Non-blocking: dropped if the queue is momentarily full, since this
 *        is decimated display data, not something worth stalling for.
 */
void telemetry_send_sample(uint32_t seq, const mpu6050_data_t *data, fall_state_t fall_state);

/**
 * @brief Queue a "type":"event" line for a fall-detector phase transition.
 *        Uses a short bounded wait (not fire-and-forget like samples):
 *        events are rare and matter for the live-tuning workflow, so it's
 *        worth a brief wait, but never worth blocking the sensor loop
 *        indefinitely.
 */
void telemetry_send_event(const fall_event_t *event);

/**
 * @brief Queue a "type":"status" line announcing a power_button toggle, so
 *        the webapp can show "not worn" instead of assuming a disconnect
 *        when samples stop arriving.
 */
void telemetry_send_status(bool active);

/**
 * @brief Queue a "type":"edge_ai" line with what the on-pendant model said
 *        about an impact the state machine rejected (USB serial only; the
 *        ESP-NOW side only gets the ai_fall event when it's a fall).
 */
void telemetry_send_edge_ai(float probability, bool fall, uint32_t impact_ts_ms, uint32_t elapsed_us);

#ifdef __cplusplus
}
#endif
