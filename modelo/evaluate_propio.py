"""
Evaluación con nuestras tomas: máquina de estados sola contra máquina + modelo.

Es la comparación central para el jurado, con nuestro hardware. Entrada: el .npz de
dataset/propio_to_guardlife.py.

Variantes (todas por toma: una toma de caída cuenta como detectada si hubo alerta):
  A_firmware   lo que hizo el collar de verdad durante la grabación (evento fall_confirmed).
  A            la copia en Python de la máquina de estados sobre la señal grabada.
               Si no coincide con A_firmware, la copia o la grabación tienen un problema.
  C_actual     la política del sistema (guardlife_ai/policy.py): alerta si el collar confirmó o
               si el modelo actual (por defecto, el promedio de los árboles y la red de MindSpore;
               GUARDLIFE_MODEL elige otro) ve una caída en algún impacto. Es lo que haría hoy.
  C_loso       la misma política con árboles reentrenados dejando afuera a la persona evaluada
               (con FallAllD, si se pasa --fallalld, y las tomas propias de los demás).
               Necesita al menos 2 personas.

Métricas: recall, precisión, F1, tasa de alerta por grupo y por etiqueta, falsas alarmas
por hora de actividad cotidiana (tomas que no son caída, sumando su duración) y, para las
caídas que se escapan, en qué etapa fallan.

Uso:
  python evaluate_propio.py ../dataset/convertido/propio_100hz.npz
  python evaluate_propio.py ../dataset/convertido/propio_100hz.npz \\
      --fallalld ../dataset/convertido/fallalld_neck_full_100hz.npz

Escribe results_propio.json y results_propio.md (tablas listas para el documento).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "nube"))
sys.path.insert(0, str(ROOT / "nube" / "entrenamiento"))
sys.path.insert(0, str(ROOT / "dataset"))

import state_machine as SM  # noqa: E402
from guardlife_ai import get_model  # noqa: E402
from propio_to_guardlife import GROUPS  # noqa: E402

GROUP_NAMES = {"caida": "Caídas", "cotidiana": "Actividades cotidianas", "trampa": "Trampas", "otra": "Otras"}
VARIANTS = {"A_firmware": "Máquina de estados (collar, en vivo)", "A": "Máquina de estados (copia en Python)",
            "C_actual": "Collar o IA (modelo actual, entrenado con FallAllD)",
            "C_loso": "Collar o IA (árboles reentrenados, LOSO)"}


def metrics(y, p) -> dict:
    tp = int(((p == 1) & (y == 1)).sum()); fn = int(((p == 0) & (y == 1)).sum())
    fp = int(((p == 1) & (y == 0)).sum()); tn = int(((p == 0) & (y == 0)).sum())
    rec = tp / (tp + fn) if tp + fn else None
    prec = tp / (tp + fp) if tp + fp else None
    f1 = 2 * prec * rec / (prec + rec) if rec and prec else (0.0 if rec is not None and prec is not None else None)
    return {"recall": rec, "precision": prec, "f1": f1, "tp": tp, "fn": fn, "fp": fp, "tn": tn}


def why_missed(tk_sig, SM_) -> str:
    """En qué etapa falla la máquina en una caída que no confirmó."""
    from train_model import pad_warmup
    s, _ = pad_warmup(tk_sig)
    cs = SM_.run(s, 100, stop_on_confirm=False).candidates
    if not cs:
        return "sin caída libre + impacto"
    c = max(cs, key=lambda c: c.peak_impact_svm_g)
    cfg = SM_.Config()
    reasons = []
    if c.still_fraction < cfg.still_min_fraction:
        reasons.append("poca quietud")
    if c.tilt_change_deg < cfg.tilt_change_threshold_deg:
        reasons.append("poca inclinación")
    if c.peak_gyro_dps < cfg.min_impact_gyro_dps:
        reasons.append("poco giro")
    return ", ".join(reasons) or "otro"


def pct(x):
    return "—" if x is None else f"{x * 100:.1f} %".replace(".", ",")


def dec(x, nd=3):
    return "—" if x is None else f"{x:.{nd}f}".replace(".", ",")


def evaluate(propio: Path, fallalld: Path | None, threshold: float | None = None) -> dict:
    from train_model import (loso_prob, pad_warmup, policy_predictions, windows_fallalld,  # noqa: F401
                             windows_propio)

    wp = windows_propio(propio, SM)
    takes = wp["takes"]
    n = len(takes)
    y = wp["y_trial"]
    label = np.array([tk["label"] for tk in takes])
    group = np.array([tk["group"] for tk in takes])
    part = np.array([tk["participant"] for tk in takes])
    dur = np.array([tk["duration_s"] for tk in takes], float)

    latched = np.array([int(tk.get("firmware_latched", 0)) for tk in takes], bool)
    pred = {"A_firmware": np.array([int(tk["firmware_confirmed"]) for tk in takes])}
    a = np.zeros(n, int)
    for i, tk in enumerate(takes):
        s, _ = pad_warmup(tk["sig"])
        a[i] = int(SM.run(s, 100, stop_on_confirm=True).confirmed)
    pred["A"] = a

    model = get_model()
    thr = model.threshold if threshold is None else threshold
    prob_actual = np.array([model.predict_window(w, 150) for w in wp["W"]]) if len(wp["W"]) else np.zeros(0)
    pred["C_actual"] = policy_predictions(prob_actual, wp["t"], n, wp["collar_trial"], thr)

    participants = sorted(set(part.tolist()))
    loso_note = None
    if len(participants) >= 2 or fallalld:
        X, yy, g = wp["X"], wp["y"], wp["g"]
        k0 = 0
        if fallalld:
            wf = windows_fallalld(fallalld, SM)
            X, yy, g = np.concatenate([wf["X"], X]), np.concatenate([wf["y"], yy]), np.concatenate([wf["g"], g])
            k0 = len(wf["X"])
        prob = loso_prob(X, yy, g)[k0:]
        if len(prob) and np.isnan(prob).all():
            loso_note = None
            print("aviso: no se pudo reentrenar (faltan impactos de caída o de no caída en las otras personas); "
                  "probá con --fallalld", file=sys.stderr)
        else:
            pred["C_loso"] = policy_predictions(prob, wp["t"], n, wp["collar_trial"], thr)
            loso_note = ("FallAllD + tomas propias de las otras personas" if fallalld
                         else "solo tomas propias de las otras personas")
            skipped = sorted({wp["g"][i].split(":", 1)[1] for i in np.where(np.isnan(prob))[0]})
            if skipped:
                loso_note += f" (sin modelo para: {', '.join(skipped)}: se cuentan como sin alerta)"

    out = {"takes": n, "participants": participants, "falls": int(y.sum()), "non_falls": int((1 - y).sum()),
           "non_fall_hours": round(float(dur[y == 0].sum()) / 3600, 4), "threshold": thr, "loso_training": loso_note,
           "windows": int(len(wp["X"])), "variants": {}}
    for v, p in pred.items():
        m = metrics(y, p)
        hours = dur[y == 0].sum() / 3600
        m["false_alarms_per_hour"] = round(m["fp"] / hours, 2) if hours > 0 else None
        m["by_group"] = {gname: {"takes": int((group == gname).sum()),
                                 "alert_rate": float(p[group == gname].mean()) if (group == gname).any() else None}
                         for gname in ("caida", "cotidiana", "trampa", "otra") if (group == gname).any()}
        m["by_label"] = {lab: {"takes": int((label == lab).sum()), "alert_rate": float(p[label == lab].mean())}
                         for lab in sorted(set(label.tolist()))}
        m["recall_by_participant"] = {pp: (float(p[(part == pp) & (y == 1)].mean())
                                           if ((part == pp) & (y == 1)).any() else None) for pp in participants}
        out["variants"][v] = m

    agree = (pred["A"] == pred["A_firmware"]) | latched
    out["python_vs_firmware"] = {"agree": int(agree[~latched].sum()), "total": int((~latched).sum()),
                                 "latched_takes": int(latched.sum()),
                                 "disagree_takes": [takes[i]["take_id"] for i in np.where(~agree)[0]][:30]}
    reasons = defaultdict(int)
    for i in np.where((y == 1) & (pred["A"] == 0))[0]:
        for r in why_missed(takes[i]["sig"], SM).split(", "):
            reasons[r] += 1
    out["state_machine_misses"] = dict(reasons)
    fw_ev = sum(len(json.loads(tk["firmware_events"])) for tk in takes)
    out["firmware_events_recorded"] = fw_ev
    return out


def to_markdown(r: dict) -> str:
    L = ["# Evaluación con tomas propias", "",
         f"{r['takes']} tomas de {len(r['participants'])} personas ({r['falls']} caídas, {r['non_falls']} no caídas; "
         f"{dec(r['non_fall_hours'] * 60, 1)} min de actividad que no es caída). Umbral del modelo {dec(r['threshold'], 2)}.", ""]
    if r["firmware_events_recorded"] == 0:
        L += ["> Las tomas no traen eventos del collar: la fila \"collar, en vivo\" no es válida "
              "(¿se grabó sin el collar activo?).", ""]
    L += ["| Variante | Recall | Precisión | F1 | Falsas alarmas | Falsas alarmas por hora |", "|---|---|---|---|---|---|"]
    for v, m in r["variants"].items():
        L.append(f"| {VARIANTS[v]} | {pct(m['recall'])} | {pct(m['precision'])} | {dec(m['f1'])} | {m['fp']} | "
                 f"{dec(m['false_alarms_per_hour'], 1)} |")
    if r["loso_training"]:
        L += ["", f"Modelo reentrenado: dejando afuera a cada persona, con {r['loso_training']}."]
    L += ["", "## Tasa de alerta por etiqueta", "",
          "En caídas es el recall; en lo demás, cuántas veces se avisó sin que hubiera caída.", "",
          "| Etiqueta | Tomas | " + " | ".join(VARIANTS[v] for v in r["variants"]) + " |",
          "|---|---|" + "---|" * len(r["variants"])]
    first = next(iter(r["variants"].values()))
    order = [lab for g in GROUPS.values() for lab in g if lab in first["by_label"]]
    order += [lab for lab in first["by_label"] if lab not in order]
    for lab in order:
        L.append(f"| {lab} | {first['by_label'][lab]['takes']} | "
                 + " | ".join(pct(m["by_label"][lab]["alert_rate"]) for m in r["variants"].values()) + " |")
    L += ["", "## Recall por persona", "", "| Persona | " + " | ".join(VARIANTS[v] for v in r["variants"]) + " |",
          "|---|" + "---|" * len(r["variants"])]
    for pp in r["participants"]:
        L.append(f"| {pp} | " + " | ".join(pct(m["recall_by_participant"][pp]) for m in r["variants"].values()) + " |")
    pf = r["python_vs_firmware"]
    L += ["", "## Controles", "",
          f"- Máquina en Python contra el collar en vivo: coinciden en {pf['agree']} de {pf['total']} tomas."
          + (f" Distintas: {', '.join(pf['disagree_takes'])}." if pf["disagree_takes"] else "")
          + (f" Quedan afuera {pf['latched_takes']} tomas en las que el collar arrancó trabado en "
             "fall_confirmed: ahí la fila \"collar, en vivo\" cuenta de menos." if pf["latched_takes"] else ""),
          "- Caídas que la máquina no confirma, por etapa: "
          + (", ".join(f"{k} {v}" for k, v in r["state_machine_misses"].items()) or "ninguna") + ".",
          "- Una toma corta tiene pocas horas de actividad: las falsas alarmas por hora son una extrapolación. "
          "Para medirlas en serio hace falta usar el collar horas seguidas."]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("propio", type=Path)
    ap.add_argument("--fallalld", type=Path, help="npz de FallAllD para sumar al reentrenamiento (C_loso)")
    ap.add_argument("--threshold", type=float, help="umbral del modelo (por defecto el de model.json)")
    ap.add_argument("--out", type=Path, default=Path("results_propio"))
    args = ap.parse_args(argv)
    r = evaluate(args.propio, args.fallalld, args.threshold)
    md = to_markdown(r)
    args.out.with_suffix(".json").write_text(json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8")
    args.out.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    print(f"Guardado {args.out.with_suffix('.json')} y {args.out.with_suffix('.md')}")


if __name__ == "__main__":
    main()
