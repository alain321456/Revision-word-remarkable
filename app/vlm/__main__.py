"""python -m app.vlm <stage> --run work/<name> … (console tool for the test bench; not part of the pythonw app)."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .contracts import ModelsConfig, ModelSpec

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


def _infer(args, cfg: ModelsConfig, client=None) -> int:
    from ..llm.claude import LLMError
    from ..llm.ollama import OllamaClient
    from . import s02_infer as s02
    if not (args.run / "manifest.json").exists():
        print(f"infer : pas de manifeste dans {args.run} (lancer d'abord « extract »).")
        return 2
    system = args.prompt.read_text(encoding="utf-8")
    client = client or OllamaClient(cfg.ollama_url, cfg.timeout_s, cfg.keep_alive)
    try:
        installed = set(client.models())
    except LLMError as e:
        print(f"infer : {e}")
        return 2
    wanted = args.model or [m.name for m in cfg.models if m.enabled]
    specs = {m.name: m for m in cfg.models}
    ran = 0
    for name in wanted:
        spec = specs.get(name) or ModelSpec(name=name)  # a model named on the command line only
        if name not in installed and f"{name}:latest" not in installed:
            print(f"{name} : absent d'Ollama, ignoré (« ollama pull {name} »).")
            continue
        print(f"{name} : lecture des tranches…")
        pred = s02.infer(args.run, spec, cfg, system, client,
                         progress=lambda k, n, rs: print(f"  {k}/{n} {rs.slice_id} {rs.latency_s:.1f} s"
                                                         f"{' — ' + rs.error if rs.error else ''}"))
        print("  " + s02.summary(pred))
        ran += 0 if pred.error else 1
    return 0 if ran else 2


def _models_with(run: Path, kind: str, wanted: list[str] | None) -> list[str]:
    """Models that have predictions/<kind>_<model>.json (the model name is read from the file)."""
    out = []
    for f in sorted((run / "predictions").glob(f"{kind}_*.json")):
        name = json.loads(f.read_text(encoding="utf-8")).get("model", "")
        if name and (not wanted or name in wanted):
            out.append(name)
    return out


def _post(args, cfg: ModelsConfig) -> int:
    from . import s03_postprocess as s03
    from .contracts import Manifest, RawPrediction
    from .s02_infer import raw_path
    man = Manifest.model_validate_json((args.run / "manifest.json").read_text(encoding="utf-8"))
    lexicon = json.loads(args.lexicon.read_text(encoding="utf-8"))
    names = _models_with(args.run, "raw", args.model)
    if not names:
        print(f"post : aucune prédiction dans {args.run / 'predictions'} (lancer d'abord « infer »).")
        return 2
    for name in names:
        raw = RawPrediction.model_validate_json(raw_path(args.run, name).read_text(encoding="utf-8"))
        clean = s03.postprocess(man, raw, lexicon, cfg)
        s03.write(args.run, clean, s03.to_plan(man, clean))
        print(s03.summary(clean))
        for o in clean.ops:
            if o.status != "ok":
                print(f"  ⚠ {o.slice_id} {o.op} : {o.reason}")
    return 0


def _apply(args) -> int:
    from . import s04_apply_docx as s04
    from .contracts import Manifest
    from .s03_postprocess import plan_path
    man = Manifest.model_validate_json((args.run / "manifest.json").read_text(encoding="utf-8"))
    source = args.docx or (Path(man.version_dir) / "display.docx" if man.version_dir else None)
    if source is None or not source.exists():
        print("apply : --docx <Word source> est obligatoire (le Word n'est jamais modifié : une copie est écrite).")
        return 2
    if not args.docx:
        print(f"apply : pas de --docx, essai sur la copie d'affichage {source}.")
    names = _models_with(args.run, "plan", args.model)
    if not names:
        print("apply : aucun plan (lancer d'abord « post »).")
        return 2
    paras = s04.sent_paragraphs(man.version_dir, source)
    for name in names:
        plan = json.loads(plan_path(args.run, name).read_text(encoding="utf-8"))
        out, res = s04.apply(source, paras, plan, name, args.out)
        print(f"{name} : {res.applied} modification(s), {res.comments} commentaire(s), {res.verify} à vérifier → {out}")
    return 0


def _gold(args) -> int:
    from . import s04_benchmark as s04
    path = args.gold or args.run / "gold_standard.json"
    if path.exists() and not args.force:
        print(f"gold : {path} existe déjà (votre saisie) ; --force pour le remplacer.")
        return 2
    if args.from_model and not (args.run / "predictions").exists():
        print("gold : --from-model demande d'avoir lancé « infer » puis « post ».")
        return 2
    gold = s04.gold_template(args.run, args.from_model)
    path.write_text(gold.model_dump_json(indent=1), encoding="utf-8")
    print(f"{len(gold.slices)} tranche(s) dans {path}" + (f", pré-remplies depuis {args.from_model}" if args.from_model else "")
          + ". Corrigez « ops » à la main en regardant chaque image ; retirez les tranches à ne pas noter.")
    return 0


def _bench(args) -> int:
    from . import s04_benchmark as s04
    path = args.gold or args.run / "gold_standard.json"
    if not path.exists():
        print(f"bench : {path} absent (« gold » crée le modèle à remplir).")
        return 2
    try:
        md, rows = s04.benchmark(args.run, path, args.model)
    except FileNotFoundError as e:
        print(f"bench : {e}")
        return 2
    if not rows:
        print("bench : aucune prédiction à noter (lancer « infer » puis « post »).")
        return 2
    print(md.read_text(encoding="utf-8").split("\n\nF1 =")[0])
    print(f"\n→ {md} et {md.with_suffix('.csv')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.vlm", description="Banc d'essai des modèles vision locaux")
    ap.add_argument("stage", choices=["extract", "infer", "post", "apply", "gold", "bench"])
    ap.add_argument("--run", type=Path, required=True, help="dossier de travail (work/<nom>)")
    ap.add_argument("--version-dir", type=Path, help="extract : data/versions/<code>/v<n>")
    ap.add_argument("--pdf", type=Path, help="extract : PDF annoté (défaut : dernier retour-*/returned.pdf)")
    ap.add_argument("--docx", type=Path, help="extract / apply : Word source")
    ap.add_argument("--dpi", type=int, default=200, help="extract : résolution des tranches")
    ap.add_argument("--margin", type=float, default=28, help="extract : marges autour du paragraphe (points)")
    ap.add_argument("--model", action="append", help="infer / post / apply : modèle(s) ; défaut = tous ceux activés")
    ap.add_argument("--prompt", type=Path, default=ROOT / "prompts" / "system_vlm.txt", help="infer : prompt système")
    ap.add_argument("--lexicon", type=Path, default=ROOT / "config" / "lexicon.json", help="post : lexique")
    ap.add_argument("--out", type=Path, default=ROOT / "output", help="apply : dossier des Word produits")
    ap.add_argument("--gold", type=Path, help="gold / bench : gold_standard.json (défaut : dans --run)")
    ap.add_argument("--from-model", help="gold : pré-remplir avec la réponse nettoyée de ce modèle (à corriger)")
    ap.add_argument("--force", action="store_true", help="gold : remplacer un gold_standard.json existant")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s : %(message)s")
    if args.stage == "extract":
        return _extract(args)
    cfg = load_models()
    if args.stage == "infer":
        return _infer(args, cfg)
    if args.stage == "post":
        return _post(args, cfg)
    if args.stage == "apply":
        return _apply(args)
    if args.stage == "gold":
        return _gold(args)
    if args.stage == "bench":
        return _bench(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
