/*
 * SPDX-FileCopyrightText: 2010-2022 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: CC0-1.0
 */

#include <stdbool.h>
#include <stdint.h>
#include <inttypes.h>
#include <stdio.h>

#include "esp_err.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "edge_ai_task.h"
#include "espnow_link.h"
#include "fall_detector.h"
#include "mpu6050.h"
#include "power_button.h"
#include "sos.h"
#include "status_led.h"
#include "telemetry.h"
#include "window_capture.h"

#define SAMPLE_PERIOD_MS 10       /* ~100Hz, matches CONFIG_FREERTOS_HZ=100 */
#define TELEMETRY_DECIMATION 10   /* print/emit "sample" telemetry at ~10Hz */

/* The sampling loop must win over the edge-AI task (edge_ai_task.c), which
 * runs at idle+1 and takes tens of ms per window. */
#define MAIN_LOOP_PRIORITY (tskIDLE_PRIORITY + 3)

/*
 * Single source of truth for the wear/pause toggle: the physical button and
 * a remote GL_CMD_SET_ACTIVE (see espnow_link.h) both just call this rather
 * than duplicating the wake/sleep + baseline-reset + LED + status-broadcast
 * sequence.
 */
static void set_active(bool new_active)
{
    if (new_active) {
        mpu6050_wake();
        fall_detector_init(NULL); /* fresh warmup: new wearing position/orientation */
        edge_ai_task_cancel();    /* a result for a pre-pause impact no longer applies */
        window_capture_init(espnow_link_send_window_frag); /* the ring held pre-sleep samples */
        status_led_set_mode(STATUS_LED_MODE_AWAKE);
    } else {
        mpu6050_sleep();
        status_led_set_mode(STATUS_LED_MODE_STANDBY);
    }
    telemetry_send_status(new_active);
    espnow_link_send_status(new_active);
}

/* SOS events go out on both channels, like fall-detector events. */
static void send_sos_event(const fall_event_t *event)
{
    telemetry_send_event(event);
    espnow_link_send_event(event);
}

/*
 * On-pendant AI (edge_ai.c): the state machine rejected this impact, but the
 * model trained with MindSpore says it was a fall. The pendant raises the
 * alarm by itself, no Internet needed: it latches FALL_CONFIRMED (LED + reset
 * flow unchanged) and sends an ai_fall event with the rejected impact's data.
 */
static void handle_edge_ai(const edge_ai_task_result_t *ai, const fall_event_t *rejected)
{
    telemetry_send_edge_ai(ai->result.probability, ai->result.fall, ai->impact_ts_ms, ai->elapsed_us);
    if (!ai->result.fall || fall_detector_get_state() == FALL_STATE_FALL_CONFIRMED) {
        return; /* not a fall, or an alert is already latched */
    }
    fall_detector_latch_confirmed();
    fall_event_t ev = *rejected;
    ev.type = FALL_EVENT_AI_FALL;
    ev.state_after = FALL_STATE_FALL_CONFIRMED;
    telemetry_send_event(&ev);
    espnow_link_send_event(&ev);
}

void app_main(void)
{
    vTaskPrioritySet(NULL, MAIN_LOOP_PRIORITY);
    ESP_ERROR_CHECK(status_led_init());
    ESP_ERROR_CHECK(power_button_init());

    /*
     * Keep retrying instead of ESP_ERROR_CHECK-aborting: an abort here
     * reboots straight back into the same not-yet-ready/disconnected
     * sensor and loops forever. Blink "recovering" while we wait so it's
     * visible on the device instead of just in the serial log.
     */
    esp_err_t init_err;
    while ((init_err = mpu6050_init()) != ESP_OK) {
        printf("MPU-6050 init failed: %s, retrying...\n", esp_err_to_name(init_err));
        status_led_set_mode(STATUS_LED_MODE_RECOVERING);
        vTaskDelay(pdMS_TO_TICKS(500));
    }

    ESP_ERROR_CHECK(fall_detector_init(NULL));
    ESP_ERROR_CHECK(telemetry_init());
    ESP_ERROR_CHECK(espnow_link_init());
    window_capture_init(espnow_link_send_window_frag);
    sos_init(send_sos_event);
    if (edge_ai_task_init() != ESP_OK) {
        printf("edge AI task could not start: falls are decided by the state machine only\n");
    }

    /*
     * Start paused ("not worn yet") -- the wearer (or the master, remotely)
     * arms detection with a press/command once the pendant is actually on.
     */
    bool active = false;
    bool debug_mode = false; /* GL_CMD_SET_DEBUG_MODE: stream every sample over ESP-NOW */
    set_active(false);

    uint32_t seq = 0;
    uint32_t espnow_seq = 0;
    uint32_t loop_count = 0;
    mpu6050_data_t data;
    fall_event_t last_rejected = { 0 }; /* impact handed to the edge AI */
    TickType_t last_wake = xTaskGetTickCount();

    while (1) {
        uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);
        button_event_t button = power_button_poll(now_ms);
        if (button == BUTTON_EVENT_SHORT) {
            active = !active;
            set_active(active);
        } else if (button == BUTTON_EVENT_LONG) {
            sos_trigger(now_ms, fall_detector_get_state()); /* works even while paused */
        }
        sos_service(now_ms); /* repeats of an active SOS */

        gl_espnow_packet_t cmd;
        if (espnow_link_poll_command(&cmd)) {
            switch ((gl_cmd_type_t)cmd.body.cmd.cmd) {
            case GL_CMD_SET_ACTIVE:
                active = (cmd.body.cmd.bool_arg != 0);
                set_active(active);
                break;
            case GL_CMD_SET_DEBUG_MODE:
                debug_mode = (cmd.body.cmd.bool_arg != 0);
                break;
            case GL_CMD_RESET_ALERT:
                fall_detector_reset();
                sos_clear();
                break;
            }
        }

        if (!active) {
            /* Paused, but an SOS still shows on the LED until it's reset. */
            status_led_set_mode(sos_active() ? STATUS_LED_MODE_FALL_ALERT : STATUS_LED_MODE_STANDBY);
            vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(SAMPLE_PERIOD_MS));
            continue;
        }

        esp_err_t err = mpu6050_read(&data);

        if (err == ESP_OK) {
            uint32_t ts_ms = (uint32_t)(esp_timer_get_time() / 1000);
            /* Before fall_detector_update(): the impact sample must already be
             * in the ring when IMPACT_DETECTED fires (see window_capture.h). */
            window_capture_push(&data);
            fall_event_t event;
            if (fall_detector_update(&data, ts_ms, &event)) {
                telemetry_send_event(&event);
                espnow_link_send_event(&event);
                window_capture_on_event(&event); /* on resolution, starts sending the window */
                if (event.type == FALL_EVENT_FALSE_ALARM_NOT_STILL) {
                    last_rejected = event;
                    if (!edge_ai_task_request()) {
                        printf("edge AI busy or window lost: impact %" PRIu32 " left to the cloud\n", event.ts_ms);
                    }
                }
            }

            loop_count++;
            bool telemetry_tick = (loop_count % TELEMETRY_DECIMATION == 0);
            if (telemetry_tick) {
                telemetry_send_sample(seq++, &data, fall_detector_get_state());
            }
            /* debug_mode streams every sample over ESP-NOW regardless of the
             * UART decimation above; espnow_seq is its own counter since it
             * advances at a different (possibly 100Hz) rate. */
            if (telemetry_tick || debug_mode) {
                espnow_link_send_sample(espnow_seq++, &data, fall_detector_get_state());
            }
        } else if (err == ESP_ERR_INVALID_STATE) {
            /* Sensor was asleep/reset; mpu6050_read() already re-woke it. */
            printf("MPU-6050 was asleep, re-woken. Retrying...\n");
        } else {
            printf("MPU-6050 read failed: %s\n", esp_err_to_name(err));
        }

        edge_ai_task_result_t ai;
        if (edge_ai_task_poll(&ai)) {
            handle_edge_ai(&ai, &last_rejected);
        }

        /* At most one window fragment per 10 ms loop: ~220 ms per window,
         * never blocking the sampling. */
        window_capture_service();

        /*
         * A confirmed fall stays visually latched regardless of this cycle's
         * I2C outcome -- a transient hiccup right after a fall shouldn't
         * visually downgrade the alert back to "recovering".
         */
        if (fall_detector_get_state() == FALL_STATE_FALL_CONFIRMED || sos_active()) {
            status_led_set_mode(STATUS_LED_MODE_FALL_ALERT);
        } else if (err == ESP_OK) {
            status_led_set_mode(STATUS_LED_MODE_AWAKE);
        } else {
            status_led_set_mode(STATUS_LED_MODE_RECOVERING);
        }

        vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(SAMPLE_PERIOD_MS));
    }
}
