/*
 * SPDX-License-Identifier: CC0-1.0
 *
 * On-board BOOT button (GPIO9): short press = wear toggle, hold 3 s = SOS.
 * Polled from the main loop rather than an ISR -- at ~10ms/poll a software
 * debounce is simple and plenty responsive for a manual button press.
 */
#include "power_button.h"

#include "driver/gpio.h"

#define BUTTON_GPIO GPIO_NUM_9

static button_logic_t s_logic;

esp_err_t power_button_init(void)
{
    button_logic_init(&s_logic);
    gpio_config_t cfg = {
        .pin_bit_mask = 1ULL << BUTTON_GPIO,
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    return gpio_config(&cfg);
}

button_event_t power_button_poll(uint32_t now_ms)
{
    bool raw_pressed = (gpio_get_level(BUTTON_GPIO) == 0);
    return button_logic_update(&s_logic, raw_pressed, now_ms);
}
