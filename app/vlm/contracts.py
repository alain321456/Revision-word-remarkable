"""JSON contracts between the stages of the local VLM pipeline (docs/pipeline_vlm.md §2).

The VLM only proposes atomic operations on ONE paragraph; Python finds the text, resolves conflicts and writes the Word file.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

OpKind = Literal["delete", "replace", "insert_before", "insert_after", "comment", "flag_arrow", "uncertain"]
Status = Literal["ok", "warning"]


# ---------------------------------------------------------------------------------------------------- s01 → manifest
class SliceLine(BaseModel):
    id: str                       # line id of the page map (L12)
    start: int                    # character span of the line inside the paragraph
    end: int
    y0: float = 0.0               # vertical extent on the page (points): which occurrence lies under the ink
    y1: float = 0.0


class SliceMark(BaseModel):
    id: str                       # ink mark id on the page (M3)
    color: str                    # rouge | noir | bleu | autre (ink.py)
    box: tuple[float, float, float, float]  # PDF points, origin top left
    far: bool = False             # also touches a distant paragraph (long arrow) → flag_arrow candidate


class Slice(BaseModel):
    id: str                       # p3-P12 = page 3 (1-based), paragraph 12 (accepted view)
    page: int                     # 0-based index of the page sent
    para: int                     # paragraph index in the accepted view of the .docx (paras.json)
    text: str                     # printed text of the whole paragraph (what the VLM must not re-read)
    lines: list[SliceLine] = Field(default_factory=list)
    box: tuple[float, float, float, float]  # rendered area, margins included (points)
    target_box: tuple[float, float, float, float]  # paragraph frame drawn on the image (points)
    marks: list[SliceMark] = Field(default_factory=list)
    image: str                    # relative path: slices/p3-P12.png


class OrphanMark(BaseModel):
    """Ink that touches no paragraph of the text (header, footer, empty page area): never sent to the VLM, checked by hand."""
    page: int
    mark: SliceMark
    image: str                    # slices/p3-M4.png


class InsertPage(BaseModel):
    """Page added on the tablet (numbered long insertions): not read by the VLM at first, becomes « À vérifier »."""
    returned_index: int           # 0-based page of the returned PDF
    after_page: int | None        # 0-based page sent just before it
    image: str                    # slices/ajout-4.png


class Manifest(BaseModel):
    document: str                 # .docx name
    source_pdf: str               # annotated PDF
    version_dir: str = ""         # data/versions/<code>/v<n> when extracted from a real round
    code: str = ""
    version: int = 0
    dpi: int = 200
    margin_pt: float = 28
    created: str                  # ISO 8601 UTC
    pages: int = 0                # pages of the returned PDF
    marks: int = 0                # ink marks found on the pages sent
    slices: list[Slice] = Field(default_factory=list)
    orphans: list[OrphanMark] = Field(default_factory=list)
    insert_pages: list[InsertPage] = Field(default_factory=list)


# ---------------------------------------------------------------------------------------------------- s02 → raw
class VlmOp(BaseModel):
    op: OpKind
    target: str = Field("", description="Mots imprimés visés, copiés du texte fourni (delete, replace, comment)")
    text: str = Field("", description="Texte manuscrit (replace, insert_*, comment, uncertain)")
    anchor: str = Field("", description="insert_before / insert_after : mots imprimés juste à côté du point d'insertion")
    confidence: float = Field(1.0, ge=0, le=1)
    note: str = Field("", description="flag_arrow / uncertain : ce qui est ambigu")


class VlmAnswer(BaseModel):
    """Exactly what the model must answer for one slice (also sent to Ollama as the JSON schema of `format`)."""
    ops: list[VlmOp] = Field(default_factory=list)


class RawSlice(BaseModel):
    slice_id: str
    raw: str = ""                 # model output, untouched
    answer: VlmAnswer | None = None
    error: str = ""               # invalid JSON / schema after the retry, HTTP error…
    latency_s: float = 0.0        # wall clock, request to answer
    load_s: float = 0.0           # Ollama load_duration
    prompt_tokens: int = 0        # Ollama prompt_eval_count
    output_tokens: int = 0        # Ollama eval_count
    attempts: int = 1
    rejected: list[dict] = Field(default_factory=list)  # ops that did not fit VlmOp: {"op": raw, "reason": …}


class RawPrediction(BaseModel):
    model: str                    # Ollama tag, e.g. qwen2.5vl:7b
    prompt_sha256: str            # system prompt fingerprint (compare prompts, not only models)
    options: dict = Field(default_factory=dict)
    started: str
    finished: str = ""
    size_bytes: int = 0           # model in memory (Ollama /api/ps), after the first slice
    vram_bytes: int = 0           # part of it on the graphics card (0 = runs on the processor)
    error: str = ""               # the whole run stopped (Ollama unreachable, model missing…)
    slices: list[RawSlice] = Field(default_factory=list)


# ---------------------------------------------------------------------------------------------------- s03 → clean
class CleanOp(VlmOp):
    slice_id: str
    para: int
    status: Status = "ok"
    reason: str = ""              # why it became a warning (French, shown in the « À vérifier » comment)
    span: tuple[int, int] | None = None  # resolved character span in the paragraph (document text, not the model's)
    changes: list[str] = Field(default_factory=list)  # what s03 changed: lexicon « a → b », target taken from the document


class CleanPrediction(BaseModel):
    model: str
    prompt_sha256: str
    ops: list[CleanOp] = Field(default_factory=list)


# ---------------------------------------------------------------------------------------------------- gold standard
class GoldSlice(BaseModel):
    slice_id: str
    ops: list[VlmOp] = Field(default_factory=list)  # what SHOULD be done; [] = nothing (ink to ignore)
    image: str = ""               # help for the person filling it in (not scored)
    text: str = ""
    marks: str = ""


class Gold(BaseModel):
    """Hand-checked answers on 2–3 reference pages. A slice absent from `slices` is not scored."""
    manifest: str                 # manifest the gold refers to
    prefilled_from: str = ""      # model whose answer was copied as a starting point (to correct by hand)
    slices: list[GoldSlice] = Field(default_factory=list)


# ---------------------------------------------------------------------------------------------------- config
class ModelSpec(BaseModel):
    name: str                     # Ollama tag
    label: str = ""
    enabled: bool = True
    options: dict = Field(default_factory=dict)  # merged over ModelsConfig.defaults


class ModelsConfig(BaseModel):
    ollama_url: str = "http://127.0.0.1:11434"
    keep_alive: str = "10m"
    timeout_s: float = 300
    image_max_side: int = 1344    # long side of the slice sent to the model (pixels)
    min_confidence: float = 0.6
    fuzzy_min: float = 0.85
    defaults: dict = Field(default_factory=lambda: {"temperature": 0.0, "num_ctx": 4096})
    models: list[ModelSpec] = Field(default_factory=list)


# s03: VLM op → plan.json type of apply.py (anything else becomes « a_verifier »)
PLAN_TYPE = {"delete": "supprimer", "replace": "remplacer", "insert_before": "inserer", "insert_after": "inserer",
             "comment": "commentaire"}
