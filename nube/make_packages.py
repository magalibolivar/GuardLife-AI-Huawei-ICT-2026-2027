"""
Arma los paquetes para subir a Huawei Cloud en nube/dist/:

  dist/functiongraph.zip     código de la función (index.py + guardlife_ai/)
  dist/modelarts/model/      carpeta para subir a OBS y crear el modelo en ModelArts
  dist/modelarts_entrenamiento/  código del trabajo de entrenamiento de la red (MindSpore)

Uso: python nube/make_packages.py
"""
import shutil
import zipfile
from pathlib import Path

NUBE = Path(__file__).resolve().parent
DIST = NUBE / "dist"
PKG = NUBE / "guardlife_ai"


def package_files():
    return [p for p in PKG.rglob("*") if p.is_file() and "__pycache__" not in p.parts]


def main():
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()

    with zipfile.ZipFile(DIST / "functiongraph.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(NUBE / "functiongraph" / "index.py", "index.py")
        for p in package_files():
            z.write(p, str(p.relative_to(NUBE)))

    model_dir = DIST / "modelarts" / "model"
    model_dir.mkdir(parents=True)
    shutil.copy(NUBE / "modelarts" / "config.json", model_dir)
    shutil.copy(NUBE / "modelarts" / "customize_service.py", model_dir)
    shutil.copy(PKG / "model.json", model_dir)
    for p in package_files():
        dest = model_dir / p.relative_to(NUBE)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(p, dest)

    train_dir = DIST / "modelarts_entrenamiento"
    (train_dir / "entrenamiento").mkdir(parents=True)
    for src in (NUBE / "entrenamiento" / "train_cnn_mindspore.py", NUBE / "entrenamiento" / "train_model.py",
                NUBE.parent / "modelo" / "state_machine.py", NUBE.parent / "dataset" / "propio_to_guardlife.py"):
        shutil.copy(src, train_dir / "entrenamiento")
    for p in package_files():
        dest = train_dir / p.relative_to(NUBE)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(p, dest)

    print(f"Listo:\n  {DIST / 'functiongraph.zip'}\n  {model_dir}\n  {train_dir} "
          "(archivo de arranque: entrenamiento/train_cnn_mindspore.py)")


if __name__ == "__main__":
    main()
