/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Chest-mount fall detection state machine. See fall_detector.h for the
 * public contract and PLAN / WEBAPP_COMPANION.md for the algorithm
 * rationale (classic free-fall -> impact -> post-impact stillness/tilt
 * three-phase design, Bourke-style, adapted for a chest-worn single IMU).
 */
#include "fall_detector.h"

#include <math.h>
#include <string.h>

#include "sdkconfig.h"

#define RAD_TO_DEG (180.0f / 3.14159265358979323846f)

static fall_detector_config_t s_cfg;
static fall_state_t s_state;

/* Rest-orientation baseline: EMA of the normalized accel vector, only
 * updated while in WARMUP/IDLE, frozen everywhere else so a real fall can't
 * corrupt the very reference used to detect it. */
static bool s_baseline_ready;
static float s_baseline_vec[3];
static uint32_t s_baseline_last_update_ms;
static bool s_warmup_started;
static uint32_t s_warmup_start_ms;

/* FREE_FALL bookkeeping */
static int s_freefall_under_count;
static uint32_t s_impact_watch_deadline_ms;

/* IMPACT_CONFIRM bookkeeping */
static uint32_t s_confirm_deadline_ms;
static float s_peak_impact_svm_g;
static float s_peak_gyro_dps;
static int s_confirm_total_samples;
static int s_confirm_still_samples;
static float s_confirm_vec_sum[3];

static float vec_norm3(const float v[3])
{
    return sqrtf(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
}

static void vec_normalize3(float v[3])
{
    float n = vec_norm3(v);
    if (n > 1e-6f) {
        v[0] /= n;
        v[1] /= n;
        v[2] /= n;
    }
}

static float angle_between_deg(const float a[3], const float b[3])
{
    float ua[3] = { a[0], a[1], a[2] };
    float ub[3] = { b[0], b[1], b[2] };
    vec_normalize3(ua);
    vec_normalize3(ub);
    float dot = ua[0] * ub[0] + ua[1] * ub[1] + ua[2] * ub[2];
    if (dot > 1.0f) {
        dot = 1.0f;
    } else if (dot < -1.0f) {
        dot = -1.0f;
    }
    return acosf(dot) * RAD_TO_DEG;
}

static float sample_svm_g(const mpu6050_data_t *s)
{
    return sqrtf(s->accel_x_g * s->accel_x_g + s->accel_y_g * s->accel_y_g + s->accel_z_g * s->accel_z_g);
}

static float sample_gyro_mag_dps(const mpu6050_data_t *s)
{
    return sqrtf(s->gyro_x_dps * s->gyro_x_dps + s->gyro_y_dps * s->gyro_y_dps + s->gyro_z_dps * s->gyro_z_dps);
}

static void update_baseline(const float acc_vec[3], uint32_t ts_ms)
{
    if (!s_baseline_ready) {
        s_baseline_vec[0] = acc_vec[0];
        s_baseline_vec[1] = acc_vec[1];
        s_baseline_vec[2] = acc_vec[2];
        vec_normalize3(s_baseline_vec);
        s_baseline_ready = true;
        s_baseline_last_update_ms = ts_ms;
        return;
    }

    uint32_t dt_ms = ts_ms - s_baseline_last_update_ms;
    s_baseline_last_update_ms = ts_ms;
    if (dt_ms == 0) {
        return;
    }

    uint32_t tau_ms = s_cfg.baseline_ema_time_constant_ms;
    float alpha = (tau_ms == 0) ? 1.0f : (float)dt_ms / (float)(tau_ms + dt_ms);
    s_baseline_vec[0] += alpha * (acc_vec[0] - s_baseline_vec[0]);
    s_baseline_vec[1] += alpha * (acc_vec[1] - s_baseline_vec[1]);
    s_baseline_vec[2] += alpha * (acc_vec[2] - s_baseline_vec[2]);
    vec_normalize3(s_baseline_vec);
}

void fall_detector_config_default(fall_detector_config_t *cfg)
{
    cfg->freefall_svm_threshold_g = CONFIG_GUARDLIFE_FALL_FREEFALL_SVM_THRESHOLD_MG / 1000.0f;
    cfg->freefall_min_samples = CONFIG_GUARDLIFE_FALL_FREEFALL_MIN_SAMPLES;
    cfg->freefall_watch_window_ms = CONFIG_GUARDLIFE_FALL_FREEFALL_WATCH_WINDOW_MS;
    cfg->impact_svm_threshold_g = CONFIG_GUARDLIFE_FALL_IMPACT_SVM_THRESHOLD_MG / 1000.0f;
    cfg->confirm_window_ms = CONFIG_GUARDLIFE_FALL_CONFIRM_WINDOW_MS;
    cfg->still_svm_band_g = CONFIG_GUARDLIFE_FALL_STILL_SVM_BAND_MG / 1000.0f;
    cfg->still_min_fraction = CONFIG_GUARDLIFE_FALL_STILL_MIN_FRACTION_PCT / 100.0f;
    cfg->tilt_change_threshold_deg = CONFIG_GUARDLIFE_FALL_TILT_CHANGE_THRESHOLD_DEG;
    cfg->min_impact_gyro_dps = CONFIG_GUARDLIFE_FALL_MIN_IMPACT_GYRO_DPS;
    cfg->baseline_ema_time_constant_ms = CONFIG_GUARDLIFE_FALL_BASELINE_EMA_MS;
    cfg->warmup_ms = CONFIG_GUARDLIFE_FALL_WARMUP_MS;
}

esp_err_t fall_detector_init(const fall_detector_config_t *cfg)
{
    if (cfg) {
        s_cfg = *cfg;
    } else {
        fall_detector_config_default(&s_cfg);
    }

    s_state = FALL_STATE_WARMUP;
    s_baseline_ready = false;
    memset(s_baseline_vec, 0, sizeof(s_baseline_vec));
    s_baseline_last_update_ms = 0;
    s_warmup_started = false;
    s_warmup_start_ms = 0;
    s_freefall_under_count = 0;
    s_impact_watch_deadline_ms = 0;
    s_confirm_deadline_ms = 0;
    s_peak_impact_svm_g = 0.0f;
    s_peak_gyro_dps = 0.0f;
    s_confirm_total_samples = 0;
    s_confirm_still_samples = 0;
    memset(s_confirm_vec_sum, 0, sizeof(s_confirm_vec_sum));

    return ESP_OK;
}

fall_state_t fall_detector_get_state(void)
{
    return s_state;
}

void fall_detector_reset(void)
{
    s_state = FALL_STATE_IDLE;
    s_freefall_under_count = 0;
}

void fall_detector_latch_confirmed(void)
{
    s_state = FALL_STATE_FALL_CONFIRMED;
    s_freefall_under_count = 0;
}

bool fall_detector_update(const mpu6050_data_t *sample, uint32_t ts_ms, fall_event_t *event_out)
{
    float acc_vec[3] = { sample->accel_x_g, sample->accel_y_g, sample->accel_z_g };
    float svm = sample_svm_g(sample);
    float gyro_mag = sample_gyro_mag_dps(sample);

    fall_event_t ev;
    memset(&ev, 0, sizeof(ev));
    bool fired = false;

    switch (s_state) {
    case FALL_STATE_WARMUP:
        update_baseline(acc_vec, ts_ms);
        if (!s_warmup_started) {
            s_warmup_started = true;
            s_warmup_start_ms = ts_ms;
        }
        if (ts_ms - s_warmup_start_ms >= s_cfg.warmup_ms) {
            s_state = FALL_STATE_IDLE;
        }
        break;

    case FALL_STATE_IDLE:
        update_baseline(acc_vec, ts_ms);

        if (svm < s_cfg.freefall_svm_threshold_g) {
            s_freefall_under_count++;
        } else {
            s_freefall_under_count = 0;
        }

        if (s_freefall_under_count >= s_cfg.freefall_min_samples) {
            s_freefall_under_count = 0;
            s_state = FALL_STATE_FREE_FALL;
            s_impact_watch_deadline_ms = ts_ms + s_cfg.freefall_watch_window_ms;
            s_peak_impact_svm_g = svm;
            s_peak_gyro_dps = gyro_mag;

            ev.type = FALL_EVENT_FREE_FALL_SUSPECTED;
            ev.state_after = s_state;
            ev.ts_ms = ts_ms;
            ev.svm_g = svm;
            fired = true;
        }
        break;

    case FALL_STATE_FREE_FALL:
        if (svm > s_peak_impact_svm_g) {
            s_peak_impact_svm_g = svm;
        }
        if (gyro_mag > s_peak_gyro_dps) {
            s_peak_gyro_dps = gyro_mag;
        }

        if (svm >= s_cfg.impact_svm_threshold_g) {
            s_state = FALL_STATE_IMPACT_CONFIRM;
            s_confirm_deadline_ms = ts_ms + s_cfg.confirm_window_ms;
            s_confirm_total_samples = 0;
            s_confirm_still_samples = 0;
            memset(s_confirm_vec_sum, 0, sizeof(s_confirm_vec_sum));

            ev.type = FALL_EVENT_IMPACT_DETECTED;
            ev.state_after = s_state;
            ev.ts_ms = ts_ms;
            ev.svm_g = svm;
            ev.peak_impact_svm_g = s_peak_impact_svm_g;
            ev.peak_gyro_dps = s_peak_gyro_dps;
            fired = true;
        } else if (ts_ms >= s_impact_watch_deadline_ms) {
            s_state = FALL_STATE_IDLE;

            ev.type = FALL_EVENT_FALSE_ALARM_FREEFALL_TIMEOUT;
            ev.state_after = s_state;
            ev.ts_ms = ts_ms;
            ev.svm_g = svm;
            fired = true;
        }
        break;

    case FALL_STATE_IMPACT_CONFIRM: {
        if (svm > s_peak_impact_svm_g) {
            s_peak_impact_svm_g = svm;
        }
        if (gyro_mag > s_peak_gyro_dps) {
            s_peak_gyro_dps = gyro_mag;
        }

        s_confirm_total_samples++;
        if (fabsf(svm - 1.0f) <= s_cfg.still_svm_band_g) {
            s_confirm_still_samples++;
        }
        s_confirm_vec_sum[0] += acc_vec[0];
        s_confirm_vec_sum[1] += acc_vec[1];
        s_confirm_vec_sum[2] += acc_vec[2];

        if (ts_ms >= s_confirm_deadline_ms) {
            float still_fraction = (s_confirm_total_samples > 0)
                                        ? (float)s_confirm_still_samples / (float)s_confirm_total_samples
                                        : 0.0f;
            float avg_vec[3] = {
                s_confirm_vec_sum[0] / (s_confirm_total_samples > 0 ? s_confirm_total_samples : 1),
                s_confirm_vec_sum[1] / (s_confirm_total_samples > 0 ? s_confirm_total_samples : 1),
                s_confirm_vec_sum[2] / (s_confirm_total_samples > 0 ? s_confirm_total_samples : 1),
            };
            float tilt_deg = angle_between_deg(s_baseline_vec, avg_vec);

            /*
             * Rotation is an independent piece of evidence: a body falling
             * tends to tumble, while e.g. someone picking up the pendant and
             * setting it down hard tends to have far less peak angular
             * velocity even if the impact spike and post-impact tilt happen
             * to line up. Require all three rather than just SVM + tilt.
             */
            bool confirmed = (still_fraction >= s_cfg.still_min_fraction) &&
                              (tilt_deg >= s_cfg.tilt_change_threshold_deg) &&
                              (s_peak_gyro_dps >= s_cfg.min_impact_gyro_dps);

            ev.ts_ms = ts_ms;
            ev.svm_g = svm;
            ev.peak_impact_svm_g = s_peak_impact_svm_g;
            ev.peak_gyro_dps = s_peak_gyro_dps;
            ev.tilt_change_deg = tilt_deg;

            if (confirmed) {
                s_state = FALL_STATE_FALL_CONFIRMED;
                ev.type = FALL_EVENT_FALL_CONFIRMED;
            } else {
                s_state = FALL_STATE_IDLE;
                ev.type = FALL_EVENT_FALSE_ALARM_NOT_STILL;
            }
            ev.state_after = s_state;
            fired = true;
        }
        break;
    }

    case FALL_STATE_FALL_CONFIRMED:
        /* Latched: ignore further samples until fall_detector_reset(). */
        break;
    }

    if (fired && event_out) {
        *event_out = ev;
    }
    return fired;
}
