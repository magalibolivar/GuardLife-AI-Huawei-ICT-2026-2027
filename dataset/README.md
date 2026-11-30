# Dataset de GuardLife AI

Dos fuentes:

1. **Tomas propias**, grabadas con el panel "Grabación de sesiones" de la webapp
   (ver `webapp/README.md`). Son las que valen para evaluar: es nuestro
   hardware, nuestro montaje y nuestras trampas.
2. **FallAllD**, un dataset público con un sensor en el cuello. Sirve para
   entrenar un primer modelo antes de tener tomas propias suficientes.

## Tomas propias

### Día de grabación (checklist)

1. Collar y Master con el firmware actual (protocolo v2). La webapp conectada al **Master**
   por USB: el grabador prende solo el modo debug (100 Hz). Por cable directo al collar llega
   a 10 Hz y no sirve.
2. Collar puesto como se va a usar, **detección activa** (LED de "despierto") desde antes de
   la primera toma.
3. Código de participante sin nombres (`P01`, `P02`...). Anotar aparte, fuera del repo, el
   consentimiento de cada uno.
4. Cada toma: elegir etiqueta, cuenta regresiva, hacer la actividad, quedarse quieto 2-3 s y
   detener. Las caídas, sobre colchón.
5. El grabador manda `reset_alert` al empezar cada toma, porque después de una caída
   confirmada el collar queda trabado hasta un reset. Si una toma igual arranca trabada, el
   conversor lo avisa.
6. Descargar los CSV y juntarlos en `dataset/tomas/` (una subcarpeta por persona o por día).
   Esa carpeta está en `.gitignore`: son datos de personas y no van al repo.

Metas (por persona y por etiqueta): caídas 20, actividades cotidianas 20, trampas 10. Suman
más gente nueva que más repeticiones de las mismas personas.

### Convertir

```
python propio_to_guardlife.py tomas/ --out convertido/propio_100hz.npz --report   # desde dataset/
```

Acepta carpetas, CSV sueltos y ZIP (se pueden pasar varios). Ordena cada toma por el `seq`
del collar, rellena las muestras perdidas por radio y guarda también lo que hizo el firmware
en vivo (`fall_confirmed`). `--report` muestra cuántas tomas hay por persona y etiqueta contra
la meta, y avisa las que tienen problemas: pocas muestras, más de 5 % perdidas, frecuencia
baja, etiqueta desconocida o collar trabado.

Después, evaluar (`modelo/evaluate_propio.py`) y, si se quiere, reentrenar sumándolas
(`nube/entrenamiento/train_model.py --propio`). Ver `modelo/README.md`.

## FallAllD → formato GuardLife

FallAllD: 15 participantes, sensores en cuello, muñeca y cintura,
acelerómetro y giroscopio a 238 Hz. Saleh, Abbas y Le Bouquin Jeannès,
*IEEE Sensors Journal*, 2021, doi:10.1109/JSEN.2020.3018335. Si se usa,
hay que citarlo.

### 1. Bajarlo

Desde [IEEE DataPort](https://ieee-dataport.org/open-access/fallalld-comprehensive-dataset-human-falls-and-activities-daily-living).
Es acceso abierto, pero pide crear una cuenta gratis. Hace falta solo el
**archivo principal** ("Main data file", un ZIP de unos 400 MB con 26.420
archivos `.dat`). Dejalo en `dataset/raw/` **sin descomprimir**: el conversor lo
lee directo, incluso si trae otro ZIP adentro. **No lo subas al repo**: es
pesado y no es nuestro.

También acepta la carpeta descomprimida o un `FallAllD.pkl` armado con el
script de los autores.

### 2. Elegir los ejes

```
pip install numpy pandas scipy
python fallalld_to_guardlife.py --src raw --inspect   # o --src raw/<nombre del zip>
```

Muestra en qué eje cae la gravedad en reposo para cada posición. Hay que
compararlo con el collar: con el collar puesto y la persona parada, mirar en
la webapp qué eje marca cerca de ±1 g. Con eso se arma `--axis-map`. Por
ejemplo, si en FallAllD la gravedad está en `+x` y en el collar en `-z`, usás
`--axis-map=y,z,-x`: el eje x de salida toma la y de FallAllD, el y toma la z,
y el z toma la x cambiada de signo.

Si los ejes no coinciden, el modelo aprende la orientación de otro sensor y
después falla con el nuestro. No te saltees este paso.

### 3. Convertir

```
python fallalld_to_guardlife.py --src raw --out convertido --axis-map=<lo que elegiste>
```

Genera:

- `fallalld_neck_100hz.csv`: mismas columnas que los CSV del grabador. Cada
  toma es una ventana de 4 s (1,5 s antes y 2,5 s después del impacto), igual
  que la que va a mandar el collar. En las caídas hay una fila `impact_peak`
  marcando el impacto.
- `fallalld_neck_100hz_index.csv`: una fila por toma, con la actividad, su
  descripción y si es caída (`is_fall`).

Qué ajusta para parecerse al collar:

- Pasa a g y °/s, y remuestrea de 238 a 100 Hz con filtro antialiasing.
- Recorta a ±8 g y ±500 °/s, que es el rango configurado en el MPU-6050.
- Redondea como imprime el Master: 2 decimales en g, 1 en °/s.

Opciones útiles: `--full` exporta los 20 s completos; `--device Waist` usa otra
posición; `--hz` cambia la frecuencia de salida.

### Limitaciones

- Son caídas simuladas por personas jóvenes, igual que las nuestras.
- El sensor de FallAllD es otro (LSM9DS1) y está montado distinto. Por eso
  sirve para entrenar, pero las métricas que presentamos salen de nuestras tomas.
- No tiene nuestras trampas (soltar o golpear el collar).
- En las actividades cotidianas, la ventana se toma alrededor del segundo 10,
  donde FallAllD centra la transición.
