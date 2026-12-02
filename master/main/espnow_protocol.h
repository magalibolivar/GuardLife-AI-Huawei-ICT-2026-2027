/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * GuardLife ESP-NOW wire format. This header is the contract between this
 * pendant (the ESP-NOW "slave") and the separate master project -- keep it
 * self-contained (no dependency on this project's other headers) so it can
 * be copied verbatim into that project. Full protocol writeup, including
 * the discovery sequence and what each message/command means, lives in
 * ESPNOW_PROTOCOL.md at the repo root.
 *
 * Both ends of this link are assumed to be ESP32 running ESP-IDF with the
 * same struct packing (#pragma pack(1) below) and the same (little-endian)
 * byte order -- the packet is sent as a raw memory image, not serialized
 * field-by-field. Don't reuse this header for a link to non-ESP32 hardware
 * without adding real (de)serialization.
 */
#pragma once
/* Classic guard too: the pendant and master copies of this file are
 * different paths, and #pragma once alone treats them as different headers. */
#ifndef GL_ESPNOW_PROTOCOL_H
#define GL_ESPNOW_PROTOCOL_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define GL_ESPNOW_MAGIC   0x474Cu /* "GL" */
#define GL_ESPNOW_VERSION 2u /* v2: variable-length packets + GL_MSG_WINDOW_FRAG.
                                  v1 and v2 don't interoperate: reflash both ends. */

typedef enum {
    GL_MSG_ANNOUNCE = 0, /* slave -> broadcast: "I exist, here's my current state" */
    GL_MSG_SAMPLE,       /* slave -> master: one sensor sample */
    GL_MSG_EVENT,        /* slave -> master: a fall_detector phase transition */
    GL_MSG_STATUS,       /* slave -> master: active/inactive toggled */
    GL_MSG_CMD,          /* master -> slave: a command */
    GL_MSG_WINDOW_FRAG,  /* slave -> master: one fragment of a signal window (v2) */
} gl_msg_type_t;

/*
 * Signal window (v2). Every time the fall detector resolves an impact
 * (IMPACT_CONFIRM -> FALL_CONFIRMED or FALSE_ALARM_NOT_STILL), the pendant
 * sends the raw signal around that impact so the master/cloud can run the
 * fall-classification model on it. 1.5 s before + 2.5 s after the impact at
 * 100 Hz = 400 samples x 6 axes as int16 = 4800 bytes, split in 22 fragments.
 * Samples are raw sensor counts: divide by accel_lsb_per_g / (gyro_lsb_per_dps_x10 / 10).
 */
#define GL_WINDOW_PRE_SAMPLES      150u
#define GL_WINDOW_TOTAL_SAMPLES    400u
#define GL_WINDOW_SAMPLES_PER_FRAG 19u
#define GL_WINDOW_FRAG_COUNT \
    ((GL_WINDOW_TOTAL_SAMPLES + GL_WINDOW_SAMPLES_PER_FRAG - 1u) / GL_WINDOW_SAMPLES_PER_FRAG)

typedef enum {
    GL_WINDOW_OUTCOME_FALSE_ALARM = 0, /* the state machine rejected it (false_alarm_not_still) */
    GL_WINDOW_OUTCOME_FALL_CONFIRMED,  /* the state machine confirmed it */
} gl_window_outcome_t;

typedef enum {
    GL_CMD_SET_ACTIVE = 0,  /* body.cmd.bool_arg: 1 = arm detection, 0 = pause it */
    GL_CMD_SET_DEBUG_MODE,  /* body.cmd.bool_arg: 1 = stream every sample, 0 = decimated */
    GL_CMD_RESET_ALERT,     /* no argument: clear a latched FALL_CONFIRMED */
} gl_cmd_type_t;

/*
 * fall_state (gl_sample_t.fall_state, gl_event_t.state_after) mirrors
 * fall_state_t in main/fall_detector.h byte-for-byte -- duplicated here
 * (not #included) to keep this header portable:
 *   0=warmup  1=idle  2=free_fall  3=impact_confirm  4=fall_confirmed
 *
 * event (gl_event_t.event) mirrors fall_event_type_t the same way:
 *   0=free_fall_suspected  1=impact_detected  2=false_alarm_freefall_timeout
 *   3=false_alarm_not_still  4=fall_confirmed  5=sos (SOS button; repeated
 *   3 times with the same ts_ms -- deduplicate by it)  6=ai_fall (the
 *   on-pendant model saw a fall in an impact the state machine rejected;
 *   same fields and ts_ms as that false_alarm_not_still, latches like 4)
 */

#pragma pack(push, 1)

typedef struct {
    uint8_t active;      /* 0/1 */
    uint8_t debug_mode;  /* 0/1 */
} gl_announce_t;

typedef struct {
    uint32_t seq;
    float ax, ay, az;    /* g */
    float gx, gy, gz;    /* deg/s */
    float temp;          /* C */
    uint8_t fall_state;
} gl_sample_t;

typedef struct {
    uint8_t event;
    uint8_t state_after;
    uint32_t ts_ms;
    float svm_g;
    float peak_impact_svm_g;
    float peak_gyro_dps;
    float tilt_change_deg;
} gl_event_t;

typedef struct {
    uint8_t active; /* 0/1 */
} gl_status_t;

typedef struct {
    uint8_t cmd;      /* gl_cmd_type_t */
    uint8_t bool_arg; /* meaning depends on cmd, see gl_cmd_type_t above */
} gl_cmd_t;

typedef struct {
    uint16_t window_id;            /* increments per window; all fragments of one window share it */
    uint32_t impact_ts_ms;         /* pendant uptime at the impact sample */
    uint16_t total_samples;        /* samples in the whole window (<= GL_WINDOW_TOTAL_SAMPLES) */
    uint16_t pre_samples;          /* index of the impact sample inside the window */
    uint16_t first_sample;         /* index (inside the window) of samples[0] of this fragment */
    uint8_t sample_count;          /* valid rows in samples[] (<= GL_WINDOW_SAMPLES_PER_FRAG) */
    uint8_t outcome;               /* gl_window_outcome_t */
    uint16_t accel_lsb_per_g;      /* 4096 at +/-8 g */
    uint16_t gyro_lsb_per_dps_x10; /* 655 at +/-500 dps (65.5 LSB per deg/s) */
    int16_t samples[GL_WINDOW_SAMPLES_PER_FRAG][6]; /* ax, ay, az, gx, gy, gz (raw counts) */
} gl_window_frag_t;

typedef struct {
    uint16_t magic;   /* GL_ESPNOW_MAGIC -- reject anything else outright */
    uint8_t version;  /* GL_ESPNOW_VERSION */
    uint8_t type;     /* gl_msg_type_t */
    union {
        gl_announce_t announce;
        gl_sample_t sample;
        gl_event_t event;
        gl_status_t status;
        gl_cmd_t cmd;
        gl_window_frag_t window_frag;
    } body;
} gl_espnow_packet_t;

#pragma pack(pop)

#define GL_PACKET_HEADER_SIZE offsetof(gl_espnow_packet_t, body)

/*
 * v2: packets go on the air with their real size (header + that type's
 * body), not sizeof(gl_espnow_packet_t) -- otherwise every 100 Hz sample
 * would be padded to the size of a window fragment. Senders pass this to
 * esp_now_send(); receivers check len == gl_packet_size(pkt->type).
 * Returns 0 for an unknown type (receivers must drop it).
 */
static inline size_t gl_packet_size(uint8_t type)
{
    switch (type) {
    case GL_MSG_ANNOUNCE:    return GL_PACKET_HEADER_SIZE + sizeof(gl_announce_t);
    case GL_MSG_SAMPLE:      return GL_PACKET_HEADER_SIZE + sizeof(gl_sample_t);
    case GL_MSG_EVENT:       return GL_PACKET_HEADER_SIZE + sizeof(gl_event_t);
    case GL_MSG_STATUS:      return GL_PACKET_HEADER_SIZE + sizeof(gl_status_t);
    case GL_MSG_CMD:         return GL_PACKET_HEADER_SIZE + sizeof(gl_cmd_t);
    case GL_MSG_WINDOW_FRAG: return GL_PACKET_HEADER_SIZE + sizeof(gl_window_frag_t);
    default:                 return 0;
    }
}

/* Validates magic, version, type and length in one place for both ends. */
static inline int gl_packet_is_valid(const uint8_t *data, int len)
{
    if (data == NULL || len < (int)GL_PACKET_HEADER_SIZE) {
        return 0;
    }
    const gl_espnow_packet_t *pkt = (const gl_espnow_packet_t *)data;
    if (pkt->magic != GL_ESPNOW_MAGIC || pkt->version != GL_ESPNOW_VERSION) {
        return 0;
    }
    size_t expected = gl_packet_size(pkt->type);
    return expected != 0 && (size_t)len == expected;
}

/* ESP-NOW v1 caps a payload at 250 bytes (ESP_NOW_MAX_DATA_LEN). */
#ifdef __cplusplus
static_assert(sizeof(gl_espnow_packet_t) <= 250, "ESP-NOW payload is limited to 250 bytes");
#else
_Static_assert(sizeof(gl_espnow_packet_t) <= 250, "ESP-NOW payload is limited to 250 bytes");
#endif

#ifdef __cplusplus
}
#endif

#endif /* GL_ESPNOW_PROTOCOL_H */
