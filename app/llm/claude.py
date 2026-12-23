"""Claude (Anthropic Messages API) over plain HTTPS: no SDK (same client as agent-slides/app/llm/claude.py, Personal-projects repository).

Claude only PROPOSES: every answer comes back through a tool whose input schema is our pydantic model, then is validated
again here. Nothing Claude returns is executed as code.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Callable

from PIL import Image
from pydantic import BaseModel, ValidationError

from . import prompts
from .schemas import InsertPage, PageEdits, validate_lenient

log = logging.getLogger(__name__)
API_VERSION = "2023-06-01"
IMAGE_MAX_SIDE = 1568
Transport = Callable[[str, dict, bytes], dict]


class LLMError(Exception):
    """French message, shown to the user."""


def _http(url: str, headers: dict, body: bytes, timeout: float = 180) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def inline_schema(model: type[BaseModel]) -> dict:
    """JSON schema without $ref/$defs (simplest form for a tool input schema)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(dict(defs[node["$ref"].split("/")[-1]]))
            return {k: walk(v) for k, v in node.items() if k not in ("discriminator", "title")}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node
    return walk(schema)


def image_block(img: Image.Image, max_side: int = IMAGE_MAX_SIDE) -> dict:
    img = img.convert("RGB")
    if max(img.size) > max_side:
        k = max_side / max(img.size)
        img = img.resize((round(img.width * k), round(img.height * k)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


class ClaudeClient:
    name = "Claude (clé API)"

    def __init__(self, api_key: str, model: str, url: str = "https://api.anthropic.com/v1/messages",
                 transport: Transport | None = None):
        self.api_key, self.model, self.url = api_key, model, url
        self.transport = transport or _http
        self.usage = {"input_tokens": 0, "output_tokens": 0}

    def _tool_call(self, system: str, content: list, tool_name: str, description: str, schema: dict,
                   max_tokens: int = 4096) -> dict:
        if not self.api_key:
            raise LLMError("Clé ANTHROPIC_API_KEY absente du fichier .env")
        body = json.dumps({
            "model": self.model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": content}],
            "tools": [{"name": tool_name, "description": description, "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": tool_name},
        }).encode()
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        resp = None
        for attempt in range(3):
            try:
                resp = self.transport(self.url, headers, body)
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 529) and attempt < 2:
                    time.sleep(2 * (attempt + 1) ** 2)
                    continue
                detail = ""
                try:
                    detail = json.loads(e.read().decode()).get("error", {}).get("message", "")
                except Exception:  # noqa: BLE001
                    pass
                raise LLMError(f"Claude a répondu une erreur {e.code}" + (f" : {detail}" if detail else "")) from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt < 2:
                    time.sleep(2)
                    continue
                raise LLMError("Claude est injoignable (connexion Internet ?)") from e
        for k in self.usage:
            self.usage[k] += (resp or {}).get("usage", {}).get(k, 0)
        for block in (resp or {}).get("content", []):
            if block.get("type") == "tool_use" and block.get("name") == tool_name:
                return block.get("input", {})
        raise LLMError("Réponse de Claude sans proposition exploitable")

    def _ask(self, system: str, request: str, images: list[tuple[str, Image.Image]], model: type[BaseModel]):
        """Same call as ClaudeCodeClient._ask: labelled pictures, a request, an answer validated against `model`."""
        content: list = []
        for label, img in images:
            content += [{"type": "text", "text": label + " :"}, image_block(img, 1200)]
        content.append({"type": "text", "text": request})
        data = self._tool_call(system, content, "reponse", "Réponse structurée.", inline_schema(model))
        try:
            return validate_lenient(model, data)
        except ValidationError as e:
            raise LLMError(f"Réponse de Claude invalide : {e.errors()[0]['msg']}") from e

    def read_page(self, page_img: Image.Image, crops: list[tuple[str, str, Image.Image]], lines: list[dict],
                  marks: list[dict], group: list[str], has_insert_pages: bool) -> PageEdits:
        content: list = [{"type": "text", "text": "Page annotée (cadres verts = marques détectées) :"},
                         image_block(page_img)]
        for mid, color, img in crops:
            content += [{"type": "text", "text": prompts.crop_label(mid, color) + " :"}, image_block(img, 900)]
        content.append({"type": "text", "text": prompts.page_request(lines, marks, group, has_insert_pages)})
        data = self._tool_call(prompts.PAGE_SYSTEM, content, "operations",
                               "Opérations demandées par les marques de la page.", inline_schema(PageEdits))
        try:
            return validate_lenient(PageEdits, data)
        except ValidationError as e:
            raise LLMError(f"Réponse de Claude invalide : {e.errors()[0]['msg']}") from e

    def read_correction(self, images, lines, item, instruction) -> PageEdits:
        content: list = []
        for label, img in images:
            content += [{"type": "text", "text": label}, image_block(img, 1200)]
        content.append({"type": "text", "text": prompts.correction_request(lines, item, instruction)})
        data = self._tool_call(prompts.CORRECTION_SYSTEM, content, "operations", "Opérations demandées par la consigne.",
                               inline_schema(PageEdits))
        try:
            return validate_lenient(PageEdits, data)
        except ValidationError as e:
            raise LLMError(f"Réponse de Claude invalide : {e.errors()[0]['msg']}") from e

    def read_insert_page(self, page_img: Image.Image) -> InsertPage:
        content = [image_block(page_img), {"type": "text", "text": "Transcris les blocs numérotés de cette page."}]
        data = self._tool_call(prompts.INSERT_SYSTEM, content, "renvois", "Blocs numérotés de la page ajoutée.",
                               inline_schema(InsertPage))
        try:
            return validate_lenient(InsertPage, data)
        except ValidationError as e:
            raise LLMError(f"Réponse de Claude invalide : {e.errors()[0]['msg']}") from e
