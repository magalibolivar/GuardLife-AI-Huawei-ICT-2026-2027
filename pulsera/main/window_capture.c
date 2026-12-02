/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * See window_capture.h.
 */
#include "window_capture.h"

#include <math.h>
#include <string.h>

static window_capture_send_fn s_send;

/* Ring buffer of raw counts: s_ring[abs_index % RING][axis]. */
static int16_t s_ring[WINDOW_CAPTURE_RING_SAMPLES][6];
static uint32_t s_written; /* samples pushed so far (absolute index of the next one) */

/* Impact seen by the fall detector, waiting for its resolution. */
static bool s_impact_pending;
static uint32_t s_impact_index;
static uint32_t s_impact_ts_ms;

/* Window being sent. */
static bool s_sending;
static uint16_t s_window_id;
static uint32_t s_start;       /* absolute index of the first sample of the window */
static uint16_t s_total;       /* samples in the window */
static uint16_t s_pre;         /* impact position inside the window */
static uint32_t s_ts_ms;
static uint8_t s_outcome;
static uint16_t s_next_first;  /* window-relative index of the next fragment's first sample */
static bool s_have_last;       /* s_start/s_total/s_pre describe a resolved window */

static int16_t to_counts(float value, float lsb_per_unit)
{
    float c = roundf(value * lsb_per_unit);
    if (c > 32767.0f) {
        return 32767;
    }
    if (c < -32768.0f) {
        return -32768;
    }
    return (int16_t)c;
}

void window_capture_init(window_capture_send_fn send)
{
    s_send = send;
    memset(s_ring, 0, sizeof(s_ring));
    s_written = 0;
    s_impact_pending = false;
    s_sending = false;
    s_have_last = false;
    /* s_window_id keeps counting across re-arms so ids stay unique per boot. */
}

void window_capture_push(const mpu6050_data_t *d)
{
    const float a = (float)WINDOW_CAPTURE_ACCEL_LSB_PER_G;
    const float g = (float)WINDOW_CAPTURE_GYRO_LSB_PER_DPS_X10 / 10.0f;
    int16_t *row = s_ring[s_written % WINDOW_CAPTURE_RING_SAMPLES];
    row[0] = to_counts(d->accel_x_g, a);
    row[1] = to_counts(d->accel_y_g, a);
    row[2] = to_counts(d->accel_z_g, a);
    row[3] = to_counts(d->gyro_x_dps, g);
    row[4] = to_counts(d->gyro_y_dps, g);
    row[5] = to_counts(d->gyro_z_dps, g);
    s_written++;
}

static void start_window(uint8_t outcome)
{
    uint32_t start = (s_impact_index >= GL_WINDOW_PRE_SAMPLES) ? s_impact_index - GL_WINDOW_PRE_SAMPLES : 0;
    uint32_t available = s_written - start;
    if (available == 0 || available > WINDOW_CAPTURE_RING_SAMPLES) {
        return; /* nothing recorded, or already overwritten */
    }
    /* A newer window replaces one still being sent: the latest impact is the
     * one the caregiver cares about. */
    s_window_id++;
    s_start = start;
    s_total = (uint16_t)(available < GL_WINDOW_TOTAL_SAMPLES ? available : GL_WINDOW_TOTAL_SAMPLES);
    s_pre = (uint16_t)(s_impact_index - start);
    s_ts_ms = s_impact_ts_ms;
    s_outcome = outcome;
    s_next_first = 0;
    s_sending = true;
    s_have_last = true;
}

void window_capture_on_event(const fall_event_t *ev)
{
    switch (ev->type) {
    case FALL_EVENT_IMPACT_DETECTED:
        /* The impact sample was the last one pushed (push runs before update). */
        s_impact_pending = (s_written > 0);
        s_impact_index = s_written - 1;
        s_impact_ts_ms = ev->ts_ms;
        break;
    case FALL_EVENT_FALL_CONFIRMED:
    case FALL_EVENT_FALSE_ALARM_NOT_STILL:
        if (s_impact_pending) {
            start_window(ev->type == FALL_EVENT_FALL_CONFIRMED ? GL_WINDOW_OUTCOME_FALL_CONFIRMED
                                                               : GL_WINDOW_OUTCOME_FALSE_ALARM);
        }
        s_impact_pending = false;
        break;
    case FALL_EVENT_FALSE_ALARM_FREEFALL_TIMEOUT:
        s_impact_pending = false;
        break;
    default:
        break;
    }
}

void window_capture_service(void)
{
    if (!s_sending || s_send == NULL) {
        return;
    }
    /* Ring overrun while waiting (e.g. master unreachable for seconds): the
     * oldest samples of the window are gone, so drop it rather than send garbage. */
    if (s_written - s_start > WINDOW_CAPTURE_RING_SAMPLES) {
        s_sending = false;
        return;
    }

    gl_window_frag_t frag;
    memset(&frag, 0, sizeof(frag));
    uint16_t left = (uint16_t)(s_total - s_next_first);
    uint8_t count = (uint8_t)(left < GL_WINDOW_SAMPLES_PER_FRAG ? left : GL_WINDOW_SAMPLES_PER_FRAG);
    frag.window_id = s_window_id;
    frag.impact_ts_ms = s_ts_ms;
    frag.total_samples = s_total;
    frag.pre_samples = s_pre;
    frag.first_sample = s_next_first;
    frag.sample_count = count;
    frag.outcome = s_outcome;
    frag.accel_lsb_per_g = WINDOW_CAPTURE_ACCEL_LSB_PER_G;
    frag.gyro_lsb_per_dps_x10 = WINDOW_CAPTURE_GYRO_LSB_PER_DPS_X10;
    for (uint8_t i = 0; i < count; i++) {
        uint32_t abs_index = s_start + s_next_first + i;
        memcpy(frag.samples[i], s_ring[abs_index % WINDOW_CAPTURE_RING_SAMPLES], sizeof(frag.samples[i]));
    }

    if (!s_send(&frag)) {
        return; /* retry the same fragment next loop */
    }
    s_next_first = (uint16_t)(s_next_first + count);
    if (s_next_first >= s_total) {
        s_sending = false;
    }
}

bool window_capture_busy(void)
{
    return s_sending || s_impact_pending;
}

bool window_capture_copy_last(int16_t (*dst)[6], uint16_t *n_out, uint16_t *pre_out, uint32_t *impact_ts_ms_out)
{
    if (!s_have_last || dst == NULL || s_written - s_start > WINDOW_CAPTURE_RING_SAMPLES) {
        return false;
    }
    for (uint16_t i = 0; i < s_total; i++) {
        memcpy(dst[i], s_ring[(s_start + i) % WINDOW_CAPTURE_RING_SAMPLES], sizeof(dst[i]));
    }
    if (n_out) {
        *n_out = s_total;
    }
    if (pre_out) {
        *pre_out = s_pre;
    }
    if (impact_ts_ms_out) {
        *impact_ts_ms_out = s_ts_ms;
    }
    return true;
}
