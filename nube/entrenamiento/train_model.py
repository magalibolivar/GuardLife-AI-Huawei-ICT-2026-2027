"""
Entrena el modelo de GuardLife AI y lo exporta a guardlife_ai/model.json.

1. Arma ventanas exactamente como las manda el collar: la máquina de estados
   (modelo/state_machine.py, verificada contra el firmware) detecta caída
   libre + impacto, se recorta 1,5 s antes y 2,5 s después, y la señal se pasa
   a cuentas int16 (±8 g, ±500 °/s) y de vuelta, como hace el Master.
2. Valida dejando una persona afuera por vez (nunca evalúa con alguien que vio).
3. Entrena con todos los datos, exporta los árboles a JSON y verifica que el
   evaluador sin scikit-learn (guardlife_ai/predictor.py) dé lo mismo.

Uso:
  python entrenamiento/train_model.py ../dataset/convertido/fallalld_neck_full_100hz.npz \\
      --state-machine ../modelo
  # sumando tomas propias (dataset/propio_to_guardlife.py):
  python entrenamiento/train_model.py ../dataset/convertido/fallalld_neck_full_100hz.npz \\
      --propio ../dataset/convertido/propio_100hz.npz --state-machine ../modelo

Con tomas propias, la validación sigue dejando una persona afuera por vez (las de
FallAllD y las nuestras), y además se informa aparte el resultado sobre nuestras tomas.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from guardlife_ai.cnn import align_window  # noqa: E402
from guardlife_ai.features import FEATURES, window_features  # noqa: E402
from guardlife_ai.predictor import FallModel  # noqa: E402

HZ, PRE, POST = 100, 150, 250
ACC_LSB, GYR_LSB = 4096.0, 65.5
FALL_CENTER, FALL_TOL = 10 * HZ, int(2.5 * HZ)   # FallAllD centra el impacto en el segundo 10
THRESHOLD = 0.5
WARMUP_PAD_S = 2.5   # tomas propias: reposo agregado al principio para que la máquina termine el warmup
PARAMS = dict(max_iter=200, learning_rate=0.05, max_leaf_nodes=15, class_weight="balanced", random_state=0)


def as_collar_window(sig: np.ndarray, impact: int) -> tuple[np.ndarray, int]:
    """Recorta y cuantiza igual que window_capture.c + window_reassembly.c."""
    start = max(0, impact - PRE)
    seg = sig[start:min(len(sig), impact + POST)].astype(np.float32)
    acc = np.clip(np.round(seg[:, :3] * np.float32(ACC_LSB)), -32768, 32767) / ACC_LSB
    gyr = np.clip(np.round(seg[:, 3:] * np.float32(GYR_LSB)), -32768, 32767) / GYR_LSB
    return np.concatenate([acc, gyr], 1).astype(np.float64), impact - start


def windows_fallalld(npz: Path, SM) -> dict:
    """Ventanas de FallAllD: cada impacto que detecta la máquina; es caída si cae cerca del segundo 10."""
    d = np.load(npz)
    sig_all = d["sig"].copy()
    sig_all[:, :, 3:] = np.clip(sig_all[:, :, 3:], -500, 500)   # MPU-6050 a ±500 °/s
    subj, act = d["subject"], d["activity"]
    y_trial = ((act >= 101) & (act <= 135)).astype(int)
    X, W, y, g, t_of = [], [], [], [], []
    collar = np.zeros(len(sig_all), int)
    for t, s in enumerate(sig_all):
        cands = SM.run(s, HZ, stop_on_confirm=False).candidates
        collar[t] = int(any(c.confirmed for c in cands))  # lo que haría el collar solo
        for c in cands:
            w, pre = as_collar_window(s, c.impact_idx)
            if len(w) < PRE + POST or pre < 60:
                continue
            X.append(window_features(w, pre)); W.append(align_window(w, pre))
            y.append(int(y_trial[t] == 1 and abs(c.impact_idx - FALL_CENTER) <= FALL_TOL))
            g.append(f"fallalld:{subj[t]}"); t_of.append(t)
    return {"X": np.asarray(X).reshape(-1, len(FEATURES)), "W": np.asarray(W, np.float32).reshape(-1, 400, 6),
            "y": np.asarray(y, int), "g": np.asarray(g),
            "t": np.asarray(t_of, int), "y_trial": y_trial, "n_trials": len(sig_all), "collar_trial": collar,
            "desc": f"FallAllD cuello, {len(sig_all)} ensayos, {len(set(subj))} personas"}


def pad_warmup(sig: np.ndarray) -> tuple[np.ndarray, int]:
    """Agrega reposo al principio (el promedio de los primeros 0,3 s) para que la máquina de
    estados termine el warmup antes de que empiece la toma, como el collar que ya venía andando."""
    n = int(WARMUP_PAD_S * HZ)
    rest = np.repeat(sig[: max(1, int(0.3 * HZ))].mean(0, keepdims=True), n, 0)
    rest[:, 3:] = 0.0
    return np.concatenate([rest, sig]).astype(sig.dtype), n


def windows_propio(npz: Path, SM) -> dict:
    """Ventanas de las tomas propias. En una toma de caída, la caída es el impacto más fuerte;
    los demás impactos de la toma cuentan como no caída."""
    sys.path.insert(0, str(HERE.parent.parent / "dataset"))
    sys.path.insert(0, str(HERE))  # en el paquete de ModelArts el conversor va al lado
    from propio_to_guardlife import load  # noqa: E402

    takes = load(npz)
    X, W, y, g, t_of, cand = [], [], [], [], [], []
    collar = np.zeros(len(takes), int)
    for t, tk in enumerate(takes):
        s, _ = pad_warmup(tk["sig"])
        cs = SM.run(s, HZ, stop_on_confirm=False).candidates
        collar[t] = int(any(c.confirmed for c in cs))
        main_idx = max(range(len(cs)), key=lambda i: cs[i].peak_impact_svm_g) if cs and tk["is_fall"] else -1
        for i, c in enumerate(cs):
            w, pre = as_collar_window(s, c.impact_idx)
            if len(w) < PRE + POST:  # impacto pegado al final de la toma: se completa repitiendo el borde
                w = np.concatenate([w, np.repeat(w[-1:], PRE + POST - len(w), 0)])
            X.append(window_features(w, pre)); W.append(align_window(w, pre))
            y.append(int(i == main_idx)); g.append(f"propio:{tk['participant']}"); t_of.append(t)
            cand.append(c)
    return {"X": np.asarray(X).reshape(-1, len(FEATURES)), "W": np.asarray(W, np.float32).reshape(-1, 400, 6),
            "y": np.asarray(y, int), "g": np.asarray(g),
            "t": np.asarray(t_of, int), "y_trial": np.array([tk["is_fall"] for tk in takes], int),
            "n_trials": len(takes), "takes": takes, "cand": cand, "collar_trial": collar,
            "desc": f"tomas propias, {len(takes)} tomas, {len({tk['participant'] for tk in takes})} personas"}


def loso_prob(X, y, g) -> np.ndarray:
    """Probabilidad fuera de muestra de cada ventana, dejando una persona afuera por vez.
    NaN donde no se pudo entrenar (sin ejemplos de las dos clases)."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.model_selection import LeaveOneGroupOut

    prob = np.full(len(X), np.nan)
    for tr, te in LeaveOneGroupOut().split(X, y, g):
        if len(set(y[tr])) < 2:
            continue
        prob[te] = HistGradientBoostingClassifier(**PARAMS).fit(X[tr], y[tr]).predict_proba(X[te])[:, 1]
    return prob


def trial_predictions(prob, t_of, n_trials, threshold=THRESHOLD) -> np.ndarray:
    pred = np.zeros(n_trials, int)
    pred[np.unique(t_of[np.nan_to_num(prob, nan=0.0) >= threshold])] = 1
    return pred


def policy_predictions(prob, t_of, n_trials, collar_trial, threshold=THRESHOLD) -> np.ndarray:
    """Política del sistema (guardlife_ai/policy.py): lo que confirma el collar avisa siempre,
    y la IA suma las ventanas que el collar descartó pero el modelo ve como caída."""
    return np.maximum(trial_predictions(prob, t_of, n_trials, threshold), np.asarray(collar_trial, int))


def metrics(y, p):
    tp = int(((p == 1) & (y == 1)).sum()); fn = int(((p == 0) & (y == 1)).sum())
    fp = int(((p == 1) & (y == 0)).sum()); tn = int(((p == 0) & (y == 0)).sum())
    rec = tp / (tp + fn) if tp + fn else 0.0
    prec = tp / (tp + fp) if tp + fp else 0.0
    return dict(recall=round(rec, 4), precision=round(prec, 4),
                f1=round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0,
                tp=tp, fn=fn, fp=fp, tn=tn)


def export_model(model, extra: dict) -> dict:
    trees = []
    for it in model._predictors:               # un árbol por iteración (clasificación binaria)
        n = it[0].nodes
        trees.append({
            "value": n["value"].tolist(), "feature_idx": n["feature_idx"].tolist(),
            "num_threshold": n["num_threshold"].tolist(),
            "missing_go_to_left": n["missing_go_to_left"].astype(int).tolist(),
            "left": n["left"].tolist(), "right": n["right"].tolist(), "is_leaf": n["is_leaf"].astype(int).tolist(),
        })
    if any(it[0].nodes["is_categorical"].any() for it in model._predictors):
        raise ValueError("el evaluador no soporta variables categóricas")
    return {"format": "guardlife-hgb-v1", "features": FEATURES, "threshold": THRESHOLD,
            "baseline": float(np.ravel(model._baseline_prediction)[0]), "trees": trees, **extra}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("npz", type=Path)
    ap.add_argument("--state-machine", type=Path, required=True, help="carpeta con state_machine.py")
    ap.add_argument("--propio", type=Path, action="append", default=[],
                    help="npz de tomas propias (dataset/propio_to_guardlife.py); se puede repetir")
    ap.add_argument("--out", type=Path, default=HERE.parent / "guardlife_ai" / "model.json")
    args = ap.parse_args()
    sys.path.insert(0, str(args.state_machine))
    import state_machine as SM
    from sklearn.ensemble import HistGradientBoostingClassifier

    parts = [windows_fallalld(args.npz, SM)] + [windows_propio(p, SM) for p in args.propio]
    X = np.concatenate([p["X"] for p in parts])
    y = np.concatenate([p["y"] for p in parts])
    g = np.concatenate([p["g"] for p in parts])
    print(f"{len(X)} ventanas ({y.sum()} de caída): " + "; ".join(p["desc"] for p in parts))

    prob = loso_prob(X, y, g)
    validation, start_i = {}, 0
    for k, p in enumerate(parts):
        sl = slice(start_i, start_i + len(p["X"]))
        start_i += len(p["X"])
        m = metrics(p["y_trial"], policy_predictions(prob[sl], p["t"], p["n_trials"], p["collar_trial"]))
        m_model = metrics(p["y_trial"], trial_predictions(prob[sl], p["t"], p["n_trials"]))
        name = "fallalld" if k == 0 else f"propio_{k}"
        validation[name] = m
        print(f"Validación dejando una persona afuera, {p['desc']} (por ensayo):")
        print("  con la política del sistema (collar o IA):", m)
        print("  si decidiera solo el modelo:              ", m_model)

    model = HistGradientBoostingClassifier(**PARAMS).fit(X, y)
    spec = export_model(model, {
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "training_data": "; ".join(p["desc"] for p in parts) + f"; {len(X)} ventanas",
        "validation_loso": validation["fallalld"] if len(parts) == 1 else validation,
        "window": {"hz": HZ, "pre": PRE, "post": POST, "accel_lsb_per_g": ACC_LSB, "gyro_lsb_per_dps": GYR_LSB},
    })
    args.out.write_text(json.dumps(spec), encoding="utf-8")

    fm = FallModel(args.out)
    mine = np.array([fm.predict_proba_features(x) for x in X])
    diff = float(np.abs(mine - model.predict_proba(X)[:, 1]).max())
    print(f"Exportado a {args.out} ({args.out.stat().st_size // 1024} KB). "
          f"Diferencia máxima con scikit-learn: {diff:.2e}")
    if diff > 1e-9:
        sys.exit("el evaluador sin scikit-learn no coincide")


if __name__ == "__main__":
    main()
