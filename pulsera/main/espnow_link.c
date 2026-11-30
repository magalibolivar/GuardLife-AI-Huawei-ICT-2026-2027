/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * See espnow_link.h. Wire format and discovery sequence documented in
 * ESPNOW_PROTOCOL.md.
 */
#include "espnow_link.h"

#include <string.h>

#include "esp_check.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#define ESPNOW_TX_QUEUE_DEPTH 20
#define ESPNOW_SEND_RETRIES 3 /* esp_now_send() can return NO_MEM when its own buffer is full */
#define ESPNOW_RX_QUEUE_DEPTH 10
#define ANNOUNCE_INTERVAL_MS 3000

static const char *TAG = "espnow_link";
static const uint8_t s_broadcast_mac[ESP_NOW_ETH_ALEN] = { 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF };

static QueueHandle_t s_tx_queue = NULL;
static QueueHandle_t s_rx_queue = NULL;

static volatile bool s_master_known = false;
static uint8_t s_master_mac[ESP_NOW_ETH_ALEN];
static volatile bool s_last_active = false; /* mirrors app_main's active flag, for ANNOUNCE */

static void fill_header(gl_espnow_packet_t *pkt, gl_msg_type_t type)
{
    memset(pkt, 0, sizeof(*pkt));
    pkt->magic = GL_ESPNOW_MAGIC;
    pkt->version = GL_ESPNOW_VERSION;
    pkt->type = (uint8_t)type;
}

static void enqueue_tx(const gl_espnow_packet_t *pkt, TickType_t wait)
{
    /* Nowhere to send it yet -- same lossy-telemetry philosophy as
     * telemetry.c: this data matters less than never blocking the caller. */
    if (!s_master_known) {
        return;
    }
    xQueueSend(s_tx_queue, pkt, wait);
}

void espnow_link_send_sample(uint32_t seq, const mpu6050_data_t *data, fall_state_t fall_state)
{
    gl_espnow_packet_t pkt;
    fill_header(&pkt, GL_MSG_SAMPLE);
    pkt.body.sample.seq = seq;
    pkt.body.sample.ax = data->accel_x_g;
    pkt.body.sample.ay = data->accel_y_g;
    pkt.body.sample.az = data->accel_z_g;
    pkt.body.sample.gx = data->gyro_x_dps;
    pkt.body.sample.gy = data->gyro_y_dps;
    pkt.body.sample.gz = data->gyro_z_dps;
    pkt.body.sample.temp = data->temp_c;
    pkt.body.sample.fall_state = (uint8_t)fall_state;
    enqueue_tx(&pkt, 0); /* non-blocking; decimated/full-rate samples are lossy by design */
}

void espnow_link_send_event(const fall_event_t *event)
{
    gl_espnow_packet_t pkt;
    fill_header(&pkt, GL_MSG_EVENT);
    pkt.body.event.event = (uint8_t)event->type;
    pkt.body.event.state_after = (uint8_t)event->state_after;
    pkt.body.event.ts_ms = event->ts_ms;
    pkt.body.event.svm_g = event->svm_g;
    pkt.body.event.peak_impact_svm_g = event->peak_impact_svm_g;
    pkt.body.event.peak_gyro_dps = event->peak_gyro_dps;
    pkt.body.event.tilt_change_deg = event->tilt_change_deg;
    enqueue_tx(&pkt, pdMS_TO_TICKS(20)); /* events are rare and matter, same as telemetry_send_event() */
}

void espnow_link_send_status(bool active)
{
    s_last_active = active;

    gl_espnow_packet_t pkt;
    fill_header(&pkt, GL_MSG_STATUS);
    pkt.body.status.active = active ? 1 : 0;
    enqueue_tx(&pkt, pdMS_TO_TICKS(20));
}

bool espnow_link_send_window_frag(const gl_window_frag_t *frag)
{
    if (!s_master_known || !s_tx_queue) {
        return false;
    }
    gl_espnow_packet_t pkt;
    fill_header(&pkt, GL_MSG_WINDOW_FRAG);
    pkt.body.window_frag = *frag;
    return xQueueSend(s_tx_queue, &pkt, 0) == pdTRUE;
}

bool espnow_link_poll_command(gl_espnow_packet_t *cmd_out)
{
    if (!s_rx_queue) {
        return false;
    }
    return xQueueReceive(s_rx_queue, cmd_out, 0) == pdTRUE;
}

static void recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    /* Checks magic, version, type and that len matches that type's real size (v2). */
    if (info == NULL || !gl_packet_is_valid(data, len)) {
        return; /* not one of ours, or an incompatible version -- ignore */
    }
    const gl_espnow_packet_t *pkt = (const gl_espnow_packet_t *)data;
    if (pkt->type != GL_MSG_CMD) {
        return; /* the slave only expects commands inbound */
    }

    /* First (or re-)sender of a valid command becomes the known master --
     * see ESPNOW_PROTOCOL.md for the accepted lack of auth here. Re-learning
     * on every valid command (not just the first) means a master that got
     * reflashed with a new MAC is picked up without rebooting the pendant. */
    if (!esp_now_is_peer_exist(info->src_addr)) {
        esp_now_peer_info_t peer = { 0 };
        memcpy(peer.peer_addr, info->src_addr, ESP_NOW_ETH_ALEN);
        peer.channel = 0; /* stay on the channel we're already on */
        peer.ifidx = WIFI_IF_STA;
        peer.encrypt = false;
        esp_err_t err = esp_now_add_peer(&peer);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "esp_now_add_peer failed: %s", esp_err_to_name(err));
            return;
        }
    }
    memcpy(s_master_mac, info->src_addr, ESP_NOW_ETH_ALEN);
    s_master_known = true;

    gl_espnow_packet_t copy;
    memset(&copy, 0, sizeof(copy));
    memcpy(&copy, data, (size_t)len); /* v2: only len bytes are on the wire */
    if (xQueueSend(s_rx_queue, &copy, 0) != pdTRUE) {
        ESP_LOGW(TAG, "command queue full, dropped one");
    }
}

static void send_cb(const esp_now_send_info_t *tx_info, esp_now_send_status_t status)
{
    (void)tx_info;
    if (status != ESP_NOW_SEND_SUCCESS) {
        ESP_LOGD(TAG, "esp_now send reported failure");
    }
}

static void link_task(void *arg)
{
    (void)arg;
    gl_espnow_packet_t pkt;
    while (1) {
        if (xQueueReceive(s_tx_queue, &pkt, pdMS_TO_TICKS(ANNOUNCE_INTERVAL_MS)) == pdTRUE) {
            if (!s_master_known) {
                continue; /* master forgotten/never known between enqueue and send; drop */
            }
            /* v2: send only header + this type's body, not the whole union. */
            esp_err_t err = ESP_FAIL;
            for (int attempt = 0; attempt < ESPNOW_SEND_RETRIES; attempt++) {
                err = esp_now_send(s_master_mac, (const uint8_t *)&pkt, gl_packet_size(pkt.type));
                if (err != ESP_ERR_ESPNOW_NO_MEM) {
                    break;
                }
                vTaskDelay(pdMS_TO_TICKS(2)); /* let the driver drain its buffer */
            }
            if (err != ESP_OK) {
                ESP_LOGD(TAG, "esp_now_send to master failed: %s", esp_err_to_name(err));
            }
            continue;
        }

        /* Queue wait timed out: nothing to send. Use the idle moment to
         * (re)announce ourselves if we still don't have a master. */
        if (s_master_known) {
            continue;
        }
        gl_espnow_packet_t announce;
        fill_header(&announce, GL_MSG_ANNOUNCE);
        announce.body.announce.active = s_last_active ? 1 : 0;
        announce.body.announce.debug_mode = 0; /* can only be set by a master we don't have yet */
        esp_err_t err = esp_now_send(s_broadcast_mac, (const uint8_t *)&announce, gl_packet_size(announce.type));
        if (err == ESP_OK) {
            ESP_LOGI(TAG, "no master yet, broadcast ANNOUNCE");
        } else {
            ESP_LOGD(TAG, "broadcast ANNOUNCE failed: %s", esp_err_to_name(err));
        }
    }
}

static esp_err_t wifi_bring_up(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_RETURN_ON_ERROR(nvs_flash_erase(), TAG, "nvs_flash_erase failed");
        err = nvs_flash_init();
    }
    if (err != ESP_OK) {
        return err;
    }

    ESP_RETURN_ON_ERROR(esp_netif_init(), TAG, "esp_netif_init failed");
    ESP_RETURN_ON_ERROR(esp_event_loop_create_default(), TAG, "esp_event_loop_create_default failed");

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_RETURN_ON_ERROR(esp_wifi_init(&cfg), TAG, "esp_wifi_init failed");
    ESP_RETURN_ON_ERROR(esp_wifi_set_mode(WIFI_MODE_STA), TAG, "esp_wifi_set_mode failed");
    ESP_RETURN_ON_ERROR(esp_wifi_start(), TAG, "esp_wifi_start failed");
    /* Station mode, never esp_wifi_connect()'d: no AP association, just the
     * radio up on a fixed channel -- exactly what ESP-NOW needs. */
    ESP_RETURN_ON_ERROR(esp_wifi_set_channel(CONFIG_GUARDLIFE_ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE),
                         TAG, "esp_wifi_set_channel failed");
    return ESP_OK;
}

esp_err_t espnow_link_init(void)
{
    ESP_RETURN_ON_ERROR(wifi_bring_up(), TAG, "wifi_bring_up failed");
    ESP_RETURN_ON_ERROR(esp_now_init(), TAG, "esp_now_init failed");
    ESP_RETURN_ON_ERROR(esp_now_register_send_cb(send_cb), TAG, "esp_now_register_send_cb failed");
    ESP_RETURN_ON_ERROR(esp_now_register_recv_cb(recv_cb), TAG, "esp_now_register_recv_cb failed");

    esp_now_peer_info_t broadcast_peer = { 0 };
    memcpy(broadcast_peer.peer_addr, s_broadcast_mac, ESP_NOW_ETH_ALEN);
    broadcast_peer.channel = CONFIG_GUARDLIFE_ESPNOW_CHANNEL;
    broadcast_peer.ifidx = WIFI_IF_STA;
    broadcast_peer.encrypt = false;
    ESP_RETURN_ON_ERROR(esp_now_add_peer(&broadcast_peer), TAG, "esp_now_add_peer(broadcast) failed");

    s_tx_queue = xQueueCreate(ESPNOW_TX_QUEUE_DEPTH, sizeof(gl_espnow_packet_t));
    s_rx_queue = xQueueCreate(ESPNOW_RX_QUEUE_DEPTH, sizeof(gl_espnow_packet_t));
    if (!s_tx_queue || !s_rx_queue) {
        return ESP_ERR_NO_MEM;
    }

    BaseType_t created = xTaskCreate(link_task, "espnow_link", 4096, NULL, tskIDLE_PRIORITY + 1, NULL);
    return (created == pdPASS) ? ESP_OK : ESP_FAIL;
}
