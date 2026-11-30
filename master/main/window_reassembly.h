/*
 * GuardLife master: rebuilds the signal windows the pendant sends as
 * GL_MSG_WINDOW_FRAG fragments (ESP-NOW protocol v2) and prints each one as
 * a single JSON line for the webapp / the cloud bridge:
 *
 *   {"type":"window","id":7,"impact_ts_ms":123456,"outcome":"fall_confirmed",
 *    "hz":100,"pre":150,"n":400,"accel_lsb_per_g":4096,"gyro_lsb_per_dps":65.5,
 *    "data":"<base64>"}
 *
 * data = n samples x 6 axes (ax, ay, az, gx, gy, gz), each an int16 in
 * little-endian, sample after sample. Divide by accel_lsb_per_g /
 * gyro_lsb_per_dps to get g and deg/s.
 *
 * If fragments are missing when a new window starts or after
 * WINDOW_REASSEMBLY_TIMEOUT_MS, it prints instead:
 *   {"type":"window_incomplete","id":7,"received":20,"expected":22}
 *
 * Hardware-free (plain C + stdio) so it is unit-tested on a PC.
 */
#pragma once

#include <stdint.h>
#include <stdio.h>

#include "espnow_protocol.h"

#ifdef __cplusplus
extern "C" {
#endif

#define WINDOW_REASSEMBLY_TIMEOUT_MS 2000u
#define WINDOW_SAMPLE_RATE_HZ 100u

void window_reassembly_init(void);
void window_reassembly_add(const gl_window_frag_t *frag, uint32_t now_ms, FILE *out);
void window_reassembly_tick(uint32_t now_ms, FILE *out);

#ifdef __cplusplus
}
#endif
