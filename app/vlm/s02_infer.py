"""s02 — every slice of the manifest → one local VLM (Ollama) → predictions/raw_<model>.json, timed. §3 s02_infer.

Same images, same prompt for every model; one file per model, rewritten after each slice (a crash keeps what was done);
never touches the manifest or the slices. The answer is read leniently (code fences, a bare list, another key holding
the list) then each operation is validated on its own: one bad operation does not throw away the others (it is kept in
`rejected`, s03 turns it into « À vérifier »). Invalid JSON → one retry, then the slice is recorded as an error.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from PIL import Image
from pydantic import ValidationError

from ..llm.claude import LLMError, inline_schema
from ..llm.ollama import OllamaClient
from .contracts import Manifest, ModelSpec, ModelsConfig, RawPrediction, RawSlice, Slice, SliceMark, VlmAnswer, VlmOp

log = logging.getLogger(__name__)
COLOR_WORDS = {"rouge": "rouge (correction)", "noir": "noir (correction)", "bleu": "bleu (commentaire)",
               "autre": "autre couleur (à vérifier)"}
RETRY_NOTE = ("\n\nTa réponse précédente n'était pas un objet JSON valide. Réponds UNIQUEMENT par "
              '{"ops": [...]} sans aucun texte autour.')


def model_file_name(model: str) -> str:
    """qwen2.5vl:7b → qwen2.5vl_7b (safe file name)."""
    return "".join(c if c.isalnum() or c in ".-" else "_" for c in model)


def raw_path(run_dir: Path, model: str) -> Path:
    return run_dir / "predictions" / f"raw_{model_file_name(model)}.json"


def prompt_sha256(system_prompt: str) -> str:
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def where(mark: SliceMark, target_box) -> str:
    """Position of a mark relative to the framed paragraph, in words (small models read words better than numbers)."""
    x0, y0, x1, y1 = mark.box
    tx0, ty0, tx1, ty1 = target_box
    if y1 < ty0:
        place = "au-dessus du paragraphe"
    elif y0 > ty1:
        place = "sous le paragraphe"
    elif x1 < tx0:
        place = "dans la marge de gauche"
    elif x0 > tx1:
        place = "dans la marge de droite"
    else:
        place = "sur le texte"
    return place + (" ; elle s'étend jusqu'à un autre paragraphe" if mark.far else "")


def build_request(s: Slice) -> str:
    out = ["Texte imprimé du paragraphe encadré en vert (copie exacte, à utiliser pour target et anchor) :",
           f"«{s.text}»", "", "Marques d'encre détectées par le programme dans ou près de ce paragraphe :"]
    for m in s.marks:
        out.append(f"- {m.id} : {COLOR_WORDS.get(m.color, m.color)}, {where(m, s.target_box)}")
    out.append("")
    out.append('Donne les opérations demandées par ces marques, au format {"ops": [...]}.')
    return "\n".join(out)


def _json_value(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if m:
        text = m.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        a, b = text.find("{"), text.rfind("}")
        if a < 0 or b <= a:
            raise
        return json.loads(text[a:b + 1])


def parse_answer(text: str) -> tuple[VlmAnswer, list[dict]]:
    """Model text → (valid operations, rejected ones). Raises ValueError if there is no usable JSON at all."""
    value = _json_value(text)
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        if isinstance(value.get("ops"), list):
            items = value["ops"]
        elif "op" in value:
            items = [value]
        else:
            lists = [v for v in value.values() if isinstance(v, list)]
            if len(lists) != 1 and value:
                raise ValueError("objet JSON sans liste « ops »")
            items = lists[0] if lists else []
    else:
        raise ValueError("ni objet ni liste JSON")
    ops, rejected = [], []
    for it in items:
        try:
            if not isinstance(it, dict):
                raise ValueError("opération qui n'est pas un objet")
            it = {k: v for k, v in it.items() if v is not None}
            if isinstance(it.get("op"), str):
                it["op"] = it["op"].strip().lower()
            ops.append(VlmOp.model_validate(it))
        except (ValueError, ValidationError) as e:
            rejected.append({"op": it, "reason": str(e).splitlines()[0][:200]})
    return VlmAnswer(ops=ops), rejected


def options_for(spec: ModelSpec, cfg: ModelsConfig) -> dict:
    return {**cfg.defaults, **spec.options}


def infer(run_dir: Path, spec: ModelSpec, cfg: ModelsConfig, system_prompt: str, client: OllamaClient | None = None,
          progress: Callable[[int, int, RawSlice], None] | None = None) -> RawPrediction:
    """Run one model on every slice; write predictions/raw_<model>.json (also after each slice)."""
    man = Manifest.model_validate_json((run_dir / "manifest.json").read_text(encoding="utf-8"))
    client = client or OllamaClient(cfg.ollama_url, cfg.timeout_s, cfg.keep_alive)
    opts = options_for(spec, cfg)
    schema = inline_schema(VlmAnswer)
    pred = RawPrediction(model=spec.name, prompt_sha256=prompt_sha256(system_prompt), options=opts, started=_now())
    out = raw_path(run_dir, spec.name)
    out.parent.mkdir(parents=True, exist_ok=True)

    def save():
        out.write_text(pred.model_dump_json(indent=1), encoding="utf-8")

    for k, s in enumerate(man.slices, 1):
        rs = RawSlice(slice_id=s.id, attempts=0)
        request = build_request(s)
        with Image.open(run_dir / s.image) as im:
            img = im.convert("RGB")
        try:
            for attempt in range(2):
                rs.attempts = attempt + 1
                rep = client.chat(spec.name, system_prompt, request + (RETRY_NOTE if attempt else ""), [img],
                                  fmt=schema, options=opts, max_side=cfg.image_max_side)
                rs.raw = rep.content
                rs.latency_s += rep.latency_s
                rs.load_s += rep.load_s
                rs.prompt_tokens += rep.prompt_tokens
                rs.output_tokens += rep.output_tokens
                try:
                    rs.answer, rs.rejected = parse_answer(rep.content)
                    rs.error = ""
                    break
                except ValueError as e:  # json.JSONDecodeError is a ValueError
                    rs.error = f"réponse illisible : {str(e)[:150]}"
        except LLMError as e:
            rs.error = str(e)
            pred.slices.append(rs)
            if k == 1 or "injoignable" in str(e) or "absent" in str(e):  # nothing will work: stop this model
                pred.error = str(e)
                pred.finished = _now()
                save()
                return pred
            save()
            continue
        if k == 1:
            mem = client.loaded().get(spec.name, {})
            pred.size_bytes, pred.vram_bytes = int(mem.get("size") or 0), int(mem.get("size_vram") or 0)
        pred.slices.append(rs)
        save()
        if progress:
            progress(k, len(man.slices), rs)
    pred.finished = _now()
    save()
    return pred


def summary(pred: RawPrediction) -> str:
    n = len(pred.slices)
    ok = sum(1 for s in pred.slices if s.answer is not None)
    ops = sum(len(s.answer.ops) for s in pred.slices if s.answer)
    rej = sum(len(s.rejected) for s in pred.slices)
    times = sorted(s.latency_s for s in pred.slices if s.answer is not None)
    mean = sum(times) / len(times) if times else 0.0
    gpu = (f", {pred.vram_bytes / 2**30:.1f} Go sur la carte graphique / {pred.size_bytes / 2**30:.1f} Go"
           if pred.size_bytes else "")
    line = f"{pred.model} : {ok}/{n} tranche(s) lues, {ops} opération(s), {rej} rejetée(s), {mean:.1f} s/tranche{gpu}"
    return line + (f" — ARRÊT : {pred.error}" if pred.error else "")
