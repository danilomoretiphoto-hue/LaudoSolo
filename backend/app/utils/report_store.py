"""Persistência em disco (JSON) dos diagnósticos calculados."""

from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path

from pydantic import ValidationError

from app.exceptions import ErroInternoError, LaudoNaoEncontradoError
from app.schemas.api_response_schema import LaudoResponse

logger = logging.getLogger(__name__)

_REGEX_ID = re.compile(r"^[0-9a-f]{32}$")


class ReportStore:
    """Guarda e recupera :class:`LaudoResponse` em ``storage/resultados/<id>.json``."""

    def __init__(self, pasta: Path) -> None:
        self._pasta = pasta
        self._pasta.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _caminho(self, report_id: str) -> Path:
        if not _REGEX_ID.match(report_id):
            raise LaudoNaoEncontradoError(
                "Identificador de laudo inválido.", {"report_id": report_id}
            )
        return self._pasta / f"{report_id}.json"

    def salvar(self, laudo: LaudoResponse) -> None:
        """Escrita atómica (ficheiro temporário + replace)."""
        caminho = self._caminho(laudo.report_id)
        temporario = caminho.with_suffix(".json.tmp")
        try:
            with self._lock:
                temporario.write_text(laudo.model_dump_json(indent=2), encoding="utf-8")
                os.replace(temporario, caminho)
        except OSError as exc:
            raise ErroInternoError(f"Não foi possível gravar o resultado: {exc}") from exc

    def obter(self, report_id: str) -> LaudoResponse:
        caminho = self._caminho(report_id)
        if not caminho.is_file():
            raise LaudoNaoEncontradoError(
                "Laudo não encontrado.", {"report_id": report_id}
            )
        try:
            return LaudoResponse.model_validate_json(caminho.read_text(encoding="utf-8"))
        except (OSError, ValidationError) as exc:
            logger.error("Resultado corrompido %s: %s", caminho, exc)
            raise ErroInternoError("O resultado armazenado está corrompido.") from exc
