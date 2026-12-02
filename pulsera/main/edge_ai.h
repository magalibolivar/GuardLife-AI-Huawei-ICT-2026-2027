/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * GuardLife AI on the pendant itself ("edge AI").
 *
 * Runs the same 1D CNN that the cloud serves from ModelArts (trained with
 * MindSpore, 2,729 parameters = 11 KB of flash, weights exported to edge_ai_weights.h by
 * nube/entrenamiento/export_cnn_c.py) on the 4 s signal window around an
 * impact. That window is the same one window_capture.c sends to the master.
 * It's a C port of nube/guardlife_ai/cnn.py: input preparation (alignment,
 * the 4 orientation-free channels, 100 -> 50 Hz) and forward pass.
 *
 * Why: the state machine misses falls with little stillness or tilt
 * afterwards. With this, the pendant can raise the alarm for those too, with
 * no Internet: the cloud adds history, the agent and retraining, but is no
 * longer needed to catch them.
 *
 * Hardware-free on purpose (no ESP-IDF includes): it also builds on a PC and
 * tests_host/test_edge_ai.py checks it gives the same probability as numpy.
 * The FreeRTOS glue (background task, so the 100 Hz loop never blocks) lives
 * in edge_ai_task.c.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EDGE_AI_WIN_SAMPLES 400u  /* 4 s at 100 Hz */
#define EDGE_AI_PRE_SAMPLES 150u  /* impact position inside the window */
#define EDGE_AI_STEPS 200u        /* after 100 -> 50 Hz */
#define EDGE_AI_CHANNELS 4u

/* Probability at or above which the pendant treats the impact as a fall. Same
 * cut as the cloud (cnn.json threshold), so both decide alike. */
#define EDGE_AI_THRESHOLD 0.5f

typedef struct {
    float logit;
    float probability; /* 0..1 */
    bool fall;         /* probability >= EDGE_AI_THRESHOLD */
} edge_ai_result_t;

/**
 * @brief Classify one impact window.
 *
 * @param window  n samples x 6 axes (ax, ay, az, gx, gy, gz) in raw counts,
 *                exactly as stored by window_capture.c.
 * @param n       samples in the window (>= 1; shorter windows repeat their edges,
 *                like the cloud does).
 * @param pre     index of the impact sample inside the window.
 * @param accel_lsb_per_g   e.g. 4096 at +/-8 g.
 * @param gyro_lsb_per_dps  e.g. 65.5 at +/-500 dps.
 * @param out     filled on success.
 * @return false if the arguments are invalid (nothing is written).
 *
 * Not reentrant: uses static buffers (~13 KB) instead of the stack.
 */
bool edge_ai_classify(const int16_t (*window)[6], uint16_t n, uint16_t pre, float accel_lsb_per_g,
                      float gyro_lsb_per_dps, edge_ai_result_t *out);

/** @brief Multiply-accumulates per window (to estimate the cost on the device). */
uint32_t edge_ai_macs(void);

#ifdef __cplusplus
}
#endif
