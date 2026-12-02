"""
Tomas propias (CSV del grabador de la webapp) → un .npz listo para evaluar y entrenar.

Lee todos los CSV de una o varias carpetas (o ZIP) y arma:

  sig_flat   (M, 6) float32   ax, ay, az [g], gx, gy, gz [°/s] de todas las tomas, una atrás de otra
  offsets    (N+1,)           la toma i va de offsets[i] a offsets[i+1]
  take_id, participant, label, group ("caida" | "cotidiana" | "trampa" | "otra"), file
  is_fall    1 si la etiqueta empieza con "caida_"
  firmware_confirmed  1 si el collar mandó fall_confirmed durante la toma (lo que hizo el firmware de verdad)
  firmware_ai_fall    1 si la IA del collar (edge_ai.c) mandó ai_fall durante la toma
  firmware_events     los eventos del collar en la toma, en JSON
  firmware_latched    1 si el collar ya estaba trabado en fall_confirmed al empezar (faltó reset)
  lost, gap_max       muestras perdidas por radio (rellenadas) y el hueco más largo
  duration_s, hz_est  duración por seq y frecuencia estimada con el reloj de la PC

Cómo arma la señal:
  - Ordena por `seq` (el contador del collar), no por la hora de llegada, así se arreglan
    las líneas que el puerto serie entrega fuera de orden.
  - Rellena las muestras perdidas por interpolación lineal y las cuenta en `lost`.
    Si el seq vuelve a empezar (se reinició el collar) usa el orden de llegada.
  - Recorta al rango del MPU-6050 (±8 g, ±500 °/s).

Uso:
  python propio_to_guardlife.py tomas/ --out convertido/propio_100hz.npz
  python propio_to_guardlife.py tomas_valen.zip tomas_mati/ --out convertido/propio_100hz.npz --report

--report imprime cuántas tomas hay por persona y etiqueta contra la meta del plan
de datos, y avisa las tomas con problemas (pocas muestras, muchas perdidas, frecuencia baja).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

HZ = 100
ACC_MAX_G, GYR_MAX_DPS = 8.0, 500.0

# Mismas etiquetas y metas que webapp/recorder.js (LABEL_GROUPS)
GROUPS = {
    "caida": ["caida_adelante", "caida_atras", "caida_lateral"],
    "cotidiana": ["caminar", "correr", "sentarse_brusco", "acostarse", "agacharse", "saltar", "escaleras"],
    "trampa": ["collar_soltado", "collar_levantado", "golpe_mesa", "quitarse_collar"],
}
TARGETS = {"caida": 20, "cotidiana": 20, "trampa": 10}   # por persona y por etiqueta
LABEL_GROUP = {lab: g for g, labs in GROUPS.items() for lab in labs}

MAX_LOST_FRAC = 0.05      # más que esto: la toma se marca como dudosa
MIN_SAMPLES = 2 * HZ      # menos de 2 s no sirve
MIN_HZ = 50


def group_of(label: str) -> str:
    if label in LABEL_GROUP:
        return LABEL_GROUP[label]
    return "caida" if label.startswith("caida_") else "otra"


def _iter_csv_sources(paths: list[Path]):
    """(nombre, texto) de cada CSV de toma en carpetas, archivos o ZIP."""
    for p in paths:
        if p.is_dir():
            for f in sorted(p.rglob("*.csv")):
                yield str(f), f.read_text(encoding="utf-8-sig")
        elif p.suffix.lower() == ".zip":
            with zipfile.ZipFile(p) as zf:
                for name in sorted(zf.namelist()):
                    if name.lower().endswith(".csv"):
                        yield f"{p.name}:{name}", zf.read(name).decode("utf-8-sig")
        elif p.suffix.lower() == ".csv":
            yield str(p), p.read_text(encoding="utf-8-sig")
        else:
            print(f"aviso: {p} no es carpeta, CSV ni ZIP; se ignora", file=sys.stderr)


def _f(x: str):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_take(name: str, text: str) -> list[dict]:
    """Un CSV puede traer una o más tomas (columna take_id). Devuelve una por take_id."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "take_id" not in rows[0] or "ax" not in rows[0]:
        return []  # índice u otro CSV: no es una toma
    by_take: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_take[r["take_id"]].append(r)
    out = []
    for take_id, rs in by_take.items():
        samples, events, states = [], [], []
        for i, r in enumerate(rs):
            if r.get("event"):
                try:
                    data = json.loads(r.get("event_data") or "{}")
                except json.JSONDecodeError:
                    data = {}
                events.append({"event": r["event"], "state": r.get("fall_state", ""), "t_host_ms": _f(r["t_host_ms"]),
                               **data})
                continue
            vals = [_f(r[k]) for k in ("ax", "ay", "az", "gx", "gy", "gz")]
            if any(v is None for v in vals):
                continue
            samples.append((_f(r["seq"]), _f(r["t_host_ms"]), i, vals))
            states.append(r.get("fall_state", ""))
        out.append({"file": name, "take_id": take_id, "participant": rs[0]["participant"], "label": rs[0]["label"],
                    "source": rs[0].get("source", ""), "samples": samples, "events": events,
                    "fw_latched": bool(states) and states[0] == "fall_confirmed"})
    return out


def build_signal(samples: list) -> tuple[np.ndarray, int, int, float | None]:
    """Señal (n, 6) ordenada por seq, con huecos rellenados. Devuelve (señal, perdidas, hueco_max, hz_est)."""
    if not samples:
        return np.zeros((0, 6), np.float32), 0, 0, None
    seqs = [s[0] for s in samples]  # en orden de llegada
    # Un par de líneas desordenadas por el puerto serie se arreglan ordenando por seq. Un salto
    # grande hacia atrás es un reinicio del collar: ahí el seq no sirve y se usa el orden de llegada.
    usable = all(s is not None for s in seqs) and all(b > a - 50 for a, b in zip(seqs, seqs[1:]))
    if usable:
        samples = sorted({s[0]: s for s in samples}.values(), key=lambda s: s[0])  # sin seq repetidos
        seqs = [s[0] for s in samples]
    if not usable:
        ordered = sorted(samples, key=lambda s: (s[1] if s[1] is not None else 0, s[2]))
        sig = np.array([s[3] for s in ordered], np.float32)
        lost, gap_max = 0, 0
    else:
        seq = np.array(seqs, np.int64)
        vals = np.array([s[3] for s in samples], np.float64)
        full = np.arange(seq[0], seq[-1] + 1)
        sig = np.stack([np.interp(full, seq, vals[:, k]) for k in range(6)], 1).astype(np.float32)
        lost = int(len(full) - len(seq))
        gap_max = int(np.diff(seq).max() - 1) if len(seq) > 1 else 0
    t = [s[1] for s in samples if s[1] is not None]
    hz = (len(samples) - 1) / ((t[-1] - t[0]) / 1000) if len(t) > 1 and t[-1] > t[0] else None
    sig[:, :3] = np.clip(sig[:, :3], -ACC_MAX_G, ACC_MAX_G)
    sig[:, 3:] = np.clip(sig[:, 3:], -GYR_MAX_DPS, GYR_MAX_DPS)
    return sig, lost, gap_max, hz


def convert(paths: list[Path]) -> tuple[dict, list[str]]:
    takes, warnings, seen = [], [], set()
    for name, text in _iter_csv_sources(paths):
        for tk in parse_take(name, text):
            if tk["take_id"] in seen:
                warnings.append(f"{tk['take_id']}: repetida ({name}); se usa la primera")
                continue
            seen.add(tk["take_id"])
            sig, lost, gap_max, hz = build_signal(tk["samples"])
            problems = []
            if len(sig) < MIN_SAMPLES:
                problems.append(f"solo {len(sig)} muestras")
            if len(sig) and lost / len(sig) > MAX_LOST_FRAC:
                problems.append(f"{lost} perdidas ({lost / len(sig):.0%})")
            if hz is not None and hz < MIN_HZ:
                problems.append(f"{hz:.0f} Hz (¿sin modo debug o por cable directo?)")
            if tk["fw_latched"]:
                problems.append("el collar arrancó trabado en fall_confirmed (faltó el reset): "
                                "lo que hizo el firmware en esta toma no cuenta")
            if group_of(tk["label"]) == "otra":
                problems.append(f"etiqueta desconocida '{tk['label']}'")
            if problems:
                warnings.append(f"{tk['take_id']}: " + ", ".join(problems))
            if len(sig) < MIN_SAMPLES:
                continue
            takes.append({**tk, "sig": sig, "lost": lost, "gap_max": gap_max, "hz": hz})
    takes.sort(key=lambda t: t["take_id"])
    if not takes:
        return {}, warnings
    offsets = np.zeros(len(takes) + 1, np.int64)
    offsets[1:] = np.cumsum([len(t["sig"]) for t in takes])
    fw_conf = [int(any(e["event"] == "fall_confirmed" for e in t["events"])) for t in takes]
    data = {
        "sig_flat": np.concatenate([t["sig"] for t in takes]).astype(np.float32),
        "offsets": offsets,
        "take_id": np.array([t["take_id"] for t in takes]),
        "participant": np.array([t["participant"] for t in takes]),
        "label": np.array([t["label"] for t in takes]),
        "group": np.array([group_of(t["label"]) for t in takes]),
        "is_fall": np.array([int(group_of(t["label"]) == "caida") for t in takes], np.int8),
        "source_file": np.array([t["file"] for t in takes]),
        "firmware_confirmed": np.array(fw_conf, np.int8),
        "firmware_ai_fall": np.array([int(any(e["event"] == "ai_fall" for e in t["events"])) for t in takes],
                                     np.int8),
        "firmware_latched": np.array([int(t["fw_latched"]) for t in takes], np.int8),
        "firmware_events": np.array([json.dumps(t["events"], ensure_ascii=False) for t in takes]),
        "lost": np.array([t["lost"] for t in takes], np.int64),
        "gap_max": np.array([t["gap_max"] for t in takes], np.int64),
        "duration_s": np.array([len(t["sig"]) / HZ for t in takes]),
        "hz_est": np.array([t["hz"] if t["hz"] is not None else np.nan for t in takes]),
        "hz": np.array(HZ),
    }
    return data, warnings


def load(path) -> list[dict]:
    """Abre el .npz y devuelve una lista de tomas (dict con 'sig' y metadatos)."""
    d = np.load(path)
    off = d["offsets"]
    keys = [k for k in d.files if k not in ("sig_flat", "offsets", "hz")]
    return [{"sig": d["sig_flat"][off[i]:off[i + 1]], **{k: d[k][i].item() for k in keys}}
            for i in range(len(off) - 1)]


def report(data: dict) -> str:
    lines = []
    parts = sorted(set(data["participant"].tolist()))
    cnt = Counter(zip(data["participant"].tolist(), data["label"].tolist()))
    lines.append(f"{len(data['take_id'])} tomas de {len(parts)} personas, "
                 f"{data['duration_s'].sum() / 60:.1f} min de señal, "
                 f"{int(data['lost'].sum())} muestras perdidas en total")
    fw = data["firmware_confirmed"]
    lines.append(f"El collar confirmó caída en {int(fw[data['is_fall'] == 1].sum())} de {int(data['is_fall'].sum())} "
                 f"caídas y en {int(fw[data['is_fall'] == 0].sum())} de {int((data['is_fall'] == 0).sum())} no caídas")
    header = "etiqueta".ljust(18) + "".join(p[:8].rjust(9) for p in parts) + "   meta"
    lines.append("")
    lines.append(header)
    for g, labs in GROUPS.items():
        for lab in labs:
            row = lab.ljust(18)
            for p in parts:
                n = cnt.get((p, lab), 0)
                mark = "" if n >= TARGETS[g] else "*"
                row += f"{n}{mark}".rjust(9)
            lines.append(row + f"   {TARGETS[g]}")
    others = sorted({lab for lab in data["label"].tolist() if group_of(lab) == "otra"})
    for lab in others:
        lines.append(lab.ljust(18) + "".join(str(cnt.get((p, lab), 0)).rjust(9) for p in parts) + "   (desconocida)")
    lines.append("* = por debajo de la meta del plan de datos")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", nargs="+", type=Path, help="carpetas, CSV o ZIP con las tomas del grabador")
    ap.add_argument("--out", type=Path, default=Path("convertido/propio_100hz.npz"))
    ap.add_argument("--report", action="store_true", help="tomas por persona y etiqueta contra la meta")
    args = ap.parse_args(argv)
    data, warnings = convert(args.src)
    for w in warnings:
        print("aviso:", w, file=sys.stderr)
    if not data:
        sys.exit("no se encontró ninguna toma válida")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.out, **data)
    print(f"Guardado {args.out}: {len(data['take_id'])} tomas")
    if args.report:
        print()
        print(report(data))


if __name__ == "__main__":
    main()
