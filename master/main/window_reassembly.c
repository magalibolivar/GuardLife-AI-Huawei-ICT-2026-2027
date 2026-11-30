/*
 * See window_reassembly.h.
 */
#include "window_reassembly.h"

#include <stdbool.h>
#include <string.h>

static bool s_active;
static uint16_t s_id;
static uint32_t s_started_ms;
static uint32_t s_impact_ts_ms;
static uint16_t s_total;
static uint16_t s_pre;
static uint8_t s_outcome;
static uint16_t s_accel_lsb;
static uint16_t s_gyro_lsb_x10;
static uint32_t s_received_mask; /* bit i = fragment i arrived (22 fragments fit) */
static uint8_t s_expected;
static int16_t s_data[GL_WINDOW_TOTAL_SAMPLES][6];

static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static int popcount32(uint32_t v)
{
    int n = 0;
    while (v) {
        v &= v - 1;
        n++;
    }
    return n;
}

static void print_incomplete(FILE *out)
{
    fprintf(out, "{\"type\":\"window_incomplete\",\"id\":%u,\"received\":%d,\"expected\":%u}\n",
            (unsigned)s_id, popcount32(s_received_mask), (unsigned)s_expected);
}

/* Streams the window as base64 without building the whole string in RAM. */
static void print_window(FILE *out)
{
    fprintf(out,
            "{\"type\":\"window\",\"id\":%u,\"impact_ts_ms\":%lu,\"outcome\":\"%s\",\"hz\":%u,"
            "\"pre\":%u,\"n\":%u,\"accel_lsb_per_g\":%u,\"gyro_lsb_per_dps\":%u.%u,\"data\":\"",
            (unsigned)s_id, (unsigned long)s_impact_ts_ms,
            s_outcome == GL_WINDOW_OUTCOME_FALL_CONFIRMED ? "fall_confirmed" : "false_alarm_not_still",
            (unsigned)WINDOW_SAMPLE_RATE_HZ, (unsigned)s_pre, (unsigned)s_total, (unsigned)s_accel_lsb,
            (unsigned)(s_gyro_lsb_x10 / 10), (unsigned)(s_gyro_lsb_x10 % 10));

    size_t nbytes = (size_t)s_total * 6u * 2u;
    uint8_t triple[3];
    int filled = 0;
    char quad[5] = { 0 };
    for (size_t i = 0; i < nbytes; i++) {
        size_t value_index = i / 2;
        uint16_t v = (uint16_t)s_data[value_index / 6][value_index % 6];
        triple[filled++] = (i % 2 == 0) ? (uint8_t)(v & 0xFF) : (uint8_t)(v >> 8); /* little-endian */
        if (filled == 3) {
            quad[0] = B64[triple[0] >> 2];
            quad[1] = B64[((triple[0] & 0x03) << 4) | (triple[1] >> 4)];
            quad[2] = B64[((triple[1] & 0x0F) << 2) | (triple[2] >> 6)];
            quad[3] = B64[triple[2] & 0x3F];
            fputs(quad, out);
            filled = 0;
        }
    }
    if (filled > 0) {
        if (filled == 1) {
            triple[1] = 0;
        }
        quad[0] = B64[triple[0] >> 2];
        quad[1] = B64[((triple[0] & 0x03) << 4) | (triple[1] >> 4)];
        quad[2] = (filled == 2) ? B64[(triple[1] & 0x0F) << 2] : '=';
        quad[3] = '=';
        fputs(quad, out);
    }
    fputs("\"}\n", out);
    fflush(out);
}

void window_reassembly_init(void)
{
    s_active = false;
    s_received_mask = 0;
}

void window_reassembly_add(const gl_window_frag_t *f, uint32_t now_ms, FILE *out)
{
    if (f->total_samples == 0 || f->total_samples > GL_WINDOW_TOTAL_SAMPLES ||
        f->sample_count == 0 || f->sample_count > GL_WINDOW_SAMPLES_PER_FRAG ||
        f->first_sample % GL_WINDOW_SAMPLES_PER_FRAG != 0 ||
        (uint32_t)f->first_sample + f->sample_count > f->total_samples) {
        return; /* malformed */
    }

    if (!s_active || f->window_id != s_id) {
        if (s_active) {
            print_incomplete(out); /* a new window started before the previous one completed */
        }
        s_active = true;
        s_id = f->window_id;
        s_started_ms = now_ms;
        s_impact_ts_ms = f->impact_ts_ms;
        s_total = f->total_samples;
        s_pre = f->pre_samples;
        s_outcome = f->outcome;
        s_accel_lsb = f->accel_lsb_per_g;
        s_gyro_lsb_x10 = f->gyro_lsb_per_dps_x10;
        s_received_mask = 0;
        s_expected = (uint8_t)((s_total + GL_WINDOW_SAMPLES_PER_FRAG - 1) / GL_WINDOW_SAMPLES_PER_FRAG);
        memset(s_data, 0, sizeof(s_data));
    } else if (f->total_samples != s_total) {
        return; /* inconsistent with the window in progress */
    }

    uint8_t index = (uint8_t)(f->first_sample / GL_WINDOW_SAMPLES_PER_FRAG);
    memcpy(s_data[f->first_sample], f->samples, (size_t)f->sample_count * sizeof(f->samples[0]));
    s_received_mask |= (1u << index);

    if (popcount32(s_received_mask) == s_expected) {
        print_window(out);
        s_active = false;
    }
}

void window_reassembly_tick(uint32_t now_ms, FILE *out)
{
    if (s_active && (uint32_t)(now_ms - s_started_ms) > WINDOW_REASSEMBLY_TIMEOUT_MS) {
        print_incomplete(out);
        s_active = false;
    }
}
