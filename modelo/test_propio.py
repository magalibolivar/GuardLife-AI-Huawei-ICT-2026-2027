"""
Prueba del camino de las tomas propias sin tener tomas todavía.

Arma CSV idénticos a los del grabador de la webapp a partir de ensayos de FallAllD
(3 "personas", caídas y actividades con nuestras etiquetas, muestras perdidas por radio,
filas desordenadas, eventos del collar) y verifica:

  1. el conversor (dataset/propio_to_guardlife.py): tomas, orden por seq, relleno de
     huecos, avisos (repetidas, frecuencia baja, etiqueta desconocida), ZIP, índice ignorado;
  2. que la señal convertida sea la original (salvo el redondeo de la webapp);
  3. la evaluación (evaluate_propio.py): variantes, métricas por etiqueta y persona, y que la
     máquina en Python coincida con los eventos "del collar";
  4. el entrenamiento sumando tomas propias (train_model.py --propio).

Uso: python modelo/test_propio.py [npz de FallAllD]
"""

from __future__ import annotations

import csv
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "dataset"))
sys.path.insert(0, str(ROOT / "nube"))
sys.path.insert(0, str(ROOT / "nube" / "entrenamiento"))

import propio_to_guardlife as P  # noqa: E402
import state_machine as SM  # noqa: E402

results = {}
COLS = ["take_id", "participant", "label", "source", "t_host_ms", "seq",
        "ax", "ay", "az", "gx", "gy", "gz", "temp", "fall_state", "event", "event_data"]
FALL_LABELS = ["caida_adelante", "caida_atras", "caida_lateral"]
ADL_LABELS = ["caminar", "sentarse_brusco", "acostarse", "agacharse", "saltar", "escaleras", "correr"]


def check(name, ok, detail=""):
    results[name] = bool(ok)
    print(f"[{'OK' if ok else 'FALLA'}] {name} {detail}")


def make_csv(take_id, participant, label, sig, rng, drop_frac=0.01, shuffle=True, hz=100, fw_confirm=None,
             state="idle"):
    """Una toma como la exporta recorder.js (muestras + eventos del collar)."""
    rows = []
    seq0 = int(rng.integers(1000, 50000))
    keep = np.ones(len(sig), bool)
    if drop_frac:
        keep[rng.choice(np.arange(5, len(sig) - 5), int(drop_frac * len(sig)), replace=False)] = False
    t = 0.0
    for i, s in enumerate(sig):
        t += 1000 / hz + rng.normal(0, 1.5)
        if not keep[i]:
            continue
        rows.append([take_id, participant, label, "serial", f"{t:.1f}", seq0 + i,
                     f"{s[0]:.2f}", f"{s[1]:.2f}", f"{s[2]:.2f}", f"{s[3]:.1f}", f"{s[4]:.1f}", f"{s[5]:.1f}",
                     "31.2", state, "", ""])
    if fw_confirm is not None:
        idx = min(len(rows) - 1, fw_confirm)
        rows.insert(idx, [take_id, participant, label, "serial", rows[idx][4], "", "", "", "", "", "", "", "",
                          "fall_confirmed", "fall_confirmed",
                          json.dumps({"state": "fall_confirmed", "ts_ms": 1234, "impact_svm_g": 3.1})])
    if shuffle:  # el puerto serie a veces entrega un par de líneas fuera de orden
        for _ in range(5):
            a = int(rng.integers(1, len(rows) - 2))
            if rows[a][5] != "" and rows[a + 1][5] != "":
                rows[a], rows[a + 1] = rows[a + 1], rows[a]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COLS)
    w.writerows(rows)
    return out.getvalue(), keep


def build_fake_takes(fallalld_npz: Path, folder: Path, rng) -> dict:
    d = np.load(fallalld_npz)
    sig_all, subj, act = d["sig"], d["subject"], d["activity"]
    sig_all = sig_all.copy()
    sig_all[:, :, 3:] = np.clip(sig_all[:, :, 3:], -500, 500)
    people = {"P01": sorted(set(subj))[0], "P02": sorted(set(subj))[1], "P03": sorted(set(subj))[2]}
    truth = {}
    for code, s_id in people.items():
        idx = np.where(subj == s_id)[0]
        falls = [i for i in idx if 101 <= act[i] <= 135][:12]
        adls = [i for i in idx if act[i] < 101][:14]
        for k, i in enumerate(falls + adls):
            is_fall = 101 <= act[i] <= 135
            label = FALL_LABELS[k % 3] if is_fall else ADL_LABELS[k % len(ADL_LABELS)]
            take_id = f"{code}-{label}-{k:03d}"
            seg = sig_all[i, 400:1600]  # 12 s alrededor del segundo 10, como una toma de la webapp
            seg_r = np.concatenate([np.round(seg[:, :3].astype(np.float64), 2),
                                    np.round(seg[:, 3:].astype(np.float64), 1)], 1)
            # "lo que hizo el collar": la máquina sobre la señal (con el warmup ya hecho)
            from train_model import pad_warmup
            padded, _ = pad_warmup(seg_r.astype(np.float32))
            conf = SM.run(padded, 100, stop_on_confirm=True).confirmed
            text, keep = make_csv(take_id, code, label, seg_r, rng, fw_confirm=600 if conf else None)
            (folder / f"{take_id}_20261201-1000.csv").write_text(text, encoding="utf-8")
            truth[take_id] = {"sig": seg_r, "keep": keep, "is_fall": is_fall, "fw": conf}
    return truth


def main():
    npz = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dataset/convertido/fallalld_neck_full_100hz.npz"
    rng = np.random.default_rng(7)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        tomas = tmp / "tomas"
        tomas.mkdir()
        truth = build_fake_takes(npz, tomas, rng)
        # extras: índice del grabador (se ignora), toma repetida, toma por cable a 10 Hz, etiqueta rara
        (tomas / "indice.csv").write_text("take_id,file,participant\nx,y,z\n", encoding="utf-8")
        first = sorted(tomas.glob("P01-*.csv"))[0]
        zpath = tmp / "mas_tomas.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("dup.csv", first.read_text(encoding="utf-8"))
            slow = np.round(np.tile([[0, 0, 1, 0, 0, 0]], (40, 1)) + rng.normal(0, 0.01, (40, 6)), 2)
            zf.writestr("lento.csv", make_csv("P02-caminar-900", "P02", "caminar", slow, rng, 0, False, hz=10)[0])
            odd = np.round(np.tile([[0, 0, 1, 0, 0, 0]], (500, 1)) + rng.normal(0, 0.01, (500, 6)), 2)
            zf.writestr("raro.csv", make_csv("P03-bailar-001", "P03", "bailar", odd, rng)[0])
            zf.writestr("trabada.csv", make_csv("P01-caminar-900", "P01", "caminar", odd, rng,
                                                state="fall_confirmed")[0])

        data, warns = P.convert([tomas, zpath])
        n_expected = len(truth) + 2  # + etiqueta rara y trabada (la lenta tiene < 2 s y se descarta)
        check("conversor: lee carpeta y ZIP, ignora el índice", len(data["take_id"]) == n_expected,
              f"({len(data['take_id'])} tomas)")
        check("conversor: avisa repetida, frecuencia baja, etiqueta desconocida y collar trabado",
              any("repetida" in w for w in warns) and any("Hz" in w for w in warns)
              and any("desconocida" in w for w in warns) and any("trabado" in w for w in warns)
              and int(data["firmware_latched"].sum()) == 1, f"({len(warns)} avisos)")
        errs, lost_ok = [], True
        tid = data["take_id"].tolist()
        off = data["offsets"]
        for take_id, tr in truth.items():
            i = tid.index(take_id)
            got = data["sig_flat"][off[i]:off[i + 1]]
            exp = tr["sig"]
            kept = tr["keep"]
            first_k, last_k = np.where(kept)[0][[0, -1]]
            exp = exp[first_k:last_k + 1]
            errs.append(float(np.abs(got[kept[first_k:last_k + 1]] - exp[kept[first_k:last_k + 1]]).max()))
            lost_ok &= int(data["lost"][i]) == int((~kept[first_k:last_k + 1]).sum())
        check("conversor: ordena por seq y la señal es la original", max(errs) < 1e-4, f"(error máx {max(errs):.1e})")
        check("conversor: cuenta y rellena las muestras perdidas", lost_ok)
        fw = {t: bool(data["firmware_confirmed"][tid.index(t)]) for t in truth}
        check("conversor: toma los eventos del collar", all(fw[t] == truth[t]["fw"] for t in truth))
        out_npz = tmp / "propio.npz"
        np.savez_compressed(out_npz, **data)
        rep = P.report(data)
        check("reporte por persona y etiqueta contra la meta", "caida_adelante" in rep and "P03" in rep and "*" in rep)

        import evaluate_propio as E
        r0 = E.evaluate(out_npz, None)
        check("evaluación: sin impactos de no caída para entrenar, C_loso no se inventa",
              "C_loso" not in r0["variants"])
        r = E.evaluate(out_npz, npz)
        v = r["variants"]
        check("evaluación: variantes A_firmware, A, C_actual y C_loso", set(v) == {"A_firmware", "A", "C_actual",
                                                                               "C_loso"})
        pf = r["python_vs_firmware"]
        check("evaluación: la máquina en Python coincide con el collar (sin contar la toma trabada)",
              pf["agree"] == pf["total"] and pf["latched_takes"] == 1, str(pf))
        check("evaluación: la IA suma caídas a las del collar (datos de FallAllD)",
              v["C_actual"]["recall"] > v["A"]["recall"] and v["C_actual"]["tp"] >= v["A"]["tp"],
              f"(A {v['A']['recall']:.0%}, C {v['C_actual']['recall']:.0%}, C_loso {v['C_loso']['recall']:.0%})")
        check("evaluación: por etiqueta, por persona y por hora",
              "caida_adelante" in v["C_actual"]["by_label"] and set(v["A"]["recall_by_participant"]) ==
              {"P01", "P02", "P03"} and v["A"]["false_alarms_per_hour"] is not None)
        md = E.to_markdown(r)
        check("evaluación: tabla para el documento", "| Collar o IA (modelo actual, entrenado con FallAllD) |" in md)

        res = subprocess.run([sys.executable, str(ROOT / "nube/entrenamiento/train_model.py"), str(npz),
                              "--propio", str(out_npz), "--state-machine", str(HERE), "--out", str(tmp / "m.json")],
                             capture_output=True, text=True)
        spec = json.loads((tmp / "m.json").read_text()) if (tmp / "m.json").exists() else {}
        check("entrenamiento con FallAllD + tomas propias", res.returncode == 0 and "propio_1" in
              spec.get("validation_loso", {}), res.stdout.strip().splitlines()[-1] if res.stdout else res.stderr[-300:])

    ok = all(results.values())
    print(f"\nRESULTADO: {'OK' if ok else 'HAY FALLAS'} ({sum(results.values())}/{len(results)})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
