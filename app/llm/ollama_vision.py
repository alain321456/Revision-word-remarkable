"""Local reading of the annotations with a vision model of Ollama (user's request 2026-12-20), beside Claude: same prompts,
same schemas, same checks by the code. Nothing leaves the PC. Slower and less sure than Claude on long arrows and dense
handwriting: compare both with « python -m app.revision.compare » before trusting it."""
from __future__ import annotations

import base64
import io
import json
import logging

import httpx
from PIL import Image
from pydantic import BaseModel, ValidationError

from .claude import LLMError, inline_schema
from .claude_code import ClaudeCodeClient
from .models_config import ModelsConfig
from .schemas import first_json_object, validate_lenient

log = logging.getLogger(__name__)
IMAGE_MAX_SIDE = 1344  # what Qwen2.5-VL / MiniCPM-V read well; larger pictures only cost time and memory
TIMEOUT_S = 900        # a full page on a laptop GPU can take minutes


class OllamaVisionClient(ClaudeCodeClient):
    """read_page / read_correction / read_insert_page of ClaudeCodeClient, answered by Ollama (/api/chat with images)."""

    def __init__(self, url: str, model: str = "qwen2.5vl:7b", num_ctx: int | None = None, http: httpx.Client | None = None,
                 config: ModelsConfig | None = None):
        self.url, self.model = url.rstrip("/"), model
        self.config = config or ModelsConfig()
        self.num_ctx = num_ctx  # given: overrides the setting of modeles.json
        # Ollama runs on this PC: never through the system proxy (HTTP(S)_PROXY would send 127.0.0.1 to it)
        self.http = http or httpx.Client(timeout=self.config.timeout_s or TIMEOUT_S, trust_env=False)
        self.calls = 0
        self.metrics: list[dict] = []  # one per answer: load_s, total_s, prompt_tokens, output_tokens (bench)

    def options(self) -> dict:
        """temperature 0, num_ctx, seed 0 (same answer from one run to the next), merged with this model's options."""
        opts = self.config.options(self.model)
        if self.num_ctx:
            opts["num_ctx"] = self.num_ctx
        return opts

    def loaded(self) -> dict:
        """This model in memory (GET /api/ps): {"size": bytes, "size_vram": bytes on the graphics card} or {}."""
        try:
            r = self.http.get(f"{self.url}/api/ps", timeout=10)
            for m in r.json().get("models", []):
                if m.get("name") in (self.model, f"{self.model}:latest") or m.get("model") == self.model:
                    return {"size": int(m.get("size") or 0), "size_vram": int(m.get("size_vram") or 0)}
        except Exception:  # noqa: BLE001 — a measure only
            pass
        return {}

    @property
    def name(self) -> str:
        return f"Ollama local ({self.model})"

    @staticmethod
    def _b64(img: Image.Image) -> str:
        img = img.convert("RGB")
        if max(img.size) > IMAGE_MAX_SIDE:
            k = IMAGE_MAX_SIDE / max(img.size)
            img = img.resize((round(img.width * k), round(img.height * k)))
        out = io.BytesIO()
        img.save(out, "PNG")
        return base64.b64encode(out.getvalue()).decode("ascii")

    def _ask(self, system: str, request: str, images: list[tuple[str, Image.Image]], model: type[BaseModel]):
        listed = "\n".join(f"- image {i + 1} : {label}" for i, (label, _) in enumerate(images))
        user = f"Images jointes, dans l'ordre :\n{listed}\n\n{request}\n\nRéponds UNIQUEMENT par l'objet JSON du schéma."
        body = {"model": self.model, "stream": False, "format": inline_schema(model),
                "keep_alive": self.config.keep_alive, "options": self.options(),
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user, "images": [self._b64(im) for _, im in images]}]}
        last = ""
        for _ in range(2):
            self.calls += 1
            try:
                r = self.http.post(f"{self.url}/api/chat", json=body)
            except httpx.TimeoutException as e:
                raise LLMError(f"Ollama n'a pas répondu à temps ({self.model}) : page trop lourde pour ce PC ?") from e
            except httpx.HTTPError as e:
                raise LLMError("Ollama est injoignable : lancez Ollama sur ce PC") from e
            if r.status_code == 404 and "not found" in r.text:
                raise LLMError(f"Modèle absent : ollama pull {self.model}")
            if r.status_code >= 400:
                raise LLMError(f"Ollama a répondu une erreur {r.status_code} : {r.text[:200]}")
            data = r.json()
            ns = 1e-9
            self.metrics.append({"load_s": (data.get("load_duration") or 0) * ns, "total_s": (data.get("total_duration") or 0) * ns,
                                 "prompt_tokens": int(data.get("prompt_eval_count") or 0),
                                 "output_tokens": int(data.get("eval_count") or 0)})
            text = (data.get("message") or {}).get("content", "")
            try:
                return validate_lenient(model, first_json_object(text))
            except (ValueError, ValidationError) as e:
                last = str(e)[:200]
                body["messages"].append({"role": "assistant", "content": text[:4000]})
                body["messages"].append({"role": "user", "content": "Ce n'était pas un JSON valide pour le schéma. Réponds par le JSON seul."})
        raise LLMError(f"Réponse d'Ollama inexploitable ({self.model}) : {last}")
