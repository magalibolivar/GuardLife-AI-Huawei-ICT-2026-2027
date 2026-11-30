"""
Máquina de estados del collar vs. modelo de IA, sobre FallAllD (sensor del cuello).

Compara, ensayo por ensayo:
  A. Máquina de estados sola (el firmware actual).
  B. Híbrido "verificador": la máquina confirma y el modelo puede descartar.
     Es lo que propone el doc de GuardLife AI.
  C. Híbrido "disparador": la máquina detecta caída libre + impacto y el modelo
     decide en lugar de la etapa de confirmación (quietud, inclinación, giro).

Todo con dos rangos de giroscopio: ±500 °/s (configuración actual del MPU-6050)
y ±2000 °/s.

Validación: dejando una persona afuera por vez (leave-one-subject-out). El
modelo nunca se evalúa con alguien que vio en el entrenamiento.

Las variables del modelo no dependen de la orientación del sensor (módulos,
ángulos relativos), así que el resultado vale aunque el MPU del collar esté
montado distinto que el de FallAllD.

Uso: python evaluate_fallalld.py fallalld_neck_full_100hz.npz
"""

from __future__ import annotations

import json
import sys
import time

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.model_selection import LeaveOneGroupOut

import state_machine as SM

HZ = 100
PRE, POST = int(1.5 * HZ), int(2.5 * HZ)      # ventana que manda el collar
FALL_CENTER = 10 * HZ                          # FallAllD centra el impacto en el segundo 10
FALL_TOL = int(2.5 * HZ)                       # un candidato a ±2,5 s de ahí es "la caída"
THRESHOLD = 0.5

FEATURES = [
    "svm_max", "svm_min_pre", "svm_mean_pre", "svm_std_pre", "ff_samples", "ff_longest",
    "svm_mean_post", "svm_std_post", "still_frac_post", "jerk_max",
    "gyro_max", "gyro_mean_pre", "gyro_mean_post", "gyro_std_post",
    "tilt_post", "sm_peak_svm", "sm_peak_gyro", "sm_tilt", "sm_still",
]


def _window(x: np.ndarray, start: int, end: int) -> np.ndarray:
    """Recorte con relleno por borde si la ventana se sale del ensayo."""
    idx = np.clip(np.arange(start, end), 0, len(x) - 1)
    return x[idx]


def _longest_run(mask: np.ndarray) -> int:
    best = run = 0
    for m in mask:
        run = run + 1 if m else 0
        best = max(best, run)
    return best


def features(sig: np.ndarray, c: SM.Candidate) -> list[float]:
    i = c.impact_idx
    w = _window(sig, i - PRE, i + POST)
    acc, gyr = w[:, :3], w[:, 3:]
    svm = np.sqrt((acc ** 2).sum(1))
    gm = np.sqrt((gyr ** 2).sum(1))
    pre_s, post_s = svm[:PRE], svm[PRE:]
    late = slice(PRE + 50, PRE + POST)          # desde 0,5 s después del impacto
    ff = pre_s < 0.6
    post_vec = acc[late].mean(0)
    cosang = float(np.dot(c.baseline_vec, post_vec) / (np.linalg.norm(post_vec) + 1e-9))
    tilt = float(np.degrees(np.arccos(np.clip(cosang, -1, 1))))
    return [
        svm.max(), pre_s.min(), pre_s.mean(), pre_s.std(), ff.sum(), _longest_run(ff),
        post_s.mean(), post_s.std(), float(np.mean(np.abs(svm[late] - 1) <= 0.15)),
        float(np.abs(np.diff(svm)).max() * HZ),
        gm.max(), gm[:PRE].mean(), gm[late].mean(), gm[late].std(),
        tilt, c.peak_impact_svm_g, c.peak_gyro_dps, c.tilt_change_deg, c.still_fraction,
    ]


def metrics(y: np.ndarray, p: np.ndarray) -> dict:
    tp = int(((p == 1) & (y == 1)).sum()); fn = int(((p == 0) & (y == 1)).sum())
    fp = int(((p == 1) & (y == 0)).sum()); tn = int(((p == 0) & (y == 0)).sum())
    rec = tp / (tp + fn) if tp + fn else 0.0
    prec = tp / (tp + fp) if tp + fp else 0.0
    spec = tn / (tn + fp) if tn + fp else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return dict(recall=rec, precision=prec, specificity=spec, f1=f1, tp=tp, fn=fn, fp=fp, tn=tn)


def evaluate(sig_all, subjects, activity, gyro_range):
    sig_all = sig_all.copy()
    sig_all[:, :, 3:] = np.clip(sig_all[:, :, 3:], -gyro_range, gyro_range)
    y_trial = ((activity >= 101) & (activity <= 135)).astype(int)

    # A: firmware tal cual
    sm_conf = np.zeros(len(sig_all), int)
    sm_conf_cand = {}
    for t, s in enumerate(sig_all):
        r = SM.run(s, HZ, stop_on_confirm=True)
        sm_conf[t] = int(r.confirmed)
        if r.confirmed:
            sm_conf_cand[t] = next(c for c in r.candidates if c.confirmed)

    # Todos los impactos (para entrenar el modelo y para C)
    X, yc, gc, tc, cand_of = [], [], [], [], []
    for t, s in enumerate(sig_all):
        for c in SM.run(s, HZ, stop_on_confirm=False).candidates:
            X.append(features(s, c))
            is_the_fall = y_trial[t] == 1 and abs(c.impact_idx - FALL_CENTER) <= FALL_TOL
            yc.append(int(is_the_fall)); gc.append(subjects[t]); tc.append(t); cand_of.append(c.impact_idx)
    X, yc, gc, tc, cand_of = map(np.asarray, (X, yc, gc, tc, cand_of))

    # Probabilidad fuera de muestra para cada candidato (una persona afuera por vez)
    prob = np.zeros(len(X))
    for tr, te in LeaveOneGroupOut().split(X, yc, gc):
        m = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=15,
                                           class_weight="balanced", random_state=0)
        m.fit(X[tr], yc[tr])
        prob[te] = m.predict_proba(X[te])[:, 1]

    # C: el modelo decide sobre cualquier impacto detectado
    pred_c = np.zeros(len(sig_all), int)
    for t in np.unique(tc[prob >= THRESHOLD]):
        pred_c[t] = 1

    # B: la máquina confirma y el modelo verifica ese mismo impacto
    pred_b = np.zeros(len(sig_all), int)
    for t, c in sm_conf_cand.items():
        k = np.where((tc == t) & (cand_of == c.impact_idx))[0]
        if len(k) and prob[k[0]] >= THRESHOLD:
            pred_b[t] = 1

    # Techo del disparador: ensayos de caída en los que hubo al menos un impacto
    trigger_recall = float(np.mean([t in set(tc) for t in np.where(y_trial == 1)[0]]))

    # Importancia simple: ganancia de la clase en un modelo con todo (orientativo)
    full = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=15,
                                          class_weight="balanced", random_state=0).fit(X, yc)
    return {
        "gyro_range_dps": gyro_range,
        "trials": int(len(sig_all)), "falls": int(y_trial.sum()), "adl": int((1 - y_trial).sum()),
        "candidates": int(len(X)),
        "trigger_recall": trigger_recall,
        "A_state_machine": metrics(y_trial, sm_conf),
        "B_hybrid_verifier": metrics(y_trial, pred_b),
        "C_hybrid_trigger": metrics(y_trial, pred_c),
        "_model": full,
        "_X": X, "_y": yc,
    }


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "fallalld_neck_full_100hz.npz"
    d = np.load(path)
    sig, subj, act = d["sig"], d["subject"], d["activity"]
    out = {}
    for rng in (500, 2000):
        t0 = time.time()
        r = evaluate(sig, subj, act, rng)
        out[rng] = r
        print(f"\n=== Giroscopio ±{rng} °/s  ({time.time() - t0:.0f} s) ===")
        print(f"Ensayos {r['trials']} ({r['falls']} caídas, {r['adl']} cotidianas), "
              f"{r['candidates']} impactos detectados; la caída libre + impacto se detecta en "
              f"{r['trigger_recall']:.1%} de las caídas")
        for k in ("A_state_machine", "B_hybrid_verifier", "C_hybrid_trigger"):
            m = r[k]
            print(f"  {k:18s} recall {m['recall']:.1%}  precision {m['precision']:.1%}  "
                  f"especificidad {m['specificity']:.1%}  F1 {m['f1']:.3f}  "
                  f"(TP {m['tp']} FN {m['fn']} FP {m['fp']} TN {m['tn']})")
    json.dump({str(k): {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in out.items()},
              open("results_fallalld.json", "w"), indent=2)
    print("\nGuardado en results_fallalld.json")


if __name__ == "__main__":
    main()
