"""Ponto de entrada FastAPI do LaudoSolo: middlewares, rotas e ciclo de vida."""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Literal, Optional

from fastapi import APIRouter, FastAPI, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.config import Settings, get_settings
from app.exceptions import (
    ArquivoGrandeDemaisError,
    ArquivoInvalidoError,
    LaudoSoloError,
    ParametrosInvalidosError,
)
from app.schemas.api_response_schema import (
    CatalogoResponse,
    ErroDetalhe,
    ErroResponse,
    HealthResponse,
    LaudoResponse,
    UploadResponse,
)
from app.services.agronomic_engine import AgronomicEngine, ParametrosPrescricao
from app.services.catalog_service import CatalogService
from app.services.extraction_service import ExtractionService
from app.services.extractor_ollama import OllamaExtractor
from app.services.gatekeeper_service import GatekeeperService
from app.services.image_processor import ImageProcessor
from app.services.normalizer_service import NormalizerService
from app.services.pipeline_service import PipelineService
from app.utils.file_handler import FileArchiver, FolderWatcher
from app.utils.report_store import ReportStore

logger = logging.getLogger("laudosolo")

_CHUNK_BYTES = 1024 * 1024


def _configurar_logging(nivel: str) -> None:
    logging.basicConfig(
        level=getattr(logging, nivel, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )


def _erro_json(status: int, codigo: str, mensagem: str, detalhes: Optional[Dict[str, Any]] = None) -> JSONResponse:
    corpo = ErroResponse(erro=ErroDetalhe(codigo=codigo, mensagem=mensagem, detalhes=detalhes or {}))
    return JSONResponse(status_code=status, content=corpo.model_dump(mode="json"))


# --------------------------------------------------------------------------- #
# Ciclo de vida
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = get_settings()
    _configurar_logging(settings.log_level)
    settings.ensure_directories()

    catalog = CatalogService()
    extraction = ExtractionService(settings)
    ollama_extraction = OllamaExtractor(settings)
    archiver = FileArchiver(settings)
    store = ReportStore(settings.resultados_dir)
    pipeline = PipelineService(
        settings=settings,
        gatekeeper=GatekeeperService(),
        extraction=extraction,
        ollama_extraction=ollama_extraction,
        image_processor=ImageProcessor.from_settings(settings),
        normalizer=NormalizerService(),
        engine=AgronomicEngine(catalog),
        store=store,
        archiver=archiver,
    )
    app.state.settings = settings
    app.state.catalog = catalog
    app.state.extraction = extraction
    app.state.ollama_extraction = ollama_extraction
    app.state.store = store
    app.state.pipeline = pipeline
    app.state.watcher = None

    if not extraction.configurado:
        logger.warning("GEMINI_API_KEY não definida: processamento Gemini e watcher ficarão indisponíveis.")
    elif settings.watcher_enabled:
        watcher = FolderWatcher(settings, pipeline.processar_arquivo_entrada, archiver)
        try:
            watcher.start()
            app.state.watcher = watcher
        except Exception:  # noqa: BLE001 — a API deve subir mesmo sem o watcher
            logger.exception("Não foi possível iniciar o watcher da pasta de entrada.")

    logger.info(
        "LaudoSolo %s pronto (Gemini: %s).",
        __version__, settings.gemini_model,
    )
    try:
        yield
    finally:
        if app.state.watcher is not None:
            app.state.watcher.stop()


app = FastAPI(
    title="LaudoSolo API",
    description="Leitura inteligente de laudos de solo, normalização e prescrição agronómica.",
    version=__version__,
    lifespan=lifespan,
)

_settings_boot: Settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_settings_boot.cors_origins),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "X-Process-Time"],
)


@app.middleware("http")
async def registar_requisicao(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Adiciona X-Request-ID / X-Process-Time e regista cada requisição da API."""
    request_id = uuid.uuid4().hex[:12]
    inicio = time.perf_counter()
    try:
        resposta = await call_next(request)
    except Exception:  # noqa: BLE001
        logger.exception("[%s] Erro não tratado em %s %s", request_id, request.method, request.url.path)
        resposta = _erro_json(500, "ERRO_INTERNO", "Erro interno do servidor.", {"request_id": request_id})
    duracao = time.perf_counter() - inicio
    resposta.headers["X-Request-ID"] = request_id
    resposta.headers["X-Process-Time"] = f"{duracao:.3f}"
    if request.url.path.startswith("/api/"):
        logger.info(
            "[%s] %s %s → %s (%.2fs)", request_id, request.method, request.url.path, resposta.status_code, duracao
        )
    return resposta


# --------------------------------------------------------------------------- #
# Tratamento de erros → JSON estruturado
# --------------------------------------------------------------------------- #
@app.exception_handler(LaudoSoloError)
async def tratar_erro_dominio(request: Request, exc: LaudoSoloError) -> JSONResponse:
    if exc.http_status >= 500:
        logger.error("%s: %s", exc.codigo, exc.mensagem)
    return _erro_json(exc.http_status, exc.codigo, exc.mensagem, exc.detalhes)


@app.exception_handler(RequestValidationError)
async def tratar_erro_validacao(request: Request, exc: RequestValidationError) -> JSONResponse:
    erros = [
        {"campo": ".".join(str(p) for p in e.get("loc", ())), "mensagem": e.get("msg", "")}
        for e in exc.errors()
    ]
    return _erro_json(422, "REQUISICAO_INVALIDA", "Parâmetros da requisição inválidos.", {"erros": erros})


@app.exception_handler(StarletteHTTPException)
async def tratar_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    codigos = {404: "NAO_ENCONTRADO", 405: "METODO_NAO_PERMITIDO"}
    return _erro_json(exc.status_code, codigos.get(exc.status_code, "ERRO_HTTP"), str(exc.detail))


@app.exception_handler(Exception)
async def tratar_excecao_generica(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Exceção não tratada em %s", request.url.path)
    return _erro_json(500, "ERRO_INTERNO", "Erro interno do servidor.")


# --------------------------------------------------------------------------- #
# Rotas
# --------------------------------------------------------------------------- #
router = APIRouter(prefix="/api/v1", tags=["laudos"])

_RESPOSTAS_ERRO: Dict[int | str, Dict[str, Any]] = {
    413: {"model": ErroResponse, "description": "Ficheiro acima do limite."},
    415: {"model": ErroResponse, "description": "Formato não suportado."},
    422: {"model": ErroResponse, "description": "Documento ignorado, corrompido ou parâmetros inválidos."},
    502: {"model": ErroResponse, "description": "Falha na extração pelo motor selecionado."},
    503: {"model": ErroResponse, "description": "Gemini não configurado ou Ollama indisponível."},
}


async def _ler_upload(arquivo: UploadFile, limite_bytes: int, limite_mb: int) -> bytes:
    """Lê o upload em blocos, abortando cedo se exceder o limite."""
    blocos = []
    total = 0
    try:
        while True:
            bloco = await arquivo.read(_CHUNK_BYTES)
            if not bloco:
                break
            total += len(bloco)
            if total > limite_bytes:
                raise ArquivoGrandeDemaisError(
                    f"O ficheiro excede o limite de {limite_mb} MB.", {"limite_mb": limite_mb}
                )
            blocos.append(bloco)
    finally:
        await arquivo.close()
    if total == 0:
        raise ArquivoInvalidoError("O ficheiro enviado está vazio.")
    return b"".join(blocos)


@router.post(
    "/laudos/upload",
    response_model=UploadResponse,
    summary="Envia um laudo (PDF ou imagem) e devolve o diagnóstico completo",
    responses=_RESPOSTAS_ERRO,
)
async def upload_laudo(
    request: Request,
    arquivo: UploadFile = File(..., description="PDF, JPEG, PNG, WEBP ou HEIC."),
    v2: float = Form(70.0, description="Saturação por bases alvo (V2, %)."),
    prnt: float = Form(85.0, description="PRNT do calcário (%)."),
    provider: Literal["gemini", "ollama"] = Form(
        "gemini", description="Motor de extração: Gemini na nuvem ou Ollama local."
    ),
) -> UploadResponse:
    settings: Settings = request.app.state.settings
    pipeline: PipelineService = request.app.state.pipeline

    try:
        params = ParametrosPrescricao(v2_percent=v2, prnt_percent=prnt)
    except ValueError as exc:
        raise ParametrosInvalidosError(str(exc), {"v2": v2, "prnt": prnt}) from exc

    dados = await _ler_upload(arquivo, settings.max_upload_bytes, settings.max_upload_mb)
    nome = arquivo.filename or "upload"
    laudo: LaudoResponse = await run_in_threadpool(pipeline.processar_upload, dados, nome, params, provider)
    return UploadResponse(
        report_id=laudo.report_id,
        mensagem=f"Laudo processado: {len(laudo.talhoes)} amostra(s) analisada(s).",
        laudo=laudo,
    )


@router.get(
    "/laudos/{report_id}",
    response_model=LaudoResponse,
    summary="Recupera um diagnóstico já calculado",
    responses={404: {"model": ErroResponse, "description": "Laudo inexistente."}},
)
async def obter_laudo(report_id: str, request: Request) -> LaudoResponse:
    store: ReportStore = request.app.state.store
    return await run_in_threadpool(store.obter, report_id)


@router.get(
    "/catalogo",
    response_model=CatalogoResponse,
    summary="Lista os princípios ativos e produtos comerciais equivalentes",
)
async def listar_catalogo(request: Request) -> CatalogoResponse:
    catalogo: CatalogService = request.app.state.catalog
    itens = catalogo.listar()
    return CatalogoResponse(total=len(itens), principios_ativos=itens)


app.include_router(router)


@app.get("/health", response_model=HealthResponse, tags=["sistema"], summary="Estado do sistema")
async def health(request: Request) -> HealthResponse:
    settings: Settings = request.app.state.settings
    watcher: Optional[FolderWatcher] = request.app.state.watcher
    extraction: ExtractionService = request.app.state.extraction
    ollama_extraction: OllamaExtractor = request.app.state.ollama_extraction
    ollama_health = await ollama_extraction.verificar_saude(timeout_s=1.0)
    return HealthResponse(
        status="ok",
        versao=__version__,
        modelo_llm=settings.gemini_model,
        gemini_configurado=extraction.configurado,
        ollama_modelo=settings.ollama_model,
        ollama_disponivel=ollama_health.pronto,
        watcher_ativo=bool(watcher and watcher.ativo),
    )


# --------------------------------------------------------------------------- #
# Frontend estático (execução local sem Docker/Nginx)
# --------------------------------------------------------------------------- #
_frontend: Optional[Path] = _settings_boot.frontend_dir
if _frontend is not None and (_frontend / "index.html").is_file():
    _assets = _frontend / "assets"
    if _assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets)), name="assets")

    @app.get("/", include_in_schema=False)
    async def servir_index() -> FileResponse:
        return FileResponse(_frontend / "index.html")
