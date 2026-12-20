"""AI_ENGINE=ollama: the annotations of a round are read by a local vision model instead of Claude (V6, V-D3).

Same contract as interpret.analyze for the loop: writes out_dir/plan.json (format of apply.py) and returns it; the Word
writing, the Word lock, the next version and the window do not change. Steps: s01_extract → s02_infer (one model,
OLLAMA_MODEL) → s03_postprocess. Work files go to out_dir/vlm/ (manifest, raw / clean answers: kept for the bench);
the images the window shows are copied next to plan.json under names the API serves (p3-P12.png, p3-M4.png, ajout-5.png).

Pages added on the tablet (numbered long insertions): transcribed by Claude when it is available (`inserts_reader`);
otherwise, and if Claude fails, « À vérifier ». Ollama unreachable / model missing → LLMError (round ERREUR + button).
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from PIL import Image

from ..llm.claude import LLMError
from ..llm.ollama import OllamaClient
from . import s01_extract as s01
from . import s02_infer as s02
from . import s03_postprocess as s03
from .contracts import ModelsConfig, ModelSpec, RawPrediction

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]


def load_config(path: Path = ROOT / "config" / "models.json") -> ModelsConfig:
    return ModelsConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))


class VlmEngine:
    def __init__(self, client: OllamaClient, model: str, cfg: ModelsConfig, system_prompt: str, lexicon: dict,
                 inserts_reader=None):
        self.client, self.cfg, self.system, self.lexicon = client, cfg, system_prompt, lexicon
        self.spec = next((m for m in cfg.models if m.name == model), None) or ModelSpec(name=model)
        self.inserts_reader = inserts_reader
        self.name = f"Ollama (local) · {model}"

    def analyze(self, version_dir: Path, returned: Path, code: str, n: int, out_dir: Path) -> dict:
        out_dir.mkdir(parents=True, exist_ok=True)
        run = out_dir / "vlm"
        if run.exists():
            shutil.rmtree(run)  # « Relancer »: start again from the PDF
        man = s01.extract(version_dir, returned, f"REV-{code} v{n}", run)
        if man.slices:
            pred = s02.infer(run, self.spec, self.cfg, self.system, self.client)
            if pred.error:
                raise LLMError(pred.error)
        else:  # no annotated paragraph: nothing to ask the model
            pred = RawPrediction(model=self.spec.name, prompt_sha256=s02.prompt_sha256(self.system), started="")
        clean = s03.postprocess(man, pred, self.lexicon, self.cfg)
        plan = s03.to_plan(man, clean)
        s03.write(run, clean, plan)
        for e in plan["edits"]:  # images next to plan.json, under names the window may ask for
            names = []
            for c in e.get("crops", []):
                src = run / c
                if src.exists():
                    shutil.copy2(src, out_dir / src.name)
                    names.append(src.name)
            e["crops"] = names
        if self.inserts_reader is not None and man.insert_pages:
            self._read_inserts(plan, out_dir)
        plan["engine"] = self.name
        (out_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        return plan

    def _read_inserts(self, plan: dict, out_dir: Path) -> None:
        """Numbered blocks of added pages → plan["inserts"]; the numbers in the text are flagged by the model
        (flag_arrow), so apply.py turns each transcription into an « À vérifier » comment carrying the text."""
        for e in list(plan["edits"]):
            if not (e["type"] == "a_verifier" and e["raison"].startswith("page ajoutée") and e["crops"]):
                continue
            try:
                with Image.open(out_dir / e["crops"][0]) as im:
                    res = self.inserts_reader.read_insert_page(im.convert("RGB"))
            except Exception as ex:  # noqa: BLE001 — Claude absent or failing: the page stays « À vérifier »
                log.warning("page ajoutée non transcrite : %s", ex)
                continue
            for r in res.renvois:
                plan["inserts"][str(r.numero)] = {"texte": r.texte, "sur": r.sur, "image": e["crops"][0]}
            if res.renvois:
                plan["edits"].remove(e)
            if res.texte_sans_numero.strip():
                plan["edits"].append({**e, "texte": res.texte_sans_numero,
                                      "raison": "texte sans numéro sur une page ajoutée"})
