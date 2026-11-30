idf_component_register(SRCS "main.c" "window_reassembly.c"
                       PRIV_REQUIRES esp_wifi esp_event esp_netif nvs_flash esp_timer
                       INCLUDE_DIRS ".")
