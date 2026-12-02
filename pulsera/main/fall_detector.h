/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Chest-mount fall detection state machine, driven purely by mpu6050_data_t
 * samples + a wall-clock timestamp. No I2C/hardware knowledge -- mirrors the
 * separation of concerns already used by mpu6050.c (sensor I/O) and
 * status_led.c (presentation). See PLAN / WEBAPP_COMPANION.md for the
 * algorithm rationale and the JSON event contract built on top of this.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#include "mpu6050.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    FALL_STATE_WARMUP = 0,   /* letting the rest-orientation baseline settle */
    FALL_STATE_IDLE,         /* armed, watching for a free-fall dip */
    FALL_STATE_FREE_FALL,    /* dip seen, watching for an impact spike */
    FALL_STATE_IMPACT_CONFIRM, /* impact seen, watching for stillness + tilt change */
    FALL_STATE_FALL_CONFIRMED, /* latched; only fall_detector_reset() clears it */
} fall_state_t;

typedef enum {
    FALL_EVENT_FREE_FALL_SUSPECTED = 0,
    FALL_EVENT_IMPACT_DETECTED,
    FALL_EVENT_FALSE_ALARM_FREEFALL_TIMEOUT,
    FALL_EVENT_FALSE_ALARM_NOT_STILL,
    FALL_EVENT_FALL_CONFIRMED,
    FALL_EVENT_SOS, /* not produced by the fall detector: the SOS button (sos.c),
                       sharing the event channel so it travels like any other event */
    FALL_EVENT_AI_FALL, /* not produced by the state machine either: the on-pendant model
                           (edge_ai.c) saw a fall in an impact the state machine rejected
                           (false_alarm_not_still). Latches like fall_confirmed. */
} fall_event_type_t;

typedef struct {
    fall_event_type_t type;
    fall_state_t state_after;
    uint32_t ts_ms;
    float svm_g;              /* instantaneous SVM at the moment of the event */
    float peak_impact_svm_g;  /* valid from impact_detected onward */
    float peak_gyro_dps;      /* valid from impact_detected onward */
    float tilt_change_deg;    /* valid on fall_confirmed / false_alarm_not_still */
} fall_event_t;

typedef struct {
    float freefall_svm_threshold_g;
    int freefall_min_samples;
    uint32_t freefall_watch_window_ms;
    float impact_svm_threshold_g;
    uint32_t confirm_window_ms;
    float still_svm_band_g;
    float still_min_fraction;
    float tilt_change_threshold_deg;
    float min_impact_gyro_dps; /* peak rotation required during free-fall/impact to confirm */
    uint32_t baseline_ema_time_constant_ms;
    uint32_t warmup_ms;
} fall_detector_config_t;

/**
 * @brief Fill *cfg with the defaults sourced from the "GuardLife fall
 *        detector" Kconfig menu (see main/Kconfig.projbuild).
 */
void fall_detector_config_default(fall_detector_config_t *cfg);

/**
 * @brief Initialize the state machine. Pass NULL to use
 *        fall_detector_config_default().
 */
esp_err_t fall_detector_init(const fall_detector_config_t *cfg);

fall_state_t fall_detector_get_state(void);

/**
 * @brief Feed one successful sample into the state machine.
 *
 * @param sample A sample that mpu6050_read() returned ESP_OK for. Cycles
 *               where mpu6050_read() returned ESP_ERR_INVALID_STATE (sensor
 *               asleep/reset) or any other error must simply not call this
 *               function -- window deadlines are evaluated against ts_ms at
 *               the top of this call, so skipped cycles don't desync timing.
 * @param ts_ms  A real, monotonic wall-clock timestamp in milliseconds
 *               (e.g. esp_timer_get_time() / 1000), not a sample counter.
 * @param event_out Filled in iff this call caused a phase transition.
 * @return true iff a phase transition happened this call (event_out is valid).
 */
bool fall_detector_update(const mpu6050_data_t *sample, uint32_t ts_ms, fall_event_t *event_out);

/**
 * @brief Clear a latched FALL_CONFIRMED state back to IDLE. Not called
 *        anywhere yet in this phase (no accept/cancel gesture exists) --
 *        exposed so the module isn't a dead end for that future work.
 */
void fall_detector_reset(void);

/**
 * @brief Latch FALL_CONFIRMED from outside the state machine (the on-pendant
 *        model found a fall the thresholds rejected). Cleared by
 *        fall_detector_reset(), exactly like a regular confirmed fall.
 */
void fall_detector_latch_confirmed(void);

#ifdef __cplusplus
}
#endif
