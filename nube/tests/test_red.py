"""
Pruebas de la red convolucional (guardlife_ai/cnn.py), sin MindSpore y sin dataset.

  1. cnn.json carga y la inferencia en numpy da una probabilidad válida.
  2. La entrada no depende de cómo esté montado el sensor: rotar la ventana no cambia el resultado.
  3. Una caída sintética (caída libre, golpe, queda acostada) da más que un golpe sin caída.
  4. La ventana se alinea al impacto aunque llegue con otro `pre` o más corta.
  5. El promedio (árboles + red) es el promedio, y GUARDLIFE_MODEL elige el modelo de la nube.
  6. analyze_window_message con cada modelo sobre una línea "window" como la del Master.

La equivalencia exacta numpy vs MindSpore la verifica el entrenamiento
(train_cnn_mindspore.py) al exportar.

Uso: python nube/tests/test_red.py
"""
import base64
import json
import os
import sys
from pathlib import Path

import numpy as np

NUBE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NUBE))

import guardlife_ai  # noqa: E402
from guardlife_ai import analyze_window_message, load_model  # noqa: E402
from guardlife_ai.cnn import DEFAULT_CNN, CnnModel, EnsembleModel, align_window, channels  # noqa: E402
from guardlife_ai.predictor import FallModel  # noqa: E402

results = {}


def check(name, ok, detail=""):
    results[name] = bool(ok)
    print(f"[{'OK' if ok else 'FALLA'}] {name} {detail}")


def synthetic(fall: bool, seed=0) -> np.ndarray:
    """Ventana de 400 muestras a 100 Hz, impacto en la 150."""
    rng = np.random.default_rng(seed)
    w = np.zeros((400, 6))
    w[:, 2] = 1.0
    if fall:
        w[105:140, 2] = 0.25                      # caída libre ~0,35 s
        w[140:150, :3] = [0.6, 0.0, 0.6]
        w[150:153, :3] = [3.0, 1.0, 2.5]          # golpe
        w[155:, :3] = [1.0, 0.0, 0.05]            # queda acostada: gravedad en x
        w[130:175, 3:] = [180.0, 60.0, 40.0]      # giro
    else:
        w[150:153, :3] = [0.3, 0.2, 2.6]          # golpe (sentarse fuerte) y sigue igual
        w[146:160, 3:] = [40.0, 10.0, 5.0]
    w[:, :3] += rng.normal(0, 0.02, (400, 3))
    w[:, 3:] += rng.normal(0, 2.0, (400, 3))
    return w


def rotation(seed):
    q, _ = np.linalg.qr(np.random.default_rng(seed).normal(size=(3, 3)))
    return q * np.sign(np.linalg.det(q))


def window_line(sig: np.ndarray, pre=150, outcome="fall_confirmed") -> dict:
    counts = np.concatenate([np.round(sig[:, :3] * 4096), np.round(sig[:, 3:] * 65.5)], 1)
    counts = np.clip(counts, -32768, 32767).astype("<i2")
    return {"type": "window", "id": 1, "impact_ts_ms": 1000, "outcome": outcome, "hz": 100, "pre": pre,
            "n": len(sig), "accel_lsb_per_g": 4096, "gyro_lsb_per_dps": 65.5,
            "data": base64.b64encode(counts.tobytes()).decode()}


def main():
    if not DEFAULT_CNN.exists():
        print("[--] no hay guardlife_ai/cnn.json (entrenar con train_cnn_mindspore.py); se saltea")
        sys.exit(0)
    m = CnnModel()
    fall, adl = synthetic(True), synthetic(False)
    pf, pa = m.predict_window(fall, 150), m.predict_window(adl, 150)
    check("cnn.json carga y da probabilidades", 0 <= pa <= 1 and 0 <= pf <= 1,
          f"(entrenada {m.spec.get('trained_at')}, {m.spec.get('framework')})")
    check("caída sintética > golpe sin caída", pf > pa, f"({pf:.2f} vs {pa:.2f})")

    diffs = []
    for k in range(5):
        R = rotation(k)
        rot = np.concatenate([fall[:, :3] @ R.T, fall[:, 3:] @ R.T], 1)
        diffs.append(abs(m.predict_window(rot, 150) - pf))
    check("rotar el sensor no cambia el resultado", max(diffs) < 1e-4, f"(dif. máx {max(diffs):.1e})")
    ch = channels(fall)
    check("canales: 4 x 200 (50 Hz)", ch.shape == (4, 200))

    shifted = np.concatenate([np.repeat(fall[:1], 30, 0), fall])[:400]
    al = align_window(shifted, 180)
    check("alinea el impacto con otro pre", np.allclose(al[:370], fall[:370]) and np.allclose(al[370:], fall[369]))
    short = fall[:330]
    check("ventana más corta: completa con el borde", align_window(short, 150).shape == (400, 6))

    trees = FallModel()
    ens = EnsembleModel([trees, m])
    pe = ens.predict_window(fall, 150)
    check("promedio = media de árboles y red", abs(pe - (trees.predict_window(fall, 150) + pf) / 2) < 1e-12)

    kinds = {}
    for kind in ("arboles", "red", "promedio"):
        kinds[kind] = type(load_model(kind)).__name__
    check("GUARDLIFE_MODEL elige el modelo", kinds == {"arboles": "FallModel", "red": "CnnModel",
                                                      "promedio": "EnsembleModel"}, str(kinds))
    try:
        load_model("otro")
        check("modelo desconocido -> error claro", False)
    except ValueError:
        check("modelo desconocido -> error claro", True)

    line = window_line(fall)
    out = {}
    for kind in ("arboles", "red", "promedio"):
        os.environ["GUARDLIFE_MODEL"] = kind
        guardlife_ai._MODEL = None
        out[kind] = analyze_window_message(json.dumps(line))
    os.environ.pop("GUARDLIFE_MODEL", None)
    guardlife_ai._MODEL = None
    check("analyze_window_message con los tres modelos",
          all(r["error"] is None and r["decision"]["probability"] is not None for r in out.values()),
          ", ".join(f"{k} {r['decision']['probability']:.2f}" for k, r in out.items()))

    ok = all(results.values())
    print(f"\nRESULTADO: {'OK' if ok else 'HAY FALLAS'} ({sum(results.values())}/{len(results)})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
