# Modelo de verificación: primeros resultados con FallAllD

Primera comparación entre la máquina de estados del collar y un modelo de IA,
sobre los datos del sensor del cuello de FallAllD. Son resultados preliminares:
FallAllD usa otro sensor (LSM9DS1) y las caídas las simularon personas jóvenes.
Las métricas para presentar tienen que salir de nuestro hardware.

## Archivos

- `evaluate_propio.py`: la misma comparación con **nuestras tomas** (ver más abajo).
- `test_propio.py`: prueba de todo el camino de las tomas propias con CSV armados a partir de
  FallAllD, para no esperar a tenerlas.

- `state_machine.py`: copia 1:1 en Python de `pulsera/main/fall_detector.c`, con
  los defaults de `Kconfig.projbuild`. **Si cambia el firmware, hay que cambiarla.**
- `evaluate_fallalld.py`: corre la máquina y el modelo sobre FallAllD y compara.
- `results_fallalld.json`: resultados de la última corrida.
- `window_format.py`: decodifica la ventana de señal que manda el Master
  (`{"type":"window",...}`, protocolo ESP-NOW v2). Es la entrada del modelo.

La copia en Python de la máquina se verificó contra el firmware en C: coinciden
en los 2.292 ensayos (ver `tests_host/`).

Para correrlo hace falta `dataset/convertido/fallalld_neck_full_100hz.npz`
(los 20 s completos de cada ensayo del cuello a 100 Hz):

```
pip install numpy scikit-learn
python evaluate_fallalld.py ../dataset/convertido/fallalld_neck_full_100hz.npz
```

## Cómo se evaluó

- 2.292 ensayos del cuello: 733 caídas y 1.559 actividades cotidianas, de 14 personas.
- Se evalúa **ensayo por ensayo**: una caída cuenta como detectada si el sistema
  dispara en ese ensayo; una actividad cotidiana con disparo es falsa alarma.
- El modelo se valida **dejando una persona afuera por vez**: nunca se evalúa con
  alguien que vio al entrenar.
- Modelo: gradient boosting (`HistGradientBoostingClassifier`) sobre 19 variables
  de la ventana de 4 s alrededor del impacto (1,5 s antes y 2,5 s después).
  Todas las variables son módulos o ángulos relativos, así que **no dependen de
  cómo esté montado el sensor**.

Tres variantes:

- **A. Máquina sola**: el firmware tal cual.
- **B. Híbrido verificador**: la máquina confirma y el modelo puede descartar.
- **C. Híbrido disparador**: la máquina detecta caída libre + impacto, y en ese
  momento decide el modelo, en lugar de las reglas fijas de quietud, inclinación
  y giro.

## Resultados (giroscopio a ±500 °/s, umbral del modelo 0,5)

| Variante | Recall | Precisión | Especificidad | Falsas alarmas | F1 |
| --- | --- | --- | --- | --- | --- |
| A. Máquina sola | 59,2 % | 98,0 % | 99,4 % | 9 | 0,738 |
| B. Híbrido verificador | 59,2 % | 98,2 % | 99,5 % | 8 | 0,739 |
| C. Híbrido disparador | **82,4 %** | 96,0 % | 98,4 % | 25 | **0,887** |

Referencia para saber cuánto aporta la IA y cuánto el ajuste: la mejor máquina
con umbrales reajustados (quietud ≥ 40 %, inclinación ≥ 30°) y precisión de al
menos 96 % llega a **75,3 %** de recall con 23 falsas alarmas (F1 0,844). Es un
cálculo optimista, porque los umbrales se eligieron mirando todos los datos.
Aun así, el modelo, evaluado con personas que no vio, la supera por unos
7 puntos de recall con la misma precisión.

Otros datos:

- **El techo es el disparador.** La caída libre + impacto se detecta en el 88 % de
  las caídas. El 12 % restante no lo ve ninguna variante.
- **Por qué falla la máquina** (733 caídas): 99 sin caída libre + impacto, 151
  por poca quietud después del impacto, 107 por poca inclinación, 1 por poco giro.
  Una caída puede fallar por más de un motivo.
- **Las variables que más pesan** en el modelo son la inclinación y la quietud
  después del impacto. Son las mismas señales que usa la máquina, pero el modelo
  aprende cómo combinarlas en lugar de exigir umbrales fijos.
- **Rango del giroscopio**: con ±2000 °/s en vez de ±500 °/s el resultado casi
  no cambia (recall de C 82,7 %). El giro se satura en la mitad de las caídas,
  pero eso no afecta la detección, porque el umbral de giro es 150 °/s.
- **Umbral del modelo**: el resultado es estable. Entre 0,3 y 0,9 el recall va de
  83,4 % a 78,6 % y las falsas alarmas de 29 a 17.
- **Recall por persona** (C): entre 68 % y 89 %.
- **Tráfico extra de C**: el collar manda la ventana en cada impacto detectado,
  no solo en cada caída confirmada. En las actividades de FallAllD hubo unos
  107 impactos por hora. Son actividades intensas (saltar, trotar), así que en
  la vida diaria deberían ser bastantes menos.

## Qué implica para GuardLife AI

1. **Cambiar el diseño de B a C.** El collar manda la ventana en cada impacto,
   no solo cuando confirma, y la nube decide con el modelo. Si la nube no
   responde a tiempo, vale la decisión de la máquina, así que sin Internet el
   collar sigue funcionando igual que hoy.
2. **Reajustar los umbrales del firmware** como respaldo sin Internet: con
   quietud ≥ 40 % e inclinación ≥ 30° el recall sube de 59 % a 75 % en FallAllD.
   Hay que confirmarlo con tomas propias antes de cambiar los defaults.
3. **Validar con nuestro hardware.** Repetir esta misma evaluación con las tomas
   del grabador: el script sirve igual, solo cambia la fuente de datos.

## Red convolucional con MindSpore

El modelo principal que propone el documento: una red 1D sobre la ventana, entrenada con
MindSpore (`nube/entrenamiento/train_cnn_mindspore.py`, arquitectura y entrada en
`nube/guardlife_ai/cnn.py`). Mismas ventanas y misma validación que los árboles (una persona
afuera por vez, toma por toma, FallAllD con giroscopio a ±500 °/s):

Con la política del sistema (alerta si el collar confirma **o** si la IA ve una caída):

| Variante | Caídas detectadas | Recall | Falsas alarmas | Precisión | F1 |
| --- | --- | --- | --- | --- | --- |
| A. Collar solo | 434 de 733 | 59,2 % | 9 | 98,0 % | 0,738 |
| Collar o árboles | 609 | 83,1 % | 39 | 94,0 % | 0,882 |
| Collar o red (MindSpore) | 603 | 82,3 % | 26 | 95,9 % | 0,885 |
| Collar o promedio (por defecto) | 612 | 83,5 % | 30 | 95,3 % | 0,890 |

La IA suma caídas (178 más) a costa de falsas alarmas (de 9 a 30 en 1.559 actividades). Si
decidiera solo la IA, sin respetar lo que confirma el collar, los números casi no cambian
(promedio: 83,4 % y 29 falsas alarmas): el collar confirma muy pocas que la IA descarte.

(Los árboles dan 83,1 % y no 82,4 % como en la tabla de arriba porque `train_model.py` usa las
variables de la ventana tal como llega del collar, cuantizada; `evaluate_fallalld.py` usa la
señal sin cuantizar y algunas variables de la máquina.)

La red no ve los ejes: ve el módulo de la aceleración y del giro, y el ángulo y la componente
respecto del reposo previo, a 50 Hz. Unos 4.000 parámetros. Entrenada 30 épocas, con la
ventana corrida al azar hasta ±0,1 s. Resultado en `results_cnn.json`. En dos corridas la red sola
dio 82,7 % y 82,0 % de recall: las diferencias entre modelos (pocas tomas) están dentro del
ruido; lo que se repite es que la red suma menos falsas alarmas.

## Evaluación con tomas propias

Es la tabla que va al documento técnico: máquina de estados sola contra máquina + modelo,
con nuestro hardware y las mismas tomas.

```
python ../dataset/propio_to_guardlife.py <carpeta de CSV> --out ../dataset/convertido/propio_100hz.npz --report
python evaluate_propio.py ../dataset/convertido/propio_100hz.npz \
    --fallalld ../dataset/convertido/fallalld_neck_full_100hz.npz
```

Variantes, por toma:

- **Collar, en vivo**: lo que hizo el firmware durante la grabación (`fall_confirmed`).
- **Copia en Python**: la máquina de `state_machine.py` sobre la señal grabada. Tiene que dar
  lo mismo que el collar; si no, el informe lista las tomas distintas.
- **Modelo desplegado**: máquina + el `model.json` de hoy (entrenado con FallAllD). Es lo que
  haría el sistema con estas tomas.
- **Modelo reentrenado (LOSO)**: dejando afuera a cada persona y entrenando con FallAllD y las
  tomas de las demás. Necesita impactos de caída y de no caída para entrenar.

Informa recall, precisión, F1, falsas alarmas (y por hora de actividad que no es caída), tasa
de alerta por etiqueta (incluidas las trampas), recall por persona y, para las caídas que la
máquina no confirma, en qué etapa fallan. Escribe `results_propio.json` y `results_propio.md`.

Cómo se arma la verdad: una toma de caída tiene que dar alerta; las demás, no. Para entrenar,
en una toma de caída el impacto más fuerte es la caída y los otros impactos cuentan como no
caída. Antes de cada toma se agregan 2,5 s de reposo para que la copia en Python termine el
warmup, como el collar, que ya venía andando.

Ojo con las falsas alarmas por hora: con tomas de pocos segundos es una extrapolación. Para
medirlas en serio hay que usar el collar horas seguidas en la vida diaria.

Prueba sin tomas reales (`python test_propio.py`): 13 de 13. Con CSV armados a partir de
FallAllD, el modelo desplegado sube el recall de 67 % a 89 % sin falsas alarmas; son datos de
FallAllD, así que solo prueban que el camino funciona.
