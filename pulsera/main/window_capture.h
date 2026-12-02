/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Signal window capture for GuardLife AI (ESP-NOW protocol v2).
 *
 * Keeps the last few seconds of samples in a ring buffer. When the fall
 * detector resolves an impact (confirmed or rejected), it sends the window
 * around that impact -- GL_WINDOW_PRE_SAMPLES before, the rest after -- to
 * the master as GL_MSG_WINDOW_FRAG packets, so the cloud model can decide on
 * every impact instead of only on the ones the state machine confirms.
 *
 * Sending is paced: at most one fragment per call to window_capture_service(),
 * which the 100 Hz main loop calls once per iteration. A full window (22
 * fragments) goes out in ~220 ms without ever blocking the sampling loop.
 *
 * Hardware-free on purpose (no ESP-IDF includes beyond the protocol header):
 * the sender is injected, so this file also builds and is unit-tested on a
 * PC (see test/test_window_capture.c).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "espnow_protocol.h"
#include "fall_detector.h"
#include "mpu6050.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Must cover the whole window plus the samples that arrive while it's being
 * sent (~22 at one fragment per 10 ms loop). 512 x 12 bytes = 6 KB. */
#define WINDOW_CAPTURE_RING_SAMPLES 512u

/* Raw-count scale of the MPU-6050 configuration in mpu6050.c (+/-8 g, +/-500 dps). */
#define WINDOW_CAPTURE_ACCEL_LSB_PER_G      4096u
#define WINDOW_CAPTURE_GYRO_LSB_PER_DPS_X10 655u

/* Queues one fragment for the master. Returns false if it can't right now
 * (no master known yet, queue full): the same fragment is retried later. */
typedef bool (*window_capture_send_fn)(const gl_window_frag_t *frag);

/** @brief Forget everything (call on startup and whenever detection is re-armed). */
void window_capture_init(window_capture_send_fn send);

/** @brief Store one sample. Call for every successful sensor read, BEFORE fall_detector_update(). */
void window_capture_push(const mpu6050_data_t *sample);

/** @brief Feed every fall_detector event (marks impacts, starts sending on resolution). */
void window_capture_on_event(const fall_event_t *event);

/** @brief Send at most one pending fragment. Call once per main-loop iteration. */
void window_capture_service(void);

/** @brief True while a window is waiting to be sent or being sent. */
bool window_capture_busy(void);

/**
 * @brief Copy the last resolved window (the one window_capture_on_event() just
 *        queued for sending) so the on-pendant model can classify it.
 *
 * Call it right after window_capture_on_event() reports a resolution: the
 * samples are still in the ring. Returns false if there is no window or its
 * samples were already overwritten.
 *
 * @param dst      at least GL_WINDOW_TOTAL_SAMPLES rows.
 * @param n_out    samples copied.
 * @param pre_out  impact position inside the copy.
 * @param impact_ts_ms_out  pendant uptime at the impact sample.
 */
bool window_capture_copy_last(int16_t (*dst)[6], uint16_t *n_out, uint16_t *pre_out, uint32_t *impact_ts_ms_out);

#ifdef __cplusplus
}
#endif
