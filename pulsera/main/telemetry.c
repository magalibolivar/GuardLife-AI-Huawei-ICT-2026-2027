/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * See telemetry.h. JSON contract documented in WEBAPP_COMPANION.md section 3.
 */
#include "telemetry.h"

#include <inttypes.h>
#include <stdio.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"

#define TELEMETRY_QUEUE_DEPTH 20

typedef enum {
    TELEMETRY_MSG_SAMPLE,
    TELEMETRY_MSG_EVENT,
    TELEMETRY_MSG_STATUS,
    TELEMETRY_MSG_EDGE_AI,
} telemetry_msg_type_t;

typedef struct {
    telemetry_msg_type_t type;
    uint32_t seq;                 /* valid when type == SAMPLE */
    mpu6050_data_t sample;        /* valid when type == SAMPLE */
    fall_state_t sample_fall_state; /* valid when type == SAMPLE */
    fall_event_t event;           /* valid when type == EVENT */
    bool active;                  /* valid when type == STATUS */
    float ai_probability;         /* valid when type == EDGE_AI */
    bool ai_fall;                 /* valid when type == EDGE_AI */
    uint32_t ai_impact_ts_ms;     /* valid when type == EDGE_AI */
    uint32_t ai_elapsed_us;       /* valid when type == EDGE_AI */
} telemetry_msg_t;

static const char *TAG = "telemetry";
static QueueHandle_t s_queue = NULL;

static const char *fall_state_name(fall_state_t s)
{
    switch (s) {
    case FALL_STATE_WARMUP: return "warmup";
    case FALL_STATE_IDLE: return "idle";
    case FALL_STATE_FREE_FALL: return "free_fall";
    case FALL_STATE_IMPACT_CONFIRM: return "impact_confirm";
    case FALL_STATE_FALL_CONFIRMED: return "fall_confirmed";
    }
    return "unknown";
}

static const char *fall_event_name(fall_event_type_t t)
{
    switch (t) {
    case FALL_EVENT_FREE_FALL_SUSPECTED: return "free_fall_suspected";
    case FALL_EVENT_IMPACT_DETECTED: return "impact_detected";
    case FALL_EVENT_FALSE_ALARM_FREEFALL_TIMEOUT: return "false_alarm_freefall_timeout";
    case FALL_EVENT_FALSE_ALARM_NOT_STILL: return "false_alarm_not_still";
    case FALL_EVENT_FALL_CONFIRMED: return "fall_confirmed";
    case FALL_EVENT_SOS: return "sos";
    case FALL_EVENT_AI_FALL: return "ai_fall";
    }
    return "unknown";
}

static void print_sample(uint32_t seq, const mpu6050_data_t *d, fall_state_t fall_state)
{
    printf("Accel [g]  X:%+6.2f  Y:%+6.2f  Z:%+6.2f | "
           "Gyro [dps]  X:%+7.1f  Y:%+7.1f  Z:%+7.1f | "
           "Temp: %.1f C\n",
           d->accel_x_g, d->accel_y_g, d->accel_z_g,
           d->gyro_x_dps, d->gyro_y_dps, d->gyro_z_dps,
           d->temp_c);

    printf("{\"type\":\"sample\",\"seq\":%" PRIu32
           ",\"ax\":%.2f,\"ay\":%.2f,\"az\":%.2f,"
           "\"gx\":%.1f,\"gy\":%.1f,\"gz\":%.1f,\"temp\":%.1f,"
           "\"fall_state\":\"%s\"}\n",
           seq,
           d->accel_x_g, d->accel_y_g, d->accel_z_g,
           d->gyro_x_dps, d->gyro_y_dps, d->gyro_z_dps, d->temp_c,
           fall_state_name(fall_state));
}

static void print_event(const fall_event_t *ev)
{
    const char *event_name = fall_event_name(ev->type);
    const char *state_name = fall_state_name(ev->state_after);

    switch (ev->type) {
    case FALL_EVENT_FREE_FALL_SUSPECTED:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32
               ",\"svm_g\":%.2f}\n",
               event_name, state_name, ev->ts_ms, ev->svm_g);
        break;
    case FALL_EVENT_IMPACT_DETECTED:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32
               ",\"svm_g\":%.2f,\"peak_gyro_dps\":%.1f}\n",
               event_name, state_name, ev->ts_ms, ev->svm_g, ev->peak_gyro_dps);
        break;
    case FALL_EVENT_FALSE_ALARM_FREEFALL_TIMEOUT:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32 "}\n",
               event_name, state_name, ev->ts_ms);
        break;
    case FALL_EVENT_FALSE_ALARM_NOT_STILL:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32
               ",\"tilt_change_deg\":%.1f,\"peak_impact_svm_g\":%.2f,\"peak_gyro_dps\":%.1f}\n",
               event_name, state_name, ev->ts_ms, ev->tilt_change_deg, ev->peak_impact_svm_g, ev->peak_gyro_dps);
        break;
    case FALL_EVENT_FALL_CONFIRMED:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32
               ",\"impact_svm_g\":%.2f,\"tilt_change_deg\":%.1f,\"peak_gyro_dps\":%.1f}\n",
               event_name, state_name, ev->ts_ms, ev->peak_impact_svm_g, ev->tilt_change_deg, ev->peak_gyro_dps);
        break;
    case FALL_EVENT_SOS:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32 "}\n",
               event_name, state_name, ev->ts_ms);
        break;
    case FALL_EVENT_AI_FALL:
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32
               ",\"tilt_change_deg\":%.1f,\"peak_impact_svm_g\":%.2f,\"peak_gyro_dps\":%.1f}\n",
               event_name, state_name, ev->ts_ms, ev->tilt_change_deg, ev->peak_impact_svm_g, ev->peak_gyro_dps);
        break;
    }

    if (ev->type == FALL_EVENT_SOS) {
        ESP_LOGE(TAG, "SOS (button held)");
    } else if (ev->type == FALL_EVENT_AI_FALL) {
        ESP_LOGE(TAG, "FALL DETECTED BY THE ON-PENDANT AI (state machine had rejected it)");
    } else if (ev->type == FALL_EVENT_FALL_CONFIRMED) {
        ESP_LOGE(TAG, "FALL CONFIRMED (impact=%.2fg tilt=%.1fdeg peak_gyro=%.1fdps)",
                 ev->peak_impact_svm_g, ev->tilt_change_deg, ev->peak_gyro_dps);
    } else {
        ESP_LOGW(TAG, "fall event: %s (state=%s)", event_name, state_name);
    }
}

static void print_status(bool active)
{
    printf("{\"type\":\"status\",\"active\":%s}\n", active ? "true" : "false");
    ESP_LOGI(TAG, "detection %s (power button)", active ? "resumed" : "paused");
}

static void telemetry_task(void *arg)
{
    (void)arg;
    telemetry_msg_t msg;
    while (1) {
        if (xQueueReceive(s_queue, &msg, portMAX_DELAY) == pdTRUE) {
            switch (msg.type) {
            case TELEMETRY_MSG_SAMPLE:
                print_sample(msg.seq, &msg.sample, msg.sample_fall_state);
                break;
            case TELEMETRY_MSG_EVENT:
                print_event(&msg.event);
                break;
            case TELEMETRY_MSG_STATUS:
                print_status(msg.active);
                break;
            case TELEMETRY_MSG_EDGE_AI:
                printf("{\"type\":\"edge_ai\",\"impact_ts_ms\":%" PRIu32 ",\"probability\":%.3f,"
                       "\"fall\":%s,\"elapsed_ms\":%.1f}\n",
                       msg.ai_impact_ts_ms, msg.ai_probability, msg.ai_fall ? "true" : "false",
                       msg.ai_elapsed_us / 1000.0);
                break;
            }
        }
    }
}

esp_err_t telemetry_init(void)
{
    s_queue = xQueueCreate(TELEMETRY_QUEUE_DEPTH, sizeof(telemetry_msg_t));
    if (!s_queue) {
        return ESP_ERR_NO_MEM;
    }

    BaseType_t created = xTaskCreate(telemetry_task, "telemetry", 4096, NULL,
                                      tskIDLE_PRIORITY + 1, NULL);
    return (created == pdPASS) ? ESP_OK : ESP_FAIL;
}

void telemetry_send_sample(uint32_t seq, const mpu6050_data_t *data, fall_state_t fall_state)
{
    if (!s_queue) {
        return;
    }
    telemetry_msg_t msg = {
        .type = TELEMETRY_MSG_SAMPLE,
        .seq = seq,
        .sample = *data,
        .sample_fall_state = fall_state,
    };
    xQueueSend(s_queue, &msg, 0); /* non-blocking; drop if the queue is full */
}

void telemetry_send_event(const fall_event_t *event)
{
    if (!s_queue) {
        return;
    }
    telemetry_msg_t msg = {
        .type = TELEMETRY_MSG_EVENT,
        .event = *event,
    };
    xQueueSend(s_queue, &msg, pdMS_TO_TICKS(20)); /* short bounded wait, events are rare and matter */
}

void telemetry_send_status(bool active)
{
    if (!s_queue) {
        return;
    }
    telemetry_msg_t msg = {
        .type = TELEMETRY_MSG_STATUS,
        .active = active,
    };
    xQueueSend(s_queue, &msg, pdMS_TO_TICKS(20));
}

void telemetry_send_edge_ai(float probability, bool fall, uint32_t impact_ts_ms, uint32_t elapsed_us)
{
    if (!s_queue) {
        return;
    }
    telemetry_msg_t msg = {
        .type = TELEMETRY_MSG_EDGE_AI,
        .ai_probability = probability,
        .ai_fall = fall,
        .ai_impact_ts_ms = impact_ts_ms,
        .ai_elapsed_us = elapsed_us,
    };
    xQueueSend(s_queue, &msg, pdMS_TO_TICKS(20));
}
