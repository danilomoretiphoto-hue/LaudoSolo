"""Orquestração do pipeline: ficheiro → triagem → extração → normalização → prescrição."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from app.config import Settings
from app.exceptions import (
    ArquivoGrandeDemaisError,
    ArquivoInvalidoError,
    DocumentoIgnoradoError,
    ErroInternoError,
    ExtracaoError,
    LaudoSoloError,
)
from app.schemas.api_response_schema import LaudoResponse, ParametrosAplicados
from app.services.agronomic_engine import AgronomicEngine, ParametrosPrescricao
from app.services.extraction_service import ExtractionService
from app.services.extractor_ollama import OllamaExtractor
from app.services.gatekeeper_service import GatekeeperService
from app.services.image_processor import DocumentoProcessado, ImageProcessor
from app.services.normalizer_service import NormalizerService
from app.utils.file_handler import FileArchiver, preparar_arquivo
from app.utils.report_store import ReportStore

logger = logging.getLogger(__name__)

Provider = Literal["gemini", "ollama"]


@dataclass(frozen=True)
class ResultadoPipeline:
    status: Literal["processado", "ignorado"]
    report_id: str
    tipo_documento: str
    motivo: str
    laudo: Optional[LaudoResponse] = None


class PipelineService:
    """Caso de uso único, partilhado pelo endpoint de upload e pelo watchdog."""

    def __init__(
        self,
        settings: Settings,
        gatekeeper: GatekeeperService,
        extraction: ExtractionService,
        ollama_extraction: OllamaExtractor,
        image_processor: ImageProcessor,
        normalizer: NormalizerService,
        engine: AgronomicEngine,
        store: ReportStore,
        archiver: FileArchiver,
    ) -> None:
        self._settings = settings
        self._gatekeeper = gatekeeper
        self._extraction = extraction
        self._ollama_extraction = ollama_extraction
        self._image_processor = image_processor
        self._normalizer = normalizer
        self._engine = engine
        self._store = store
        self._archiver = archiver

    # ------------------------------------------------------------------ #
    # Núcleo
    # ------------------------------------------------------------------ #
    def _executar(
        self,
        dados: bytes,
        nome_arquivo: str,
        params: ParametrosPrescricao,
        report_id: str,
        provider: Provider = "gemini",
    ) -> ResultadoPipeline:
        inicio = time.perf_counter()
        if not dados:
            raise ArquivoInvalidoError("O ficheiro enviado está vazio.")
        if len(dados) > self._settings.max_upload_bytes:
            raise ArquivoGrandeDemaisError(
                f"O ficheiro excede o limite de {self._settings.max_upload_mb} MB.",
                {"limite_mb": self._settings.max_upload_mb},
            )

        documento: Optional[DocumentoProcessado] = None
        if provider == "ollama":
            documento = self._image_processor.processar(dados)
            texto_extraido = documento.texto_extraido
        else:
            preparado = preparar_arquivo(dados, self._settings.image_max_side_px)
            texto_extraido = preparado.texto_extraido

        triagem = self._gatekeeper.triagem_previa(texto_extraido)
        if not triagem.aprovado:
            return ResultadoPipeline("ignorado", report_id, triagem.tipo_documento, triagem.motivo)

        if provider == "ollama":
            if documento is None:
                raise ErroInternoError("Documento Ollama não foi preparado.")
            laudo = asyncio.run(self._ollama_extraction.extrair(documento))
            modelo_llm = self._ollama_extraction.modelo
        else:
            laudo = self._extraction.extrair(preparado.dados, preparado.mime_type)
            modelo_llm = self._settings.gemini_model

        decisao = self._gatekeeper.avaliar_extracao(laudo)
        if decisao.categoria == "ignorar":
            return ResultadoPipeline("ignorado", report_id, decisao.tipo_documento, decisao.motivo)
        if decisao.categoria == "erro":
            raise ExtracaoError(decisao.motivo)

        normalizado = self._normalizer.normalizar(laudo)
        if not normalizado.amostras:
            raise ExtracaoError(
                "Nenhuma amostra com valores numéricos foi encontrada no documento.",
                {"observacoes_leitura": laudo.observacoes_leitura},
            )

        talhoes, indicadores = self._engine.analisar_laudo(normalizado, params)

        avisos = list(normalizado.avisos)
        if laudo.observacoes_leitura:
            avisos.append(f"Observações de leitura: {laudo.observacoes_leitura}")

        resposta = LaudoResponse(
            report_id=report_id,
            criado_em=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            arquivo_nome=Path(nome_arquivo).name,
            tipo_documento=decisao.tipo_documento,
            justificativa_triagem=decisao.motivo,
            metadados=laudo.metadados,
            metodo_fosforo=normalizado.metodo_fosforo,
            indicadores=indicadores,
            talhoes=talhoes,
            avisos=avisos,
            parametros=ParametrosAplicados(
                v2_percent=params.v2_percent, prnt_percent=params.prnt_percent
            ),
            modelo_llm=modelo_llm,
            tempo_processamento_s=round(time.perf_counter() - inicio, 2),
        )
        self._store.salvar(resposta)
        return ResultadoPipeline("processado", report_id, decisao.tipo_documento, decisao.motivo, resposta)

    # ------------------------------------------------------------------ #
    # Entrada: upload HTTP
    # ------------------------------------------------------------------ #
    def processar_upload(
        self,
        dados: bytes,
        nome_arquivo: str,
        params: ParametrosPrescricao,
        provider: Provider = "gemini",
    ) -> LaudoResponse:
        """Processa um upload; levanta :class:`LaudoSoloError` em qualquer falha."""
        report_id = uuid.uuid4().hex
        try:
            resultado = self._executar(dados, nome_arquivo, params, report_id, provider)
        except LaudoSoloError as exc:
            if exc.arquivar_em_erros and dados:
                self._archiver.arquivar_bytes(
                    dados, nome_arquivo, "erros", report_id, f"{exc.codigo}: {exc.mensagem}"
                )
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Erro inesperado no pipeline (%s)", nome_arquivo)
            if dados:
                self._archiver.arquivar_bytes(
                    dados, nome_arquivo, "erros", report_id, traceback.format_exc()
                )
            raise ErroInternoError(
                "Erro interno ao processar o laudo.", {"report_id": report_id}
            ) from exc

        if resultado.status == "ignorado":
            self._archiver.arquivar_bytes(
                dados, nome_arquivo, "ignorados", report_id, f"{resultado.tipo_documento}: {resultado.motivo}"
            )
            raise DocumentoIgnoradoError(
                resultado.motivo,
                {"report_id": report_id, "tipo_documento": resultado.tipo_documento},
            )

        self._archiver.arquivar_bytes(
            dados, nome_arquivo, "processados", report_id, f"Resultado: resultados/{report_id}.json"
        )
        if resultado.laudo is None:
            raise ErroInternoError("Resultado do pipeline sem laudo.", {"report_id": report_id})
        return resultado.laudo

    # ------------------------------------------------------------------ #
    # Entrada: pasta monitorizada
    # ------------------------------------------------------------------ #
    def processar_arquivo_entrada(self, caminho: Path) -> None:
        """Processa um ficheiro de ``storage/entrada`` e move-o para o destino adequado."""
        report_id = uuid.uuid4().hex
        try:
            dados = caminho.read_bytes()
            resultado = self._executar(dados, caminho.name, ParametrosPrescricao(), report_id, "gemini")
        except LaudoSoloError as exc:
            if exc.arquivar_em_erros:
                self._encaminhar(caminho, "erros", report_id, f"{exc.codigo}: {exc.mensagem}")
            else:
                logger.error(
                    "Ficheiro %s mantido em entrada (%s: %s).", caminho.name, exc.codigo, exc.mensagem
                )
            return
        except Exception:  # noqa: BLE001
            logger.exception("Erro inesperado ao processar %s", caminho.name)
            self._encaminhar(caminho, "erros", report_id, traceback.format_exc())
            return

        if resultado.status == "ignorado":
            self._encaminhar(
                caminho, "ignorados", report_id, f"{resultado.tipo_documento}: {resultado.motivo}"
            )
        else:
            self._encaminhar(
                caminho, "processados", report_id, f"Resultado: resultados/{report_id}.json"
            )

    def _encaminhar(self, caminho: Path, destino: str, report_id: str, nota: str) -> None:
        try:
            novo = self._archiver.mover(caminho, destino, report_id)
            self._archiver.escrever_log(novo, nota)
            logger.info("%s → %s (%s)", caminho.name, destino, report_id)
        except OSError as exc:
            logger.error("Falha ao mover %s para %s: %s", caminho, destino, exc)
