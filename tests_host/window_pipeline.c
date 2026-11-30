/*
 * Prueba en la PC de la cadena completa de la ventana de señal:
 *   muestras -> fall_detector.c (real) -> window_capture.c (collar)
 *   -> "radio" (paquete de tamaño real, validado con gl_packet_is_valid)
 *   -> window_reassembly.c (Master) -> línea JSON en stdout.
 *
 * Uso: window_pipeline <muestras.f32> [--fail-rate P] [--drop-frag K] [--seed S]
 *   muestras.f32: float32 little-endian, 6 por muestra (ax ay az [g], gx gy gz [°/s]), 100 Hz.
 *   --fail-rate P: probabilidad de que la cola del collar esté llena (se reintenta).
 *   --drop-frag K: la radio pierde el fragmento K de cada ventana.
 * Imprime también "EV <evento> <índice de muestra>" por cada evento del detector.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "espnow_protocol.h"
#include "fall_detector.h"
#include "window_capture.h"
#include "window_reassembly.h"

static double s_fail_rate = 0.0;
static int s_drop_frag = -1;
static uint32_t s_now_ms = 0;

static bool fake_send(const gl_window_frag_t *frag)
{
    if (s_fail_rate > 0 && (double)rand() / RAND_MAX < s_fail_rate) {
        return false; /* cola llena: el collar reintenta en el próximo ciclo */
    }
    /* Arma el paquete como lo haría espnow_link.c y lo "manda" con su tamaño real. */
    gl_espnow_packet_t pkt;
    memset(&pkt, 0, sizeof(pkt));
    pkt.magic = GL_ESPNOW_MAGIC;
    pkt.version = GL_ESPNOW_VERSION;
    pkt.type = GL_MSG_WINDOW_FRAG;
    pkt.body.window_frag = *frag;
    uint8_t air[250];
    size_t len = gl_packet_size(pkt.type);
    memcpy(air, &pkt, len);

    int index = frag->first_sample / GL_WINDOW_SAMPLES_PER_FRAG;
    if (index == s_drop_frag) {
        return true; /* salió del collar pero se perdió en el aire */
    }
    /* Lado Master: valida y rearma. */
    if (!gl_packet_is_valid(air, (int)len)) {
        fprintf(stderr, "paquete inválido\n");
        exit(2);
    }
    gl_espnow_packet_t rx;
    memcpy(&rx, air, len);
    window_reassembly_add(&rx.body.window_frag, s_now_ms, stdout);
    return true;
}

static const char *EV[] = { "free_fall_suspected", "impact_detected", "false_alarm_freefall_timeout",
                            "false_alarm_not_still", "fall_confirmed" };

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr, "uso: %s muestras.f32 [--fail-rate P] [--drop-frag K] [--seed S]\n", argv[0]);
        return 1;
    }
    unsigned seed = 1;
    for (int i = 2; i + 1 < argc; i += 2) {
        if (!strcmp(argv[i], "--fail-rate")) s_fail_rate = atof(argv[i + 1]);
        else if (!strcmp(argv[i], "--drop-frag")) s_drop_frag = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--seed")) seed = (unsigned)atoi(argv[i + 1]);
    }
    srand(seed);

    FILE *f = fopen(argv[1], "rb");
    if (!f) {
        perror("muestras");
        return 1;
    }
    fall_detector_init(NULL);
    window_capture_init(fake_send);
    window_reassembly_init();

    float row[6];
    uint32_t i = 0;
    while (fread(row, sizeof(float), 6, f) == 6) {
        mpu6050_data_t d = { row[0], row[1], row[2], row[3], row[4], row[5], 25.0f };
        s_now_ms = i * 10;
        /* Mismo orden que el loop principal de hello_world_main.c */
        window_capture_push(&d);
        fall_event_t ev;
        if (fall_detector_update(&d, s_now_ms, &ev)) {
            printf("EV %s %u\n", EV[ev.type], (unsigned)i);
            window_capture_on_event(&ev);
        }
        window_capture_service();
        window_reassembly_tick(s_now_ms, stdout);
        i++;
    }
    /* Deja terminar de mandar lo pendiente (sin muestras nuevas) */
    for (int k = 0; k < 200 && window_capture_busy(); k++) {
        s_now_ms += 10;
        window_capture_service();
        window_reassembly_tick(s_now_ms, stdout);
    }
    window_reassembly_tick(s_now_ms + 10 * WINDOW_REASSEMBLY_TIMEOUT_MS, stdout);
    fclose(f);
    return 0;
}
