idf_component_register(SRCS "hello_world_main.c" "mpu6050.c" "status_led.c"
                             "fall_detector.c" "telemetry.c" "power_button.c"
                             "espnow_link.c" "window_capture.c" "button_logic.c" "sos.c"
                             "edge_ai.c" "edge_ai_task.c"
                       PRIV_REQUIRES esp_driver_i2c esp_driver_gpio esp_timer
                                     esp_wifi esp_event esp_netif nvs_flash
                       INCLUDE_DIRS "")
