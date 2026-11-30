/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * Minimal MPU-6050 driver over the ESP-IDF I2C master API.
 * Pin assignment documented in PINOUT.md.
 */
#pragma once

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    float accel_x_g;
    float accel_y_g;
    float accel_z_g;
    float gyro_x_dps;
    float gyro_y_dps;
    float gyro_z_dps;
    float temp_c;
} mpu6050_data_t;

/**
 * @brief Configure the I2C bus, the AD0 address-select pin, the INT pin,
 *        and wake the MPU-6050 up out of its power-on sleep state.
 */
esp_err_t mpu6050_init(void);

/**
 * @brief Read accelerometer, gyroscope and temperature and convert them
 *        to human-readable units (g, degrees/second, Celsius).
 */
esp_err_t mpu6050_read(mpu6050_data_t *out);

/**
 * @brief Current level of the MPU-6050 INT pin (0 or 1).
 *        Not wired to an interrupt handler yet; useful groundwork for the
 *        upcoming deep-sleep wake-on-motion work.
 */
int mpu6050_int_pin_level(void);

/**
 * @brief Put the sensor into its low-power sleep mode. Call when the wearer
 *        has toggled detection off (see power_button.h) -- the ESP32 itself
 *        stays fully awake, this only reduces the sensor's own draw.
 */
esp_err_t mpu6050_sleep(void);

/**
 * @brief Wake the sensor back up and re-apply its configuration. Call when
 *        toggling detection back on after mpu6050_sleep().
 */
esp_err_t mpu6050_wake(void);

#ifdef __cplusplus
}
#endif
