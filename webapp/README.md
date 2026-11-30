# MPU-6050 Live Viewer

Webapp chica sin build step para ver en vivo, en el navegador, los datos de
acelerómetro/giroscopio/temperatura y el estado de detección de caídas que
imprime por serial el firmware GuardLife (ESP32-C3 + MPU-6050). Se conecta
directo al puerto COM con la Web Serial API — sin backend.

Ver `WEBAPP_COMPANION.md` para la spec completa y el detalle del contrato de
datos, la estimación de orientación y el reset por DTR/RTS.

## Uso

1. Servir esta carpeta con un HTTP server local (Web Serial necesita
   contexto seguro; abrir `index.html` con doble click puede no funcionar):
   ```
   python -m http.server 8000
   ```
   o
   ```
   npx serve .
   ```
2. Abrir `http://localhost:8000` en **Chrome o Edge de escritorio**.
3. Sin hardware a mano: tocar **Simular datos** para ver la UI funcionando
   con muestras falsas.
4. Con el ESP32-C3 conectado por USB: tocar **Conectar** y elegir el puerto
   COM en el diálogo del navegador. Baudrate: 115200.

## Controles

- **Conectar** — abre el puerto serial y empieza a leer muestras NDJSON.
- **Simular datos** — genera muestras senoidales falsas para probar la UI
  sin hardware (se desactiva mientras hay una conexión serial real).
- **Simular caída** — solo habilitado en modo simulación; dispara una
  secuencia falsa `free_fall_suspected` → `impact_detected` → `fall_confirmed`
  para ver el banner de alerta y el log de eventos sin tirar la placa al piso.
- **Simular SOS** — solo en modo simulación; manda el evento `sos` 3 veces con
  el mismo `ts_ms`, como el collar, para ver que se muestra uno solo.
- **Reset ESP32** — reinicia la placa por pulso DTR/RTS (solo disponible
  con conexión serial real).
- **Centrar gizmo** — pone roll/pitch/yaw en cero, para recalibrar la
  orientación del cubo 3D sin tocar la placa.

## Detección de caídas

- La tarjeta **🚨 Detección de caídas** muestra el `fall_state` actual
  (`warmup`, `idle`, `free_fall`, `impact_confirm`, `fall_confirmed`) con un
  color distinto por estado.
- La tarjeta **📜 Eventos recientes** lista las últimas transiciones de la
  máquina de estados (`main/fall_detector.c`), útil para ajustar umbrales
  mirando en vivo qué fase alcanzó cada prueba.
- Cuando llega el evento `fall_confirmed`, aparece un banner rojo persistente
  arriba de todo (no desaparece solo, igual que el LED de la placa que queda
  parpadeando trabado hasta un reset manual). El botón "Descartar" del banner
  solo lo oculta en la webapp — no resetea el dispositivo ni el LED. El banner
  también se oculta solo si llega una muestra nueva con `fall_state` distinto
  de `fall_confirmed` (por ejemplo, tras un reset remoto — ver más abajo).
- **SOS** (mantener el botón del collar 3 s): llega el evento `sos` y aparece
  el mismo banner con "🆘 SOS". El collar lo manda 3 veces con el mismo
  `ts_ms`; la webapp descarta las repeticiones. Se apaga con "Reset alerta
  (remoto)" desde el Master, igual que una caída.
- Desde la fase de detección de caídas, `fall_confirmed` exige además rotación
  pico por encima de un umbral (`GUARDLIFE_FALL_MIN_IMPACT_GYRO_DPS`, default
  150°/s) — un golpe fuerte sin rotación cae en `false_alarm_not_still` en vez
  de confirmar. No hace falta ningún cambio en la webapp, es lógica del
  firmware.

## Estado de uso (botón físico del pendant)

- El badge junto al de conexión (`--` / **Detección activa** / **En pausa**)
  refleja los mensajes `{"type":"status","active":true|false}` que manda el
  firmware cada vez que se presiona el botón físico (GPIO9). Sirve para
  distinguir "no está puesto" de "se desconectó el puerto serial": mientras
  está en pausa (`active:false`) es normal no recibir muestras.
- Al conectar, el badge queda en `--` hasta que llegue el primer mensaje de
  estado (no se reenvía automáticamente al conectar, solo al presionar el
  botón).

## Modo remoto (conectado al master, no directo al pendant)

Estos controles son opcionales y **solo aparecen** si la webapp detecta al
menos un mensaje `{"type":"link",...}` — eso es lo único que distingue estar
hablando con el **master** (`MASTER_COMPANION.md`, que reemite por ESP-NOW lo
que le llega del pendant inalámbrico) de estar conectada directo al pendant
por cable. Si conectás directo al pendant, este panel no aparece y no hace
falta: el pendant por cable no entiende estos comandos.

Cuando el panel aparece (franja azul debajo del header):

- **🟢/🟠 Pendant conectado / Buscando pendant** — refleja `{"type":"link"}`.
- **Activar / pausar detección** — manda `{"cmd":"set_active",...}` al
  master. El texto del badge de estado *no* cambia al tocarlo — espera a que
  llegue el `"type":"status"` real, porque el pendant puede tardar el ciclo
  de ESP-NOW en confirmarlo.
- **Modo debug (100Hz)** — manda `{"cmd":"set_debug_mode",...}`. A diferencia
  del anterior, este se refleja de forma optimista en el botón (el firmware
  no manda de vuelta un mensaje de confirmación para este). Recordá apagarlo
  después de una prueba controlada: a 100Hz la UI se satura rápido si se deja
  prendido.
- **Reset alerta (remoto)** — aparece dentro del banner rojo, solo si el
  panel de master está activo. Manda `{"cmd":"reset_alert"}` para destrabar
  una alerta de caída confirmada sin resetear físicamente el pendant.

La escritura al puerto usa el mismo `port` que ya se abre para leer (Web
Serial es full-duplex); no hace falta ningún paso extra al conectar.

## Grabación de sesiones (dataset de GuardLife AI)

El panel **🎙️ Grabación de sesiones** graba tomas etiquetadas para entrenar y
evaluar el modelo de verificación de caídas. Código en `recorder.js`.

### Cómo grabar

1. Conectar la webapp **al master** (no al pendant por cable): por cable el
   pendant decima a ~10 Hz y la toma no sirve para entrenar. Al empezar una
   toma, el grabador prende solo el **Modo debug (100Hz)** y lo apaga al
   terminar.
2. Poner el código de participante (por ejemplo `P01`, sin nombres reales) y
   elegir la actividad.
3. Tocar **● Grabar**. Con la cuenta regresiva prendida hay 3 s para
   acomodarse.
4. Hacer la actividad y tocar **■ Detener y guardar**. Con "Descargar al
   detener" prendido, el CSV se baja solo.

Conectado al master, al tocar **● Grabar** se manda `reset_alert` al collar:
después de una caída confirmada el firmware queda trabado hasta un reset, y sin
esto la toma siguiente no mediría lo que hace el collar. Para convertir y evaluar
las tomas ver `dataset/README.md` ("Tomas propias").

Durante la toma se ven la duración, las muestras, la **tasa real en Hz** y las
**muestras perdidas** (huecos en `seq`). Si la tasa baja de 50 Hz aparece un
aviso. **Cancelar** descarta la toma sin guardarla. Si se corta la conexión en
medio de una toma, se guarda lo que había, con una nota.

### Archivos

- Una toma = un CSV, nombre `<participante>-<actividad>-<nro>_<fecha>.csv`.
- Columnas: `take_id, participant, label, source, t_host_ms, seq, ax, ay, az,
  gx, gy, gz, temp, fall_state, event, event_data`. Las filas de evento tienen
  `event` con el nombre y `event_data` con el resto de los campos en JSON.
- **Descargar índice**: un CSV con una fila por toma de la sesión (duración,
  muestras, tasa, perdidas, notas). Sirve como planilla del dataset.
- **Descargar todas (un CSV)**: todas las tomas de la sesión juntas.

Los contadores por participante (por ejemplo "Caída hacia adelante: 7 / 20")
quedan guardados en el navegador entre sesiones. Las tomas en sí solo viven en
memoria hasta que se descargan, así que conviene dejar prendida la descarga
automática.

### Actividades y metas

| Grupo | Actividades | Meta por persona |
| --- | --- | --- |
| Caídas (sobre colchón) | adelante, atrás, lateral | 20 cada una |
| Actividades cotidianas | caminar, correr, sentarse brusco, acostarse, agacharse, saltar, escaleras | 20 cada una |
| Trampas | soltar, levantar y dejar caer, golpear contra una mesa, sacarse el collar | 10 cada una |

Las etiquetas se editan en `LABEL_GROUPS`, al principio de `recorder.js`.
