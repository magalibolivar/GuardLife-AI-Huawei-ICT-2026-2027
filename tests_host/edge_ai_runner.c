/*
 * Corre edge_ai.c (la red del collar) en la PC sobre ventanas guardadas.
 *
 * Uso: edge_ai_runner <ventanas.dat>
 *   ventanas.dat: "GLW1", uint32 cantidad, y por ventana: uint16 n, uint16 pre,
 *   float32 accel_lsb_per_g, float32 gyro_lsb_per_dps, n x 6 int16 (little-endian).
 * Imprime una línea por ventana: "<índice> <logit> <probabilidad> <0|1>".
 * Al final: "MACS <multiplicaciones-sumas por ventana>".
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "edge_ai.h"

static int16_t s_win[4096][6];

int main(int argc, char **argv)
{
    if (argc != 2) {
        fprintf(stderr, "uso: %s ventanas.dat\n", argv[0]);
        return 2;
    }
    FILE *f = fopen(argv[1], "rb");
    if (f == NULL) {
        perror(argv[1]);
        return 2;
    }
    char magic[4];
    uint32_t count;
    if (fread(magic, 1, 4, f) != 4 || memcmp(magic, "GLW1", 4) != 0 || fread(&count, 4, 1, f) != 1) {
        fprintf(stderr, "formato inválido\n");
        return 2;
    }
    for (uint32_t i = 0; i < count; i++) {
        uint16_t n, pre;
        float a_lsb, g_lsb;
        if (fread(&n, 2, 1, f) != 1 || fread(&pre, 2, 1, f) != 1 || fread(&a_lsb, 4, 1, f) != 1 ||
            fread(&g_lsb, 4, 1, f) != 1 || n > 4096 || fread(s_win, 12, n, f) != n) {
            fprintf(stderr, "ventana %u truncada\n", i);
            return 2;
        }
        edge_ai_result_t r;
        if (!edge_ai_classify((const int16_t(*)[6])s_win, n, pre, a_lsb, g_lsb, &r)) {
            printf("%u ERROR\n", i);
            continue;
        }
        printf("%u %.7g %.7g %d\n", i, r.logit, r.probability, r.fall ? 1 : 0);
    }
    printf("MACS %u\n", edge_ai_macs());
    fclose(f);
    return 0;
}
