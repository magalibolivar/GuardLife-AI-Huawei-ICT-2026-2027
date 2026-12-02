# Pruebas en la PC (sin hardware)

Compilan con `gcc` el código C real del collar y del Master, y lo prueban con
datos de FallAllD. No necesitan ESP-IDF: `stubs/` reemplaza los dos headers de
ESP-IDF que hacen falta (`esp_err.h` y `sdkconfig.h`, este último con los
defaults de `pulsera/main/Kconfig.projbuild`).

## Ventana de señal (protocolo ESP-NOW v2)

`window_pipeline.c` encadena `fall_detector.c` → `window_capture.c` (collar) →
paquete de tamaño real validado con `gl_packet_is_valid` → `window_reassembly.c`
(Master) → línea JSON. `test_window_pipeline.py` lo corre sobre ensayos de
FallAllD y verifica:

1. que la máquina de estados en C y su copia en Python (`modelo/state_machine.py`)
   confirmen lo mismo (si no, la evaluación del modelo no vale para el firmware);
2. que cada impacto resuelto produzca exactamente una ventana;
3. que la ventana decodificada sea la señal original alrededor del impacto;
4. que la ventana llegue igual aunque la cola del collar esté llena (reintentos);
5. que el Master avise `window_incomplete` si se pierde un fragmento.

```
pip install numpy
python tests_host/test_window_pipeline.py dataset/convertido/fallalld_neck_full_100hz.npz
```

Último resultado (2.292 ensayos): la máquina en C y la copia en Python coinciden
en los 2.292; las 1.729 ventanas llegan correctas (diferencia máxima de 1 cuenta
por redondeo); los reintentos y el aviso por fragmento perdido funcionan.

Correr esto cada vez que se toque `fall_detector.c`, `espnow_protocol.h`,
`window_capture.c` o `window_reassembly.c`.

## SOS (botón largo)

`test_sos.c` prueba `button_logic.c` (pulsación corta vs mantener 3 s, rebote,
glitch de 30 ms) y `sos.c` (3 envíos con el mismo `ts_ms`, queda trabado hasta
el reset, el reset corta las repeticiones, cruce del contador de ms).

```
gcc -std=c11 -Wall -Wextra -Werror -Itests_host/stubs -Ipulsera/main \
    tests_host/test_sos.c pulsera/main/button_logic.c pulsera/main/sos.c -o test_sos
./test_sos
```

Correr esto cada vez que se toque `button_logic.c`, `sos.c` o `power_button.c`.

## IA en el collar (edge_ai.c)

`test_edge_ai.py` compila `pulsera/main/edge_ai.c` (la red de MindSpore portada a C) y la
compara con la red de la nube (`nube/guardlife_ai/cnn.py`) sobre las mismas ventanas, pasadas
a cuentas int16 como las guarda el collar. Sin argumentos usa 12 ventanas guardadas en
`edge_ai_vectors.dat` (6 caídas, 6 no caídas); con el dataset, las 1.732 de FallAllD.

```
python tests_host/test_edge_ai.py
python tests_host/test_edge_ai.py dataset/convertido/fallalld_neck_full_100hz.npz
```

Último resultado: 1.734 ventanas (las de FallAllD más 2 recortadas), diferencia máxima de
probabilidad 4,2·10⁻⁷, 0 decisiones distintas, 173.328 multiplicaciones por ventana.

`test_edge_ai_capture.c` prueba que la ventana que recibe la IA del collar
(`window_capture_copy_last`) sea exactamente la que sale por radio, y que no se use una
ventana ya pisada en el anillo:

```
gcc -std=c11 -Wall -Wextra -Werror -Itests_host/stubs -Ipulsera/main \
    tests_host/test_edge_ai_capture.c pulsera/main/window_capture.c pulsera/main/edge_ai.c -lm \
    -o test_edge_ai_capture
./test_edge_ai_capture
```

Correr las dos cada vez que se toque `edge_ai.c`, `window_capture.c` o se reentrene la red
(después de `nube/entrenamiento/export_cnn_c.py`).
