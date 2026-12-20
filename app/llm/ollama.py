"""Ollama (local vision models) over plain HTTP: no SDK, no new dependency (urllib, like llm/claude.py).

POST /api/chat, non-streaming, image(s) in base64, `format` = JSON schema of the expected answer, options (temperature 0,
num_ctx, seed). Ollama runs on this computer: system proxies are bypassed. The model only PROPOSES; the caller validates.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from PIL import Image

from .claude import LLMError

log = logging.getLogger(__name__)
Transport = Callable[[str, str, bytes | None, float], dict]  # method, url, body, timeout → JSON
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # local server: never through a proxy


def _http(method: str, url: str, body: bytes | None, timeout: float) -> dict:
    req = urllib.request.Request(url, data=body, method=method, headers={"Content-Type": "application/json"})
    with _OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def image_b64(img: Image.Image, max_side: int) -> str:
    img = img.convert("RGB")
    if max(img.size) > max_side:
        k = max_side / max(img.size)
        img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


@dataclass
class Reply:
    content: str
    latency_s: float      # wall clock, request to answer
    total_s: float = 0.0  # Ollama total_duration
    load_s: float = 0.0   # Ollama load_duration (model loaded into memory)
    prompt_tokens: int = 0
    output_tokens: int = 0


class OllamaClient:
    name = "Ollama (local)"

    def __init__(self, url: str = "http://127.0.0.1:11434", timeout: float = 300, keep_alive: str = "10m",
                 transport: Transport | None = None):
        self.url, self.timeout, self.keep_alive = url.rstrip("/"), timeout, keep_alive
        self.transport = transport or _http
        self.calls = 0

    def _call(self, method: str, path: str, payload: dict | None = None, model: str = "") -> dict:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        try:
            return self.transport(method, self.url + path, body, self.timeout)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode("utf-8", "replace")).get("error", "")
            except Exception:  # noqa: BLE001
                pass
            if e.code == 404 or "not found" in detail.lower():
                raise LLMError(f"Modèle absent d'Ollama : lancez « ollama pull {model} »") from e
            raise LLMError(f"Ollama a refusé la demande ({e.code}) : {detail or e.reason}") from e
        except (urllib.error.URLError, ConnectionError) as e:
            raise LLMError(f"Ollama injoignable à {self.url} : lancez Ollama ({getattr(e, 'reason', e)})") from e
        except TimeoutError as e:
            raise LLMError(f"Ollama n'a pas répondu en {self.timeout:.0f} s") from e

    def models(self) -> list[str]:
        """Names of the models installed (GET /api/tags)."""
        return [m.get("name", "") for m in self._call("GET", "/api/tags").get("models", [])]

    def loaded(self) -> dict[str, dict]:
        """Models in memory (GET /api/ps): name → {size, size_vram}."""
        try:
            return {m.get("name", ""): m for m in self._call("GET", "/api/ps").get("models", [])}
        except LLMError:
            return {}

    def chat(self, model: str, system: str, user: str, images: list[Image.Image] | None = None,
             fmt: dict | str | None = "json", options: dict | None = None, max_side: int = 1344) -> Reply:
        msg: dict = {"role": "user", "content": user}
        if images:
            msg["images"] = [image_b64(im, max_side) for im in images]
        payload = {"model": model, "stream": False, "keep_alive": self.keep_alive, "options": options or {},
                   "messages": [{"role": "system", "content": system}, msg]}
        if fmt:
            payload["format"] = fmt
        self.calls += 1
        t0 = time.perf_counter()
        r = self._call("POST", "/api/chat", payload, model)
        latency = time.perf_counter() - t0
        if r.get("error"):
            raise LLMError(f"Ollama : {r['error']}")
        ns = 1e-9
        return Reply(content=(r.get("message") or {}).get("content", ""), latency_s=latency,
                     total_s=(r.get("total_duration") or 0) * ns, load_s=(r.get("load_duration") or 0) * ns,
                     prompt_tokens=int(r.get("prompt_eval_count") or 0), output_tokens=int(r.get("eval_count") or 0))
