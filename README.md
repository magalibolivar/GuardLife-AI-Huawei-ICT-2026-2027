# GuardLife AI — Huawei ICT Competition 2026-2027

Collar detector de caídas (ESP32-C3 + MPU-6050) con Master ESP-NOW y verificación por IA en Huawei Cloud.
Innovation Competition, track de IA, región Latinoamérica.

## Estructura

| Carpeta | Qué hay |
|---|---|
| `pulsera/` | Firmware del collar: máquina de estados de caída, **IA en el collar** (la red de MindSpore en C, `edge_ai.c`), ventana de impacto por ESP-NOW, botón SOS (3 s) |
| `master/` | Firmware del Master (gateway ESP-NOW ↔ USB/nube) |
| `webapp/` | Visualizador por Web Serial y grabador de sesiones etiquetadas |
| `dataset/` | Conversores de FallAllD y de tomas propias (los datos no se suben) |
| `modelo/` | Entrenamiento y evaluación LOSO (árboles), resultados |
| `nube/` | Política de decisión, alertas, escalamiento, agente con MCP, FunctionGraph, ModelArts (MindSpore) |
| `tests_host/` | Tests del firmware en la PC |

Detalle de la nube y la política de alertas en `nube/README.md`; del modelo, en `modelo/README.md`.

## Resultados (FallAllD, sensor de cuello, LOSO por persona)

| Variante | Recall | Precisión | Falsas alarmas | F1 |
|---|---|---|---|---|
| Collar solo | 59,2 % | 98,0 % | 9 | 0,74 |
| Collar o red de MindSpore (lo que decide el collar solo, sin Internet) | 82,3 % | 95,9 % | 26 | 0,89 |
| Collar o promedio árboles + red (nube) | 83,5 % | 95,3 % | 30 | 0,89 |

## Tests

```
python tests_host/test_edge_ai.py
cd nube && python tests/test_nube.py && python tests/test_politica.py && python tests/test_escalation.py && python tests/test_agente.py && python tests/test_red.py
```

## Equipo

Matías Montiel, María Florencia Rossi, Magali Bolivar — UAI.
