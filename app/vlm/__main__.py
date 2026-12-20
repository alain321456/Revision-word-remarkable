"""python -m app.vlm <stage> --run work/<name> … (console tool for the test bench; not part of the pythonw app)."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .contracts import ModelsConfig

ROOT = Path(__file__).resolve().parents[2]


def load_models(path: Path = ROOT / "config" / "models.json") -> ModelsConfig:
    return ModelsConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))


def _extract(args) -> int:
    from . import s01_extract as s01
    if not args.version_dir:
        print("extract : --version-dir data/versions/<code>/v<n> est obligatoire.")
        return 2
    pdf = args.pdf or s01.latest_return(args.version_dir)
    if pdf is None or not pdf.exists():
        print(f"extract : aucun PDF annoté (--pdf, ou un retour-*/returned.pdf dans {args.version_dir}).")
        return 2
    code, n = s01.parse_version_dir(args.version_dir)
    name = args.docx.name if args.docx else f"REV-{code} v{n}"
    man = s01.extract(args.version_dir, pdf, name, args.run, dpi=args.dpi, margin_pt=args.margin)
    print(f"{len(man.slices)} paragraphe(s) annoté(s), {man.marks} marque(s), {len(man.orphans)} hors texte, "
          f"{len(man.insert_pages)} page(s) ajoutée(s) → {args.run / 'manifest.json'}")
    for s in man.slices:
        colors = ", ".join(f"{m.id} {m.color}{' (loin)' if m.far else ''}" for m in s.marks)
        print(f"  {s.id:10} {colors:40} {s.text[:60]!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.vlm", description="Banc d'essai des modèles vision locaux")
    ap.add_argument("stage", choices=["extract", "infer", "post", "bench", "apply"])
    ap.add_argument("--run", type=Path, required=True, help="dossier de travail (work/<nom>)")
    ap.add_argument("--version-dir", type=Path, help="extract : data/versions/<code>/v<n>")
    ap.add_argument("--pdf", type=Path, help="extract : PDF annoté (défaut : dernier retour-*/returned.pdf)")
    ap.add_argument("--docx", type=Path, help="extract / apply : Word source")
    ap.add_argument("--dpi", type=int, default=200, help="extract : résolution des tranches")
    ap.add_argument("--margin", type=float, default=28, help="extract : marges autour du paragraphe (points)")
    ap.add_argument("--model", action="append", help="infer / post / apply : modèle(s) ; défaut = tous ceux activés")
    ap.add_argument("--gold", type=Path, help="bench : gold_standard.json")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s : %(message)s")
    if args.stage == "extract":
        return _extract(args)
    cfg = load_models()
    models = args.model or [m.name for m in cfg.models if m.enabled]
    print(f"Étape « {args.stage} » non écrite (jalons V2–V4) ; modèles : {', '.join(models)}. Voir docs/pipeline_vlm.md.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
