"""Configurações de ambiente e diretórios do LaudoSolo."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

BACKEND_DIR: Path = Path(__file__).resolve().parent.parent
PROJECT_ROOT: Path = BACKEND_DIR.parent

# Variáveis já definidas no ambiente (ex.: Docker) nunca são sobrescritas.
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv(BACKEND_DIR / ".env")


def _env_str(nome: str, padrao: str) -> str:
    valor = os.environ.get(nome)
    return valor.strip() if valor and valor.strip() else padrao


def _env_bool(nome: str, padrao: bool) -> bool:
    valor = os.environ.get(nome)
    if valor is None or not valor.strip():
        return padrao
    return valor.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _env_int(nome: str, padrao: int) -> int:
    valor = os.environ.get(nome)
    if valor is None or not valor.strip():
        return padrao
    try:
        return int(valor.strip())
    except ValueError:
        logger.warning("Valor inválido para %s=%r; a usar %s.", nome, valor, padrao)
        return padrao


def _env_float(nome: str, padrao: float) -> float:
    valor = os.environ.get(nome)
    if valor is None or not valor.strip():
        return padrao
    try:
        return float(valor.strip().replace(",", "."))
    except ValueError:
        logger.warning("Valor inválido para %s=%r; a usar %s.", nome, valor, padrao)
        return padrao


@dataclass(frozen=True)
class Settings:
    """Configuração imutável da aplicação, lida do ambiente."""

    app_name: str
    gemini_api_key: str
    gemini_model: str
    gemini_timeout_s: int
    llm_max_retries: int
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_s: float
    ollama_max_retries: int
    ollama_num_ctx: int
    ollama_num_predict: int
    max_image_dimension: int
    image_jpeg_quality: int
    pdf_render_dpi: int
    pdf_max_pages: int
    storage_dir: Path
    frontend_dir: Optional[Path]
    max_upload_mb: int
    image_max_side_px: int
    watcher_enabled: bool
    watcher_polling: bool
    watcher_workers: int
    watcher_stable_interval_s: float
    watcher_stable_checks: int
    watcher_timeout_s: float
    cors_origins: Tuple[str, ...]
    log_level: str

    @property
    def entrada_dir(self) -> Path:
        return self.storage_dir / "entrada"

    @property
    def processados_dir(self) -> Path:
        return self.storage_dir / "processados"

    @property
    def ignorados_dir(self) -> Path:
        return self.storage_dir / "ignorados"

    @property
    def erros_dir(self) -> Path:
        return self.storage_dir / "erros"

    @property
    def resultados_dir(self) -> Path:
        return self.storage_dir / "resultados"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def ensure_directories(self) -> None:
        """Cria toda a árvore de armazenamento caso ainda não exista."""
        for diretorio in (
            self.entrada_dir,
            self.processados_dir,
            self.ignorados_dir,
            self.erros_dir,
            self.resultados_dir,
        ):
            diretorio.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        storage = Path(_env_str("STORAGE_DIR", str(PROJECT_ROOT / "storage"))).expanduser()
        frontend = Path(_env_str("FRONTEND_DIR", str(PROJECT_ROOT / "frontend"))).expanduser()
        origens = tuple(
            o.strip() for o in _env_str("CORS_ORIGINS", "*").split(",") if o.strip()
        )
        ollama_timeout_s = _env_float("OLLAMA_TIMEOUT_SECONDS", 360.0)
        if ollama_timeout_s < 180.0:
            logger.warning(
                "OLLAMA_TIMEOUT_SECONDS=%s abaixo do mínimo; a usar 180 s.", ollama_timeout_s
            )
            ollama_timeout_s = 180.0
        return cls(
            app_name="LaudoSolo",
            gemini_api_key=_env_str("GEMINI_API_KEY", _env_str("GOOGLE_API_KEY", "")),
            gemini_model=_env_str("GEMINI_MODEL", "gemini-3.8-flash"),
            gemini_timeout_s=max(10, _env_int("GEMINI_TIMEOUT_S", 150)),
            llm_max_retries=max(1, _env_int("LLM_MAX_RETRIES", 3)),
            ollama_base_url=_env_str("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            ollama_model=_env_str("OLLAMA_MODEL", "qwen2.5vl:3b"),
            ollama_timeout_s=ollama_timeout_s,
            ollama_max_retries=max(0, min(5, _env_int("OLLAMA_MAX_RETRIES", 2))),
            ollama_num_ctx=max(2048, min(131072, _env_int("OLLAMA_NUM_CTX", 12288))),
            ollama_num_predict=max(256, min(32768, _env_int("OLLAMA_NUM_PREDICT", 4096))),
            max_image_dimension=max(512, min(4096, _env_int("MAX_IMAGE_DIMENSION", 1800))),
            image_jpeg_quality=max(40, min(95, _env_int("IMAGE_JPEG_QUALITY", 85))),
            pdf_render_dpi=max(72, min(300, _env_int("PDF_RENDER_DPI", 200))),
            pdf_max_pages=max(1, min(10, _env_int("PDF_MAX_PAGES", 1))),
            storage_dir=storage.resolve(),
            frontend_dir=frontend.resolve() if frontend.is_dir() else None,
            max_upload_mb=max(1, _env_int("MAX_UPLOAD_MB", 20)),
            image_max_side_px=max(800, _env_int("IMAGE_MAX_SIDE_PX", 2800)),
            watcher_enabled=_env_bool("WATCHER_ENABLED", True),
            watcher_polling=_env_bool("WATCHER_POLLING", False),
            watcher_workers=max(1, _env_int("WATCHER_WORKERS", 2)),
            watcher_stable_interval_s=max(0.2, _env_float("WATCHER_STABLE_INTERVAL_S", 1.0)),
            watcher_stable_checks=max(2, _env_int("WATCHER_STABLE_CHECKS", 3)),
            watcher_timeout_s=max(5.0, _env_float("WATCHER_TIMEOUT_S", 180.0)),
            cors_origins=origens or ("*",),
            log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Devolve a instância única de configuração."""
    return Settings.from_env()
