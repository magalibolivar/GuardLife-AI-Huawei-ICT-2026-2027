#!/usr/bin/env python3
"""
Convierte FallAllD (sensor del cuello) al formato CSV del grabador de GuardLife.

FallAllD: Saleh, Abbas y Le Bouquin Jeannès, IEEE Sensors Journal, 2021.
doi:10.1109/JSEN.2020.3018335. Se descarga gratis (con cuenta) desde
https://ieee-dataport.org/open-access/fallalld-comprehensive-dataset-human-falls-and-activities-daily-living

Entrada (cualquiera de estas, en --src):
  - El ZIP tal como se baja de IEEE DataPort (también si trae otro ZIP adentro).
  - La carpeta descomprimida, con archivos S01_D1_A101_T01_A.dat (sujeto, dispositivo
    1=cuello 2=muñeca 3=cintura, actividad, ensayo, sensor A=acel. G=giro). Cada .dat
    es un CSV de cuentas int16, 20 s a 238 Hz.
  - FallAllD.pkl, si ya lo armaron con el script de los autores.
  Las caídas son las actividades 101 a 135; las cotidianas, de 1 a 44.

Salida (en --out):
  fallalld_<device>_<hz>hz.csv     mismas columnas que los CSV del grabador de la webapp
  fallalld_<device>_<hz>hz_index.csv  una fila por toma: actividad, descripción, es_caída...

Qué hace con cada ensayo:
  1. Pasa de cuentas a unidades: acelerómetro ±8 g (0,244 mg/LSB), giroscopio
     ±2000 °/s (70 mdps/LSB, hoja de datos del LSM9DS1).
  2. Reordena ejes con --axis-map para que coincidan con el collar.
  3. Remuestrea de 238 Hz a --hz (por defecto 100) con filtro antialiasing.
  4. Recorta al rango del MPU-6050 de GuardLife (±8 g, ±500 °/s por defecto):
     lo que el collar no puede medir, el modelo no lo tiene que ver.
  5. Redondea como imprime el Master (2 decimales en g, 1 en °/s).
  6. Por defecto corta una ventana alrededor del impacto (1,5 s antes y 2,5 s
     después, igual que la ventana que manda el collar). En FallAllD el impacto
     de las caídas y la transición de las actividades cotidianas están cerca del
     segundo 10; en las caídas se usa el pico de aceleración entre 8 y 12 s.
     Con --full se exportan los 20 s completos.

Si usás FallAllD.pkl: un pickle puede ejecutar código al abrirse, usá solo uno
que hayas armado vos. Leer el ZIP o los .dat no tiene ese problema.

Uso:
  python fallalld_to_guardlife.py --src raw/FallAllD.zip --inspect
  python fallalld_to_guardlife.py --src raw/FallAllD.zip --out convertido --axis-map=x,y,z
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import resample_poly

NATIVE_HZ = 238
ACC_LSB_G = 0.244e-3     # LSM9DS1 a ±8 g
GYR_LSB_DPS = 70e-3      # LSM9DS1 a ±2000 °/s
TRANSITION_S = 10.0      # FallAllD centra impacto / transición en el segundo 10
IMPACT_SEARCH_S = (8.0, 12.0)

CSV_COLUMNS = [
    "take_id", "participant", "label", "source", "t_host_ms", "seq",
    "ax", "ay", "az", "gx", "gy", "gz", "temp", "fall_state", "event", "event_data",
]
INDEX_COLUMNS = [
    "take_id", "participant", "activity_id", "description", "is_fall",
    "samples", "impact_t_ms", "trial_no",
]

# Descripciones de ActivityID2Str.m (script oficial de FallAllD, Majd Saleh, 2020).
ACTIVITIES = {
    101: "Fall F, walking, trip", 102: "Fall F, walking, trip, rec.", 103: "Fall F, walking, slip",
    104: "Fall F, walking, slip, rec.", 105: "Fall F, walking, slip, rot.", 106: "Fall F, walking, slip, rot., rec.",
    107: "Fall B, walking, slip", 108: "Fall B, walking, slip, rec.", 109: "Fall B, walking, slip, rot.",
    110: "Fall B, walking, slip rot., rec.", 111: "Fall F, walking, syncope", 112: "Fall B, walking, syncope",
    113: "Fall L, walking, syncope", 114: "Fall, syncope, table", 115: "Fall F, try sit",
    116: "Fall F, try sit, rec.", 117: "Fall B, try sit", 118: "Fall B, try sit, rec.", 119: "Fall L, try sit",
    120: "Fall L, try sit, rec.", 121: "Fall F, jog, trip", 122: "Fall F, jog, trip, rec.", 123: "Fall F, jog, slip",
    124: "Fall F, jog, slip, rev.", 125: "Fall F, jog, slip, rot.", 126: "Fall F, jog, slip, rot., rec.",
    127: "Fall L, bed", 128: "Fall L, bed, rec.", 129: "Fall F, chair, syncope", 130: "Fall B, chair, syncope",
    131: "Fall L, chair, syncope", 132: "Fall F, syncope", 133: "Fall B, syncope", 134: "Fall L, syncope",
    135: "Fall, syncope, slide over a wall",
    1: "Start clap hands", 2: "Clap hands", 3: "Stop clap hands", 4: "Clap hands 1", 5: "Start wave hands",
    6: "wave hands", 7: "Stop wave hands", 8: "Raising hand up", 9: "Moving hand down", 10: "Move hand up -> down",
    11: "Hand shaking", 12: "Beating a table", 13: "Sitting down", 14: "Standing up", 15: "Fail to stand up",
    16: "Lying down", 17: "Turning while lying", 18: "Rising up", 19: "Start walking", 20: "Walking slowly",
    21: "Stop walking", 22: "Walking quickly", 23: "Stumbling", 24: "Jogging slowly", 25: "Jogging quickly",
    26: "Jumping slightly", 27: "Jumping strongly", 28: "Bending down", 29: "Start going upstairs",
    30: "Going upstairs", 31: "Stop going upstairs", 32: "Start going downstairs", 33: "Going downstairs",
    34: "Stop going downstairs", 35: "Upstairs quickly", 36: "Downstairs quickly", 37: "Start ascending, lift",
    38: "Stop ascending, lift", 39: "Start descending, lift", 40: "Stop descending, lift",
    41: "Standing, moving bus", 42: "Sitting, moving bus", 43: "Start jogging", 44: "Stop jogging",
}
DEVICES = {1: "Neck", 2: "Wrist", 3: "Waist"}
DAT_RE = re.compile(r"S(\d{2})_D(\d)_A(\d{3})_T(\d{2})_([AGMB])\.dat$")


def is_fall(activity_id: int) -> bool:
    return 101 <= activity_id <= 135


def _iter_zip(zf: zipfile.ZipFile):
    """(nombre, bytes) de cada .dat del ZIP, entrando en ZIPs anidados."""
    for info in zf.infolist():
        if info.is_dir():
            continue
        if info.filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(zf.read(info))) as inner:
                yield from _iter_zip(inner)
        elif DAT_RE.search(info.filename):
            yield info.filename, (lambda i=info: zf.read(i))


def _iter_sources(src: Path):
    if src.is_file() and src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src) as zf:
            yield from _iter_zip(zf)
    elif src.is_dir():
        for p in sorted(src.rglob("*.dat")):
            if DAT_RE.search(p.name):
                yield str(p), p.read_bytes
        for p in sorted(src.rglob("*.zip")):
            with zipfile.ZipFile(p) as zf:
                yield from _iter_zip(zf)
    else:
        sys.exit(f"--src tiene que ser el ZIP de FallAllD o una carpeta: {src}")


def _parse_dat(data: bytes) -> np.ndarray:
    return np.loadtxt(io.BytesIO(data), delimiter=",", ndmin=2)


def load_trials(src: Path, device: str | None) -> pd.DataFrame:
    """Tabla con SubjectID, Device, ActivityID, TrialNo, Acc, Gyr (cuentas crudas)."""
    pkl = src if src.suffix.lower() == ".pkl" else (src / "FallAllD.pkl" if src.is_dir() else None)
    if pkl is not None and pkl.exists():
        df = pd.read_pickle(pkl)
        return df if device is None else df[df["Device"] == device]

    want = None if device is None else next(k for k, v in DEVICES.items() if v == device)
    found: dict[tuple, dict] = {}
    for name, read in _iter_sources(src):
        m = DAT_RE.search(name)
        subj, dev, act, trial, sensor = int(m[1]), int(m[2]), int(m[3]), int(m[4]), m[5]
        if sensor not in ("A", "G") or (want is not None and dev != want):
            continue
        key = (subj, dev, act, trial)
        found.setdefault(key, {})[sensor] = _parse_dat(read())
    rows = [dict(SubjectID=k[0], Device=DEVICES.get(k[1], str(k[1])), ActivityID=k[2], TrialNo=k[3],
                 Acc=v["A"], Gyr=v["G"]) for k, v in found.items() if "A" in v and "G" in v]
    if not rows:
        sys.exit(f"No encontré archivos de FallAllD (S01_D1_A101_T01_A.dat) en {src}")
    return pd.DataFrame(rows)


def parse_axis_map(spec: str) -> list[tuple[int, float]]:
    """'x,y,z' o '-y,x,z': para cada eje de salida, de qué eje de FallAllD sale y con qué signo."""
    parts = [p.strip().lower() for p in spec.split(",")]
    if len(parts) != 3:
        sys.exit("--axis-map necesita tres ejes, por ejemplo x,y,z o -y,x,z")
    out = []
    for p in parts:
        sign = -1.0 if p.startswith("-") else 1.0
        axis = p.lstrip("+-")
        if axis not in ("x", "y", "z"):
            sys.exit(f"Eje inválido en --axis-map: {p}")
        out.append(("xyz".index(axis), sign))
    if sorted(a for a, _ in out) != [0, 1, 2]:
        sys.exit("--axis-map tiene que usar x, y y z una vez cada uno")
    return out


def remap(arr: np.ndarray, axis_map: list[tuple[int, float]]) -> np.ndarray:
    return np.stack([sign * arr[:, axis] for axis, sign in axis_map], axis=1)


def resample(arr: np.ndarray, hz: int) -> np.ndarray:
    g = np.gcd(hz, NATIVE_HZ)
    return resample_poly(arr, hz // g, NATIVE_HZ // g, axis=0)


def inspect(df: pd.DataFrame) -> None:
    print(f"Ensayos: {len(df)}  |  sujetos: {df['SubjectID'].nunique()}  |  dispositivos: {sorted(df['Device'].unique())}")
    acts = sorted(df["ActivityID"].unique())
    falls = {int(a) for a in acts if is_fall(int(a))}
    print(f"Actividades presentes: {len(acts)} ({len(falls)} caídas)")
    print("\nGravedad promedio en reposo (primer segundo de las actividades cotidianas), en g.")
    print("Compará con lo que marca el collar puesto y la persona parada para elegir --axis-map:")
    for device, sub in df.groupby("Device"):
        adl = sub[~sub["ActivityID"].isin(falls)].head(200)
        means = [np.asarray(r, dtype=float)[:NATIVE_HZ].mean(axis=0) * ACC_LSB_G for r in adl["Acc"]]
        m = np.mean(means, axis=0)
        print(f"  {device:6s}  x={m[0]:+.2f}  y={m[1]:+.2f}  z={m[2]:+.2f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True, type=Path, help="ZIP de FallAllD, carpeta con los .dat, o FallAllD.pkl")
    ap.add_argument("--out", type=Path, default=Path("fallalld_guardlife"), help="carpeta de salida")
    ap.add_argument("--device", default="Neck", choices=["Neck", "Waist", "Wrist"])
    ap.add_argument("--hz", type=int, default=100, help="frecuencia de salida (Hz)")
    ap.add_argument("--axis-map", default="x,y,z", help="orden y signo de ejes, por ejemplo -y,x,z")
    ap.add_argument("--acc-range-g", type=float, default=8.0, help="rango del acelerómetro del collar")
    ap.add_argument("--gyro-range-dps", type=float, default=500.0, help="rango del giroscopio del collar")
    ap.add_argument("--before-s", type=float, default=1.5)
    ap.add_argument("--after-s", type=float, default=2.5)
    ap.add_argument("--full", action="store_true", help="exportar los 20 s completos en vez de la ventana")
    ap.add_argument("--no-round", action="store_true", help="no redondear como el Master")
    ap.add_argument("--inspect", action="store_true", help="solo mostrar un resumen y la gravedad en reposo")
    args = ap.parse_args()

    df = load_trials(args.src, None if args.inspect else args.device)
    missing = {"SubjectID", "Device", "ActivityID", "TrialNo", "Acc", "Gyr"} - set(df.columns)
    if missing:
        sys.exit(f"Los datos no tienen las columnas esperadas, faltan: {sorted(missing)}")

    if args.inspect:
        inspect(df)
        return

    axis_map = parse_axis_map(args.axis_map)
    df = df.sort_values(["SubjectID", "ActivityID", "TrialNo"])
    if df.empty:
        sys.exit(f"No hay ensayos del dispositivo {args.device}")

    args.out.mkdir(parents=True, exist_ok=True)
    stem = f"fallalld_{args.device.lower()}_{args.hz}hz"
    data_path = args.out / f"{stem}.csv"
    index_path = args.out / f"{stem}_index.csv"

    n_before = int(round(args.before_s * args.hz))
    n_after = int(round(args.after_s * args.hz))
    lo_search, hi_search = (int(s * args.hz) for s in IMPACT_SEARCH_S)

    written = skipped = falls = clipped_g = clipped_a = 0
    unknown_ids: set[int] = set()
    with data_path.open("w", newline="", encoding="utf-8") as fdata, \
         index_path.open("w", newline="", encoding="utf-8") as findex:
        wdata = csv.writer(fdata)
        windex = csv.writer(findex)
        wdata.writerow(CSV_COLUMNS)
        windex.writerow(INDEX_COLUMNS)

        for row in df.itertuples(index=False):
            aid = int(row.ActivityID)
            desc = ACTIVITIES.get(aid)
            if desc is None:
                unknown_ids.add(aid)
                skipped += 1
                continue
            fall = is_fall(aid)

            acc = np.asarray(row.Acc, dtype=np.float64) * ACC_LSB_G
            gyr = np.asarray(row.Gyr, dtype=np.float64) * GYR_LSB_DPS
            n = min(len(acc), len(gyr))
            if n < NATIVE_HZ * 5:
                skipped += 1
                continue
            sig = np.concatenate([remap(acc[:n], axis_map), remap(gyr[:n], axis_map)], axis=1)
            sig = resample(sig, args.hz)

            clipped_a += int(np.sum(np.abs(sig[:, :3]) > args.acc_range_g))
            clipped_g += int(np.sum(np.abs(sig[:, 3:]) > args.gyro_range_dps))
            sig[:, :3] = np.clip(sig[:, :3], -args.acc_range_g, args.acc_range_g)
            sig[:, 3:] = np.clip(sig[:, 3:], -args.gyro_range_dps, args.gyro_range_dps)

            # Centro: pico de aceleración entre 8 y 12 s en caídas; segundo 10 en el resto.
            if fall:
                mag = np.linalg.norm(sig[lo_search:hi_search, :3], axis=1)
                center = lo_search + int(np.argmax(mag))
            else:
                center = int(TRANSITION_S * args.hz)

            if args.full:
                start, end = 0, len(sig)
            else:
                start, end = center - n_before, center + n_after
                if start < 0 or end > len(sig):
                    skipped += 1
                    continue
            window = sig[start:end]

            participant = f"FA{int(row.SubjectID):02d}"
            take_id = f"{participant}-fallalld_{aid}-{int(row.TrialNo):03d}"
            label = f"fallalld_{aid}"
            impact_t_ms = round((center - start) * 1000 / args.hz, 1) if fall else ""

            for i, s in enumerate(window):
                vals = [round(v, 2) for v in s[:3]] + [round(v, 1) for v in s[3:]] if not args.no_round \
                    else [round(v, 5) for v in s]
                wdata.writerow([take_id, participant, label, "fallalld",
                                round(i * 1000 / args.hz, 1), i, *vals, "", "", "", ""])
                if fall and start + i == center:
                    wdata.writerow([take_id, participant, label, "fallalld",
                                    round(i * 1000 / args.hz, 1), "", "", "", "", "", "", "", "", "",
                                    "impact_peak", json.dumps({"description": desc})])

            windex.writerow([take_id, participant, aid, desc, int(fall), len(window), impact_t_ms,
                             int(row.TrialNo)])
            written += 1
            falls += int(fall)

    print(f"Listo: {written} tomas ({falls} caídas, {written - falls} no caídas), {skipped} salteadas.")
    print(f"  {data_path}\n  {index_path}")
    if unknown_ids:
        print(f"Aviso: actividades sin descripción, salteadas: {sorted(unknown_ids)}")
    if clipped_a or clipped_g:
        print(f"Recortes al rango del collar: {clipped_a} valores de aceleración, {clipped_g} de giro.")


if __name__ == "__main__":
    main()
