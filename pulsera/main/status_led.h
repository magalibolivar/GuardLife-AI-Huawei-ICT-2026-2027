/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Blinks the ESP32-C3's on-board LED (plain GPIO, not addressable) to
 * show at a glance which mode the app is in. Pin assignment documented
 * in PINOUT.md.
 */
#pragma once

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    STATUS_LED_MODE_AWAKE = 0,   /* MPU-6050 responding normally: slow blink (~0.8 s) */
    STATUS_LED_MODE_RECOVERING,  /* MPU-6050 was asleep/unresponsive, re-waking it: medium blink (~0.1 s) */
    STATUS_LED_MODE_FALL_ALERT,  /* Fall confirmed, latched until reset: fast strobe (~0.05 s) */
    STATUS_LED_MODE_STANDBY,     /* Detection paused via power_button (not worn): very slow blink (~3 s) */
} status_led_mode_t;

/**
 * @brief Configure the LED GPIO and start the background blink task.
 */
esp_err_t status_led_init(void);

/**
 * @brief Change the blink pattern. Safe to call from any task.
 */
void status_led_set_mode(status_led_mode_t mode);

#ifdef __cplusplus
}
#endif
