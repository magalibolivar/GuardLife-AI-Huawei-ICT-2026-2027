/*
 * Prueba en la PC de window_capture_copy_last(): la ventana que recibe la IA del collar
 * tiene que ser exactamente la que se manda al Master.
 *
 * gcc -std=c11 -Wall -Wextra -Werror -Itests_host/stubs -Ipulsera/main \
 *     tests_host/test_edge_ai_capture.c pulsera/main/window_capture.c pulsera/main/edge_ai.c -lm \
 *     -o test_edge_ai_capture && ./test_edge_ai_capture
 */
#include <stdio.h>
#include <string.h>

#include "edge_ai.h"
#include "window_capture.h"

static int s_fails;
#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            printf("FALLA línea %d: %s\n", __LINE__, #c);           \
            s_fails++;                                              \
        }                                                           \
    } while (0)

static gl_window_frag_t s_sent[64];
static int s_n_sent;

static bool fake_send(const gl_window_frag_t *f)
{
    if (s_n_sent < 64) {
        s_sent[s_n_sent++] = *f;
    }
    return true;
}

static void push(uint32_t i)
{
    /* señal distinta en cada muestra para poder comparar posiciones */
    mpu6050_data_t d = { 0 };
    d.accel_x_g = (float)(i % 50) / 100.0f;
    d.accel_y_g = 0.1f;
    d.accel_z_g = 1.0f;
    d.gyro_x_dps = (float)(i % 37);
    window_capture_push(&d);
}

static void event(fall_event_type_t t, uint32_t ts)
{
    fall_event_t ev = { 0 };
    ev.type = t;
    ev.ts_ms = ts;
    window_capture_on_event(&ev);
}

static int16_t s_copy[GL_WINDOW_TOTAL_SAMPLES][6];

int main(void)
{
    /* 1. sin ventana resuelta no hay nada que copiar */
    window_capture_init(fake_send);
    uint16_t n = 0, pre = 0;
    uint32_t ts = 0;
    CHECK(!window_capture_copy_last(s_copy, &n, &pre, &ts));

    /* 2. impacto en la muestra 300, resolución 250 muestras después */
    for (uint32_t i = 0; i <= 300; i++) {
        push(i);
    }
    event(FALL_EVENT_IMPACT_DETECTED, 3000);
    for (uint32_t i = 301; i < 550; i++) {
        push(i);
    }
    event(FALL_EVENT_FALSE_ALARM_NOT_STILL, 5500);
    CHECK(window_capture_copy_last(s_copy, &n, &pre, &ts));
    CHECK(n == GL_WINDOW_TOTAL_SAMPLES);
    CHECK(pre == GL_WINDOW_PRE_SAMPLES);
    CHECK(ts == 3000);

    /* 3. lo copiado es lo mismo que sale por radio */
    while (window_capture_busy()) {
        window_capture_service();
    }
    int same = 1;
    for (int f = 0; f < s_n_sent; f++) {
        for (int i = 0; i < s_sent[f].sample_count; i++) {
            if (memcmp(s_sent[f].samples[i], s_copy[s_sent[f].first_sample + i], 12) != 0) {
                same = 0;
            }
        }
    }
    CHECK(s_n_sent == (int)GL_WINDOW_FRAG_COUNT);
    CHECK(same);

    /* 4. la red corre sobre la copia y da una probabilidad válida */
    edge_ai_result_t r;
    CHECK(edge_ai_classify((const int16_t(*)[6])s_copy, n, pre, 4096.0f, 65.5f, &r));
    CHECK(r.probability >= 0.0f && r.probability <= 1.0f);
    CHECK(!edge_ai_classify((const int16_t(*)[6])s_copy, 0, 0, 4096.0f, 65.5f, &r));
    CHECK(!edge_ai_classify((const int16_t(*)[6])s_copy, n, n, 4096.0f, 65.5f, &r));

    /* 5. si el anillo ya pisó la ventana, no se copia basura */
    for (uint32_t i = 550; i < 550 + WINDOW_CAPTURE_RING_SAMPLES; i++) {
        push(i);
    }
    CHECK(!window_capture_copy_last(s_copy, &n, &pre, &ts));

    /* 6. al re-armar (init) se olvida la última ventana */
    window_capture_init(fake_send);
    CHECK(!window_capture_copy_last(s_copy, &n, &pre, &ts));

    printf(s_fails ? "FALLA (%d)\n" : "OK: copia de la ventana para la IA del collar (%d fallas)\n", s_fails);
    return s_fails ? 1 : 0;
}
