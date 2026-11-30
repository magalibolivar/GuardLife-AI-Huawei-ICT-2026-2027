/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * See sos.h.
 */
#include "sos.h"

#include <string.h>

static sos_send_fn s_send;
static bool s_active;
static int s_sent;
static uint32_t s_ts_ms;
static uint32_t s_last_sent_ms;
static fall_state_t s_state;

static void send_now(uint32_t now_ms)
{
    fall_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.type = FALL_EVENT_SOS;
    ev.state_after = s_state;
    ev.ts_ms = s_ts_ms; /* same on every repeat: receivers deduplicate by it */
    if (s_send) {
        s_send(&ev);
    }
    s_sent++;
    s_last_sent_ms = now_ms;
}

void sos_init(sos_send_fn send)
{
    s_send = send;
    s_active = false;
    s_sent = 0;
}

void sos_trigger(uint32_t now_ms, fall_state_t current_state)
{
    if (s_active) {
        return;
    }
    s_active = true;
    s_sent = 0;
    s_ts_ms = now_ms;
    s_state = current_state;
    send_now(now_ms);
}

void sos_service(uint32_t now_ms)
{
    if (s_active && s_sent < SOS_REPEATS && (uint32_t)(now_ms - s_last_sent_ms) >= SOS_REPEAT_INTERVAL_MS) {
        send_now(now_ms);
    }
}

bool sos_active(void)
{
    return s_active;
}

void sos_clear(void)
{
    s_active = false;
}
