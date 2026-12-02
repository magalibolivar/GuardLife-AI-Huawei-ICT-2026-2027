# GuardLife AI en Huawei Cloud

Todo lo que corre fuera del collar y del Master: el modelo, la decisión, el
puente a la nube y el despliegue en IoTDA, FunctionGraph y ModelArts.

```
Collar --ESP-NOW--> Master --USB--> puente/serial_bridge.py --MQTT/TLS--> IoTDA
                                                                         |
                                            regla de reenvío (mensaje de dispositivo)
                                                                         v
                         Telegram <-- FunctionGraph (functiongraph/index.py) --> ModelArts (modelarts/)
                            ^  |                 |
              cuidadores ---+  +-- agente --> LLM de MaaS (deepseek-v3.2)
                                     |
                                historial + incidentes <-- servidor MCP (mcp_server/) <-- Nexent u otro cliente MCP
```

Por cada impacto, el collar manda una ventana de señal de 4 s (protocolo ESP-NOW v2,
ver `pulsera/ESPNOW_PROTOCOL.md`).

**Quién decide** (`guardlife_ai/policy.py` y `alerts.py`): lo que confirma el collar no se
silencia; la IA suma las caídas que el collar deja pasar.

| Collar | IA | Qué pasa |
| --- | --- | --- |
| Confirmó la caída | — | Alerta **al instante** (evento `fall_confirmed`), sin esperar a la IA |
| Confirmó la caída | Probabilidad ≥ 0,5 | La misma alerta recibe la nota «la IA coincide» |
| Confirmó la caída | Probabilidad < 0,5 | Nota «la IA la ve dudosa»; la alerta sigue abierta |
| Confirmó la caída | No responde | Nota «la IA no pudo analizarla» |
| La descartó, pero **la IA del collar** ve una caída | — | Alerta **al instante** desde el collar (evento `ai_fall`), sin esperar a la nube ni a Internet |
| La descartó y avisó su IA | Lo que diga la nube | La misma alerta recibe la nota de la IA de la nube; aunque la vea dudosa, no se apaga |
| La descartó | Probabilidad ≥ 0,5 | Alerta propia de la IA («la detectó la IA») |
| La descartó | Probabilidad < 0,5 o no responde | Sin alerta; queda registrado |
| SOS (botón) | — | Siempre alerta |

**IA en el collar** (`pulsera/main/edge_ai.c`): la misma red de MindSpore corre dentro del
ESP32-C3 (2.729 parámetros, 11 KB de flash, 173.328 multiplicaciones por ventana, en una tarea de
baja prioridad para no frenar el muestreo). Revisa cada impacto que las reglas descartan; si ve
una caída, el collar se traba en alerta y manda `ai_fall`. Da la misma probabilidad que la red
de la nube (diferencia máxima 4·10⁻⁷ en las 1.732 ventanas de FallAllD, `tests_host/test_edge_ai.py`).
En el collar decide la red sola, así que su resultado es la fila «Collar o red» de la tabla de
abajo (82,3 % de recall, 26 falsas alarmas), **también sin Internet**. La nube usa el promedio
de los dos modelos. El tiempo real en el ESP32-C3 sale en la línea `edge_ai` del USB
(`elapsed_ms`); falta medirlo en el collar.

Sin Internet en la casa, el collar detecta igual y su LED queda en alerta, pero el aviso no
puede salir: el puente lo deja pendiente, lo reintenta cada 30 s y, al volver la conexión,
lo manda aclarando a qué hora ocurrió (el escalamiento arranca desde ahí). Si la PC del
puente está apagada, no sale nada de la casa: hoy el collar no tiene alarma sonora.

## Qué hay acá

| Carpeta | Qué es |
| --- | --- |
| `guardlife_ai/` | El paquete: variables de la ventana, modelo (`model.json`), política, aviso por Telegram, escalamiento, historial, herramientas y agente. Solo necesita numpy. |
| `entrenamiento/train_model.py` | Entrena los árboles, valida dejando una persona afuera por vez y exporta `model.json`. |
| `entrenamiento/train_cnn_mindspore.py` | Entrena la red 1D con MindSpore (en la PC o en ModelArts) y exporta `cnn.json` y `cnn.mindir`. |
| `functiongraph/index.py` | La función que dispara IoTDA. |
| `modelarts/` | `customize_service.py` y `config.json` para publicar el modelo como servicio en tiempo real. |
| `puente/serial_bridge.py` | Lee el Master por USB y publica en IoTDA, o decide localmente (`--local`). En local también atiende Telegram (botones y agente). |
| `mcp_server/server.py` | Servidor MCP con las herramientas del agente (stdio o HTTP). |
| `tests/` | `test_nube.py` (de punta a punta), `test_politica.py` (quién decide), `test_escalation.py` (SOS, escalamiento, flujo de alertas, sin Internet), `test_agente.py` (agente y MCP), `test_red.py` (red de MindSpore). Ninguna necesita cuenta de Huawei Cloud. |
| `make_packages.py` | Arma `dist/functiongraph.zip`, `dist/modelarts/model/` y `dist/modelarts_entrenamiento/`. |

## Modelo

Dos modelos sobre la misma ventana; por defecto la IA es el **promedio** de los dos
(`GUARDLIFE_MODEL=arboles|red|promedio` elige otro). Con la política del sistema (alerta si
el collar confirma **o** si la IA ve una caída):

| Variante | Caídas detectadas | Recall | Falsas alarmas | Precisión | F1 |
| --- | --- | --- | --- | --- | --- |
| Collar solo | 434 de 733 | 59,2 % | 9 | 98,0 % | 0,738 |
| Collar o árboles | 609 | 83,1 % | 39 | 94,0 % | 0,882 |
| Collar o red (MindSpore) | 603 | 82,3 % | 26 | 95,9 % | 0,885 |
| **Collar o promedio (por defecto)** | **612** | **83,5 %** | **30** | **95,3 %** | **0,890** |

Lo que mejora es la **detección**: 178 caídas más de las 733. Las falsas alarmas **suben**
de 9 a 30 en 1.559 actividades cotidianas (de 0,6 % a 1,9 % de las tomas). Entre los
modelos, la red es la que menos falsas alarmas suma.

Datos: todas las tomas de FallAllD con el sensor del cuello que traen acelerómetro y
giroscopio (2.292 tomas: 733 caídas y 1.559 actividades cotidianas, de 14 de las 15
personas del dataset), con el giroscopio recortado a ±500 °/s como el del collar. Caídas
simuladas por voluntarios adultos en laboratorio: **no** son pruebas con nuestro collar ni
con adultos mayores en uso real. Cada persona se evalúa con modelos que no la vieron al
entrenar; una toma cuenta como detectada si da alguna alerta. Las diferencias entre modelos
son de pocas tomas y la red varía entre corridas (recall sola: 82,0 % y 82,7 % en dos
corridas). Detalle en `modelo/results_cnn.json`.

- **Las dos entradas no dependen de cómo esté montado el sensor**: los árboles usan módulos y
  ángulos; la red, cuatro canales (módulo de la aceleración, módulo del giro, ángulo y
  componente respecto del reposo previo). Rotar la ventana no cambia el resultado (está en las
  pruebas). Por eso lo aprendido con el sensor de FallAllD sirve para el collar.
- **Sin dependencias pesadas en la nube**: `model.json` (árboles) y `cnn.json` (pesos de la red)
  se evalúan con numpy (`predictor.py`, `cnn.py`). Al entrenar se verifica que den lo mismo que
  scikit-learn y que MindSpore (diferencia < 1e-6). `modelarts/cnn.mindir` es la red exportada
  por MindSpore, para servirla con su motor si hace falta.
- Son datos de otro sensor, con caídas simuladas por gente joven. Hay que reentrenar sumando
  tomas propias (ver `dataset/README.md`).

Reentrenar los árboles (desde la raíz del repo):

```
pip install -r nube/requirements-dev.txt
python nube/entrenamiento/train_model.py dataset/convertido/fallalld_neck_full_100hz.npz \
    --state-machine modelo [--propio dataset/convertido/propio_100hz.npz]
```

Reentrenar la red con MindSpore (en la PC, Python 3.9 a 3.11, unos 15 min en CPU con la validación):

```
pip install mindspore "numpy<2" scikit-learn
python nube/entrenamiento/train_cnn_mindspore.py --data_url dataset/convertido --train_url salida/
# copiar salida/cnn.json a nube/guardlife_ai/ y salida/cnn.mindir a nube/modelarts/
python nube/entrenamiento/export_cnn_c.py      # y los pesos al collar (pulsera/main/edge_ai_weights.h)
python tests_host/test_edge_ai.py dataset/convertido/fallalld_neck_full_100hz.npz
```

O como **trabajo de entrenamiento en ModelArts** (así el entrenamiento también corre en Huawei Cloud):

1. `python nube/make_packages.py` arma `nube/dist/modelarts_entrenamiento/`: subir esa carpeta a
   OBS como código.
2. Subir a otra carpeta de OBS `fallalld_neck_full_100hz.npz` (y `propio_100hz.npz` si hay).
3. Crear el trabajo: algoritmo personalizado con **imagen predefinida de MindSpore** (CPU),
   archivo de arranque `entrenamiento/train_cnn_mindspore.py`, entrada `data_url` = la carpeta de
   los datos, salida `train_url` = una carpeta para el resultado. Ahí quedan `cnn.json`,
   `cnn.mindir` y `report_cnn.json` con la validación.
4. Bajar `cnn.json` a `nube/guardlife_ai/` y volver a armar los paquetes.

El script usa APIs de MindSpore 2.x. Si la imagen no trae scikit-learn, se saltea la
comparación con los árboles y la red se entrena igual.

## 1. Probar sin nube (para la demo, hoy)

Con el Master conectado por USB:

```
pip install -r nube/puente/requirements.txt
python nube/puente/serial_bridge.py --port COM5 --local
```

Cada vez que el collar detecta un impacto, imprime la decisión. Si además definís
`TELEGRAM_BOT_TOKEN` y los contactos (ver "SOS y escalamiento"), la alerta llega al celular.
Ojo: el puerto serie lo usa el puente **o** la webapp, no los dos a la vez.

## SOS y escalamiento

**SOS:** mantener apretado el botón del collar 3 s. Es alerta siempre (no pasa por el
modelo), funciona aunque la detección esté en pausa y el LED queda en alerta hasta que se
resetea. El collar lo manda 3 veces con el mismo `ts_ms`; el puente y FunctionGraph cuentan uno.

**Escalamiento** (`guardlife_ai/escalation.py`): cada alerta (caída, caída sin verificar o SOS)
abre un incidente.

1. Aviso al primer contacto con dos botones: **Lo atiendo** y **Resuelto**.
2. Si nadie toca "Lo atiendo" en `ESCALATE_AFTER_S` (120 s), aviso al siguiente, y así.
3. Si el último tampoco responde: "nadie confirmó" a todos.
4. "Lo atiendo" frena el escalamiento y avisa a los demás quién va. "Resuelto" cierra el
   incidente y, en el puente, le manda `{"cmd":"reset_alert"}` al Master (apaga la alerta
   del collar).

Solo cuentan los botones que vienen de los chats de la lista.

```
# PowerShell
$env:TELEGRAM_BOT_TOKEN="123:ABC"
$env:GUARDLIFE_CONTACTS='[{"name":"Hija","chat_id":"111"},{"name":"Vecino","chat_id":"222"}]'
python nube/puente/serial_bridge.py --port COM5 --local --escalate-after 60 --state incidentes.json
```

En modo `--local` el puente lee los botones con `getUpdates` (no tiene que haber webhook
configurado en el bot). Con `--iotda` y la nube andando, el escalamiento lo hace FunctionGraph.

## Agente para cuidadores y servidor MCP

Los contactos le escriben al mismo bot de Telegram que manda las alertas («¿cómo estuvo esta
semana?», «¿por qué sonó ayer?», «pausá la detección que se va a bañar») y contesta un agente
con un modelo de lenguaje de Huawei Cloud (ModelArts Studio / MaaS, API compatible con OpenAI).

- **Historial** (`guardlife_ai/history.py`): cada evento del collar, SOS, cambio de estado,
  corte de enlace y decisión del modelo. Sin la señal cruda.
- **Herramientas** (`guardlife_ai/tools.py`): `listar_nodos`, `eventos_recientes`,
  `detalle_evento`, `incidentes`, `reporte_incidente`, `resumen`, `reconocer_alerta`,
  `cerrar_alerta`, `pausar_nodo`, `activar_nodo`. Los números y horarios los calculan ellas;
  el modelo de lenguaje solo redacta.
- **Agente** (`guardlife_ai/agent.py`): usa esas herramientas. Lo que impone el código, no solo
  el prompt:
  - el agente nunca decide si se manda una alerta (ese camino no pasa por él);
  - quien atiende o cierra una alerta es siempre el contacto que escribe;
  - pausar la detección exige que el cuidador confirme en un mensaje aparte;
  - solo contesta a los chats de la lista de contactos.
- **Sin LLM** andan `/estado`, `/alertas` y `/resumen` (para la demo o si no hay créditos).
- **Servidor MCP** (`mcp_server/server.py`): las mismas 10 herramientas para Nexent, la
  plataforma de agentes de Huawei Cloud o cualquier cliente MCP. Lee el historial y los
  incidentes del puente; los pedidos al collar quedan en una cola que el puente le manda al
  Master.

En la PC, con el Master conectado:

```
# PowerShell
$env:TELEGRAM_BOT_TOKEN="123:ABC"
$env:GUARDLIFE_CONTACTS='[{"name":"Hija","chat_id":"111"},{"name":"Vecino","chat_id":"222"}]'
$env:MAAS_API_KEY="<API key de MaaS>"          # opcional: sin esto solo andan los comandos
$env:GUARDLIFE_PERSONA="mi mamá, Ana"
python nube/puente/serial_bridge.py --port COM5 --local --state incidentes.json `
    --history historial.jsonl --commands comandos.json
```

Servidor MCP (otra consola, mismas variables):

```
pip install -r nube/mcp_server/requirements.txt
$env:GUARDLIFE_HISTORY="historial.jsonl"; $env:GUARDLIFE_STATE="incidentes.json"; $env:GUARDLIFE_COMMANDS="comandos.json"
python nube/mcp_server/server.py --http --port 8765     # http://127.0.0.1:8765/mcp
```

LLM: `MAAS_BASE_URL` (por defecto `https://api-ap-southeast-1.modelarts-maas.com/openai/v1`,
CN-Hong Kong) y `MAAS_MODEL` (por defecto `deepseek-v3.2`). La API key se crea en la consola de
MaaS y hay que activar el modelo en "servicios predefinidos". Cualquier endpoint compatible con
OpenAI y con *function calling* sirve.

## 2. IoTDA

1. En la consola de IoTDA: crear un **producto** con protocolo MQTT.
2. Registrar un **dispositivo** (por ejemplo `guardlife-master-001`) con autenticación por
   secreto. Guardar el device ID y el secreto.
3. En la página de la instancia, copiar la dirección de acceso **MQTTS** (puerto 8883) y bajar
   el certificado CA.
4. Correr el puente:

```
python nube/puente/serial_bridge.py --port COM5 --iotda \
    --host <dirección MQTTS> --device-id <device ID> --secret <secreto> --ca <certificado.pem>
```

El puente publica cada mensaje del Master en `$oc/devices/{device_id}/sys/messages/up`, en el
formato de sistema de IoTDA: `{"name": "window", "content": {...}}`. Si se corta la conexión y
el collar confirma una caída, avisa igual desde la PC.

## 3. FunctionGraph

1. `python nube/make_packages.py` → `nube/dist/functiongraph.zip`.
2. Crear una función Python 3, subir el zip y poner como handler `index.handler`.
3. Necesita **numpy**: si el runtime no lo trae, agregalo como dependencia de la función.
4. Variables de entorno: `TELEGRAM_BOT_TOKEN`, `GUARDLIFE_CONTACTS` (o `TELEGRAM_CHAT_ID` para
   uno solo), `ESCALATE_AFTER_S`, `OBS_BUCKET` + `OBS_SERVER` (estado de los incidentes) y,
   si se usa ModelArts, `MODELARTS_URL` (ver el paso 4).
5. En IoTDA, crear una **regla de reenvío**: fuente "mensaje de dispositivo reportado",
   destino esta función. También se puede crear un disparador IoTDA desde FunctionGraph.
6. **Disparador de temporizador** cada 1 minuto: escala las alertas que nadie atendió.
   Para el agente: `MAAS_API_KEY`, `GUARDLIFE_PERSONA` y tiempo de espera de la función en 30 s
   (el LLM puede tardar). El historial va a OBS (`OBS_HISTORY_PREFIX`, por defecto
   `guardlife/history`).
7. **Disparador APIG** (POST, sin autenticación de APIG) para los botones de Telegram, y
   apuntar el bot ahí con un secreto:
   `https://api.telegram.org/bot<token>/setWebhook?url=<URL de APIG>&secret_token=<secreto>`
   y en la función `TELEGRAM_WEBHOOK_SECRET=<secreto>`. Sin el secreto correcto responde 403.
8. Darle a la agencia de la función permiso de lectura/escritura en el bucket de OBS. El
   estado se guarda en `OBS_KEY` (por defecto `guardlife/incidents.json`). Necesita el paquete
   `esdk-obs-python` como dependencia. Sin `OBS_BUCKET` usa `/tmp`, que solo sirve para probar:
   cada instancia tiene el suyo.

Si falla ModelArts, la función usa el modelo que trae adentro.

## 4. ModelArts (servicio en tiempo real)

Es la pieza que muestra el uso de la plataforma de IA de Huawei.

1. Subir la carpeta `nube/dist/modelarts/model/` a un bucket de OBS.
2. En ModelArts, crear un modelo (aplicación de IA) importándolo desde esa carpeta de OBS.
   Usa motor Scikit_Learn y `customize_service.py`. Si el runtime `python3.6` de
   `config.json` no está disponible en la región, elegí el runtime de Scikit_Learn que ofrezca
   la consola (Python 3.7 o más): el código solo necesita numpy. Corre los dos modelos (árboles
   y red); con la variable `GUARDLIFE_MODEL` del servicio se elige cuál decide.
3. Desplegarlo como **servicio en tiempo real** (CPU alcanza) y copiar la URL de la API.
4. En FunctionGraph: `MODELARTS_URL=<URL>`. Para autenticarse, la función usa el token de su
   agencia (darle permiso de ModelArts) o `MODELARTS_TOKEN`.

Pedido al servicio: `{"window": {<línea "window" del Master>}}`. Respuesta:
`{"probability": 0.97, "threshold": 0.5, "decision": {...}}`.

## 5. Telegram

Crear un bot con @BotFather (te da el token), escribirle un mensaje desde el celular de cada
contacto y sacar los chat ID de `https://api.telegram.org/bot<token>/getUpdates` (con el
webhook puesto, `getUpdates` no anda: sacarlo con `deleteWebhook` para esto).

## Pruebas

```
python nube/tests/test_nube.py
python nube/tests/test_escalation.py
python nube/tests/test_agente.py
python nube/tests/test_red.py
python nube/tests/test_politica.py
```

`test_agente.py` arma una semana simulada (impactos descartados, una caída atendida, un SOS
que escaló al segundo contacto, un corte de enlace) y prueba las herramientas, el agente con un
LLM falso que sigue un guion (incluido intentar pausar sin confirmación o atender en nombre de
otro), el cliente contra un servidor con formato OpenAI, el puente, FunctionGraph y el servidor
MCP real por stdio (si está instalado `mcp`).

`test_escalation.py` no necesita el dataset: prueba el SOS repetido, el escalamiento por
tiempo, "nadie confirmó", los botones (incluidos chats ajenos), el estado en archivo, el
`reset_alert` del puente y FunctionGraph (SOS por IoTDA, temporizador y webhook con secreto).

Genera ventanas con el código C real del collar y del Master, y prueba:
- el puente en modo local;
- FunctionGraph con un evento como el de IoTDA;
- ModelArts, incluido qué pasa si no responde;
- la publicación MQTT contra un broker local;
- el respaldo sin conexión.

Último resultado: 16 de 16, 9 de 9, 52 de 52, 44 de 44 y 10 de 10.

## Pendiente

- **"Resuelto" desde la nube no apaga el collar.** Habría que mandarle un comando al Master
  por IoTDA (mensaje hacia el dispositivo) y que el puente lo pase por USB. Hoy lo hace solo
  el puente en modo `--local`.
- **`ObsStore` y `ObsHistory` sin probar** contra OBS real (las pruebas usan archivos).
- **MQTT directo desde el Master.** Hoy el puente corre en una PC (o una Raspberry). Pasarlo al
  Master requiere conectarlo al WiFi de la casa, y eso cambia el canal de ESP-NOW: primero hay
  que resolver el descubrimiento de canal.
- **Reentrenar con tomas propias** y repetir la validación.
- **Agente con un LLM real**: probado con un LLM falso y un servidor con formato OpenAI; falta
  una API key de MaaS para probarlo de verdad y ajustar el prompt con preguntas reales.
- **Nexent**: conectar el servidor MCP (HTTP) y armar ahí el agente, si el equipo elige esa
  plataforma.
- **Memoria del agente en FunctionGraph**: cada mensaje es una invocación nueva, así que no
  recuerda la charla anterior (en el puente sí).
