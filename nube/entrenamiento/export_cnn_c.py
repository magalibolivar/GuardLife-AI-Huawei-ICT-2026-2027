"""
Exporta la red de MindSpore (cnn.json) a un header de C para que corra DENTRO del collar.

  python nube/entrenamiento/export_cnn_c.py            # usa nube/guardlife_ai/cnn.json
  python nube/entrenamiento/export_cnn_c.py --cnn otra/cnn.json

Escribe pulsera/main/edge_ai_weights.h. Correrlo cada vez que se reentrena la red, y
después tests_host/test_edge_ai.py para verificar que el C da lo mismo que numpy.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CNN = ROOT / "nube" / "guardlife_ai" / "cnn.json"
DEFAULT_OUT = ROOT / "pulsera" / "main" / "edge_ai_weights.h"

# Forma que espera edge_ai.c (si cambia la arquitectura, hay que cambiar el C también).
SHAPES = {
    "conv1.w": (8, 4, 7), "conv1.b": (8,),
    "conv2.w": (16, 8, 5), "conv2.b": (16,),
    "conv3.w": (16, 16, 5), "conv3.b": (16,),
    "fc1.w": (16, 32), "fc1.b": (16,),
    "fc2.w": (1, 16), "fc2.b": (1,),
}


def c_array(name: str, values: np.ndarray) -> str:
    flat = [f"{float(v):.9g}f" for v in np.asarray(values, np.float32).ravel()]
    rows = [", ".join(flat[i:i + 8]) for i in range(0, len(flat), 8)]
    body = ",\n    ".join(rows)
    return f"static const float {name}[{len(flat)}] = {{\n    {body},\n}};\n"


def export(cnn_path: Path, out_path: Path) -> dict:
    spec = json.loads(cnn_path.read_text(encoding="utf-8"))
    if spec.get("format") != "guardlife-cnn-v1":
        raise SystemExit("cnn.json no es guardlife-cnn-v1")
    params = {k: np.asarray(v, np.float32) for k, v in spec["params"].items()}
    for k, shape in SHAPES.items():
        if params[k].shape != shape:
            raise SystemExit(f"{k} tiene forma {params[k].shape}, edge_ai.c espera {shape}")
    n_params = int(sum(p.size for p in params.values()))
    v = spec.get("validation_loso", {})
    parts = [
        "/*\n",
        " * GENERADO por nube/entrenamiento/export_cnn_c.py a partir de nube/guardlife_ai/cnn.json.\n",
        " * No editar a mano: reentrenar la red y volver a exportar.\n",
        f" * Entrenada: {spec.get('trained_at')} con {spec.get('framework')}\n",
        f" * Datos: {spec.get('training_data')}\n",
        f" * Validación LOSO (solo la red): recall {v.get('recall')}, precisión {v.get('precision')}\n",
        f" * Parámetros: {n_params} ({n_params * 4} bytes en flash)\n",
        " */\n#pragma once\n\n",
        f"#define EDGE_AI_WEIGHTS_TRAINED_AT \"{spec.get('trained_at')}\"\n",
        f"#define EDGE_AI_WEIGHTS_PARAMS {n_params}\n",
        f"#define EDGE_AI_DEFAULT_THRESHOLD {float(spec['threshold']):.6g}f\n\n",
        c_array("EDGE_AI_NORM_MEAN", np.asarray(spec["norm_mean"])),
        c_array("EDGE_AI_NORM_STD", np.asarray(spec["norm_std"])),
    ]
    for k in SHAPES:
        parts.append(c_array("EDGE_AI_" + k.replace(".", "_").upper(), params[k]))
    out_path.write_text("".join(parts), encoding="utf-8")
    return {"out": str(out_path), "params": n_params, "trained_at": spec.get("trained_at")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cnn", type=Path, default=DEFAULT_CNN)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    a = ap.parse_args(argv)
    print(export(a.cnn, a.out))


if __name__ == "__main__":
    main()
