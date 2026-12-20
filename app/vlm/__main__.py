"""python -m app.vlm <stage> --run work/<name> … (console tool for the test bench; not part of the pythonw app)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .contracts import ModelsConfig

ROOT = Path(__file__).resolve().parents[2]


def load_models(path: Path = ROOT / "config" / "models.json") -> ModelsConfig:
    return ModelsConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.vlm", description="Banc d'essai des modèles vision locaux")
    ap.add_argument("stage", choices=["extract", "infer", "post", "bench", "apply"])
    ap.add_argument("--run", type=Path, required=True, help="dossier de travail (work/<nom>)")
    ap.add_argument("--version-dir", type=Path, help="extract : data/versions/<code>/v<n>")
    ap.add_argument("--pdf", type=Path, help="extract : PDF annoté")
    ap.add_argument("--docx", type=Path, help="extract / apply : Word source")
    ap.add_argument("--model", action="append", help="infer / post / apply : modèle(s) ; défaut = tous ceux activés")
    ap.add_argument("--gold", type=Path, help="bench : gold_standard.json")
    args = ap.parse_args(argv)
    cfg = load_models()
    models = args.model or [m.name for m in cfg.models if m.enabled]
    print(f"Étape « {args.stage} » non écrite (préparation) ; modèles : {', '.join(models)}. Voir docs/pipeline_vlm.md.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
