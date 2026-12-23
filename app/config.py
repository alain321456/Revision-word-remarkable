"""Settings from .env (simple KEY=VALUE file next to the app, no extra dependency). Paths are relative to the repository folder."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def _bool(v: str) -> bool:
    return v.strip().lower() in ("1", "true", "oui", "yes", "on")


def _path(v: str, default: Path) -> Path:
    if not v:
        return default
    p = Path(os.path.expandvars(os.path.expanduser(v)))
    return p if p.is_absolute() else ROOT / p


@dataclass
class Settings:
    root: Path = ROOT
    docs_dir: Path = ROOT / "documents"        # the Word files under revision (the reference files)
    inbox_dir: Path = ROOT / "retours"         # annotated PDFs dropped by Power Automate
    data_dir: Path = ROOT / "data"
    remarkable_dir: Path | None = None         # where the reMarkable token lives (default: data_dir)
    web_dir: Path = ROOT / "web"
    ai_engine: str = "auto"                    # auto | api | claude-code (auto: API if a key is set, else Claude Code)
    ollama_url: str = "http://127.0.0.1:11434"  # local reading (« Local », « Script + IA »)
    ollama_model: str = "qwen2.5vl:7b"         # local vision model (data/modeles.json may add others for the bench)
    claude_code_path: str = ""                 # claude.exe / claude.cmd if not found on PATH
    claude_code_model: str = "sonnet"
    anthropic_api_key: str = ""
    claude_model: str = "claude-sonnet-5-5"
    claude_url: str = "https://api.anthropic.com/v1/messages"
    pdf_engine: str = "word"                   # word | libreoffice
    rm_width: float = 1404                     # reMarkable stroke grid (« Récupérer de la tablette »), checked in J0
    rm_height: float = 1872
    remarkable_folder: str = ""                # "" = root of « Mon reMarkable » (fast); a folder name = searched once
    done_folder: str = ""                      # folder where a document goes once fetched from the tablet ("" = stays in place)
    auto_send_new: bool = True
    author: str = "Révision reMarkable"        # author of the tracked changes
    comment_author: str = "Note"              # author of the blue comments in Word (user choice, as in agent-taches)
    verify_author: str = "Agent révision"
    poll_seconds: float = 5
    backup_keep: int = 20
    host: str = "127.0.0.1"
    port: int = 0
    idle_quit_minutes: int = 0                 # 0 = keeps running (it must be there when an annotated PDF comes back)

    def __post_init__(self):
        if self.remarkable_dir is None:
            self.remarkable_dir = self.data_dir

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def engine(self) -> str:
        if self.ai_engine in ("api", "claude-code"):
            return self.ai_engine
        return "api" if self.anthropic_api_key else "claude-code"


def load(env_file: Path | None = None, **overrides) -> Settings:
    env = {**_read_env(env_file or ROOT / ".env"),  # RW_DOCS_DIR etc. in the environment override .env (tests)
           **{k[3:]: v for k, v in os.environ.items() if k.startswith("RW_")}}
    if os.environ.get("ANTHROPIC_API_KEY"):
        env["ANTHROPIC_API_KEY"] = os.environ["ANTHROPIC_API_KEY"]
    s = Settings()
    s.docs_dir = _path(env.get("DOCS_DIR", ""), s.docs_dir)
    s.inbox_dir = _path(env.get("INBOX_DIR", ""), s.inbox_dir)
    s.anthropic_api_key = env.get("ANTHROPIC_API_KEY", "")
    s.ai_engine = env.get("AI_ENGINE", s.ai_engine).strip().lower() or "auto"
    s.claude_code_path = env.get("CLAUDE_CODE_PATH", "")
    s.ollama_url = env.get("OLLAMA_URL", "").strip() or s.ollama_url
    s.ollama_model = env.get("OLLAMA_MODEL", "").strip() or s.ollama_model
    s.claude_code_model = env.get("CLAUDE_CODE_MODEL", s.claude_code_model)
    s.claude_model = env.get("CLAUDE_MODEL", s.claude_model)
    s.claude_url = env.get("CLAUDE_URL", s.claude_url)
    s.pdf_engine = env.get("PDF_ENGINE", s.pdf_engine).lower()
    s.remarkable_folder = env.get("REMARKABLE_FOLDER", s.remarkable_folder)
    s.rm_width = float(env.get("RM_WIDTH", s.rm_width) or s.rm_width)
    s.rm_height = float(env.get("RM_HEIGHT", s.rm_height) or s.rm_height)
    s.auto_send_new = _bool(env.get("AUTO_SEND_NEW", "true"))
    s.author = env.get("AUTHOR", s.author)
    s.comment_author = env.get("COMMENT_AUTHOR", s.comment_author)
    s.poll_seconds = float(env.get("POLL_SECONDS", s.poll_seconds))
    s.backup_keep = int(env.get("BACKUP_KEEP", s.backup_keep))
    s.port = int(env.get("PORT", 0) or 0)
    s.idle_quit_minutes = int(env.get("IDLE_QUIT_MINUTES", s.idle_quit_minutes))
    for k, v in overrides.items():
        setattr(s, k, v)
    if "remarkable_dir" not in overrides:  # the token lives with the data (data_dir may have been changed above)
        s.remarkable_dir = s.data_dir
    return s
