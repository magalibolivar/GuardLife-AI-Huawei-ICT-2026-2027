#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#include "espnow_protocol.h"
#include "window_reassembly.h"

#define PENDANT_TIMEOUT_MS 5000 /* no telemetry for this long => consider it lost */

static const char *TAG = "master";
static QueueHandle_t s_rx_queue;

static uint8_t s_pendant_mac[ESP_NOW_ETH_ALEN];
static volatile bool s_pendant_known = false;
static volatile int64_t s_last_rx_us = 0;

typedef struct {
    uint8_t mac[ESP_NOW_ETH_ALEN];
    gl_espnow_packet_t pkt;
} rx_item_t;

/* Mirrors the mapping documented in ESPNOW_PROTOCOL.md section 2 -- keep in
 * sync with fall_state_t / fall_event_type_t on the pendant side. */
static const char *fall_state_name(uint8_t s)
{
    switch (s) {
    case 0: return "warmup";
    case 1: return "idle";
    case 2: return "free_fall";
    case 3: return "impact_confirm";
    case 4: return "fall_confirmed";
    default: return "unknown";
    }
}

static const char *event_name(uint8_t e)
{
    switch (e) {
    case 0: return "free_fall_suspected";
    case 1: return "impact_detected";
    case 2: return "false_alarm_freefall_timeout";
    case 3: return "false_alarm_not_still";
    case 4: return "fall_confirmed";
    case 5: return "sos";
    case 6: return "ai_fall";
    default: return "unknown";
    }
}

static void print_link(bool paired)
{
    printf("{\"type\":\"link\",\"paired\":%s}\n", paired ? "true" : "false");
}

/* NOTE: unlike GuardLife's own telemetry.c (which prints a different field
 * set per event type to keep the cable JSON terse), this always prints every
 * field the ESP-NOW struct carries -- it's fixed-size on the wire either
 * way, so there's no reason to trim it here. The webapp only reads the
 * fields it cares about per event type, so this is compatible, just not
 * byte-identical to the direct-cable output. */
static void handle_packet(const uint8_t *src_mac, const gl_espnow_packet_t *pkt)
{
    switch ((gl_msg_type_t)pkt->type) {
    case GL_MSG_ANNOUNCE: {
        bool was_known = s_pendant_known;
        if (!esp_now_is_peer_exist(src_mac)) {
            esp_now_peer_info_t peer = { 0 };
            memcpy(peer.peer_addr, src_mac, ESP_NOW_ETH_ALEN);
            peer.channel = CONFIG_GUARDLIFE_MASTER_ESPNOW_CHANNEL;
            peer.ifidx = WIFI_IF_STA;
            peer.encrypt = false;
            ESP_ERROR_CHECK(esp_now_add_peer(&peer));
        }
        memcpy(s_pendant_mac, src_mac, ESP_NOW_ETH_ALEN);
        s_pendant_known = true;
        s_last_rx_us = esp_timer_get_time();
        if (!was_known) {
            print_link(true);
        }
        break;
    }
    case GL_MSG_SAMPLE:
        s_last_rx_us = esp_timer_get_time();
        printf("{\"type\":\"sample\",\"seq\":%" PRIu32
               ",\"ax\":%.2f,\"ay\":%.2f,\"az\":%.2f,"
               "\"gx\":%.1f,\"gy\":%.1f,\"gz\":%.1f,\"temp\":%.1f,"
               "\"fall_state\":\"%s\"}\n",
               pkt->body.sample.seq, pkt->body.sample.ax, pkt->body.sample.ay, pkt->body.sample.az,
               pkt->body.sample.gx, pkt->body.sample.gy, pkt->body.sample.gz, pkt->body.sample.temp,
               fall_state_name(pkt->body.sample.fall_state));
        break;
    case GL_MSG_EVENT:
        s_last_rx_us = esp_timer_get_time();
        printf("{\"type\":\"event\",\"event\":\"%s\",\"state\":\"%s\",\"ts_ms\":%" PRIu32
               ",\"svm_g\":%.2f,\"peak_impact_svm_g\":%.2f,\"peak_gyro_dps\":%.1f,"
               "\"tilt_change_deg\":%.1f}\n",
               event_name(pkt->body.event.event), fall_state_name(pkt->body.event.state_after),
               pkt->body.event.ts_ms, pkt->body.event.svm_g, pkt->body.event.peak_impact_svm_g,
               pkt->body.event.peak_gyro_dps, pkt->body.event.tilt_change_deg);
        break;
    case GL_MSG_STATUS:
        s_last_rx_us = esp_timer_get_time();
        printf("{\"type\":\"status\",\"active\":%s}\n", pkt->body.status.active ? "true" : "false");
        break;
    case GL_MSG_WINDOW_FRAG:
        /* v2: fragments of the signal window around an impact; printed as one
         * {"type":"window",...} line once all of them arrive (window_reassembly.h). */
        s_last_rx_us = esp_timer_get_time();
        window_reassembly_add(&pkt->body.window_frag, (uint32_t)(s_last_rx_us / 1000), stdout);
        break;
    case GL_MSG_CMD:
        break; /* that direction is master -> pendant, not received here */
    }
}

static void recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    /* v2: checks magic, version, type and that len is that type's real size. */
    if (info == NULL || !gl_packet_is_valid(data, len)) {
        return;
    }
    rx_item_t item;
    memset(&item, 0, sizeof(item));
    memcpy(item.mac, info->src_addr, ESP_NOW_ETH_ALEN);
    memcpy(&item.pkt, data, (size_t)len); /* only len bytes are on the wire */
    xQueueSend(s_rx_queue, &item, 0); /* WiFi task context -- stay non-blocking */
}

static void rx_task(void *arg)
{
    (void)arg;
    rx_item_t item;
    while (1) {
        if (xQueueReceive(s_rx_queue, &item, pdMS_TO_TICKS(250)) == pdTRUE) {
            handle_packet(item.mac, &item.pkt);
        }
        window_reassembly_tick((uint32_t)(esp_timer_get_time() / 1000), stdout);
        if (s_pendant_known && (esp_timer_get_time() - s_last_rx_us) > (int64_t)PENDANT_TIMEOUT_MS * 1000) {
            s_pendant_known = false;
            print_link(false);
        }
    }
}

static void send_cmd_to_pendant(gl_cmd_type_t cmd, uint8_t bool_arg)
{
    if (!s_pendant_known) {
        ESP_LOGW(TAG, "no pendant known yet, dropping command");
        return;
    }
    gl_espnow_packet_t pkt = { 0 };
    pkt.magic = GL_ESPNOW_MAGIC;
    pkt.version = GL_ESPNOW_VERSION;
    pkt.type = GL_MSG_CMD;
    pkt.body.cmd.cmd = (uint8_t)cmd;
    pkt.body.cmd.bool_arg = bool_arg;
    esp_err_t err = esp_now_send(s_pendant_mac, (const uint8_t *)&pkt, gl_packet_size(pkt.type));
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_now_send failed: %s", esp_err_to_name(err));
    }
}

/*
 * Tiny hand-rolled parser, not a JSON library -- the incoming vocabulary
 * from the webapp (WEBAPP_COMPANION.md section 10.1) is 3 fixed commands,
 * not worth pulling in cJSON for. Reads line-by-line from stdin, which
 * ESP-IDF's default console setup already routes to the USB/UART0 the
 * webapp is writing to. If that doesn't behave the way you expect on your
 * board's console config, the fallback is reading raw bytes with
 * driver/uart.h instead of stdio.
 */
static void serial_cmd_task(void *arg)
{
    (void)arg;
    char line[128];
    while (1) {
        if (fgets(line, sizeof(line), stdin) == NULL) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        if (strstr(line, "\"reset_alert\"") != NULL) {
            send_cmd_to_pendant(GL_CMD_RESET_ALERT, 0);
        } else if (strstr(line, "\"set_active\"") != NULL) {
            bool value = strstr(line, "\"value\":true") != NULL;
            send_cmd_to_pendant(GL_CMD_SET_ACTIVE, value ? 1 : 0);
        } else if (strstr(line, "\"set_debug_mode\"") != NULL) {
            bool value = strstr(line, "\"value\":true") != NULL;
            send_cmd_to_pendant(GL_CMD_SET_DEBUG_MODE, value ? 1 : 0);
        }
    }
}

static void wifi_bring_up(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());
    /* Station mode, never esp_wifi_connect()'d -- no AP association, same
     * as the pendant side (see ESPNOW_PROTOCOL.md section 1). */
    ESP_ERROR_CHECK(esp_wifi_set_channel(CONFIG_GUARDLIFE_MASTER_ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE));
}

void app_main(void)
{
    wifi_bring_up();
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_recv_cb(recv_cb));

    window_reassembly_init();
    s_rx_queue = xQueueCreate(32, sizeof(rx_item_t)); /* a window is 22 fragments in ~220 ms */
    print_link(false); /* nothing paired yet at boot */

    xTaskCreate(rx_task, "rx_task", 6144, NULL, tskIDLE_PRIORITY + 1, NULL); /* +printf of long window lines */
    xTaskCreate(serial_cmd_task, "serial_cmd_task", 4096, NULL, tskIDLE_PRIORITY + 1, NULL);
}
