"""Tratamento de ficheiros: validação, preparação de imagens/PDF, arquivo e watchdog.

Contém:

* :func:`detectar_mime` — deteção por *magic bytes* (não confia no Content-Type do cliente);
* :func:`preparar_arquivo` — otimiza fotos de telemóvel (EXIF, redimensionamento) e valida PDFs;
* :class:`FileArchiver` — move/guarda ficheiros em processados, ignorados e erros (com log);
* :class:`FolderWatcher` — monitorização contínua de ``storage/entrada/`` com ``watchdog``,
  tratando ficheiros ainda em transferência (tamanho instável ou bloqueados).
"""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Set

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserver

from app.config import Settings
from app.exceptions import ArquivoCorrompidoError, ArquivoInvalidoError

try:  # HEIC/HEIF (fotos de iPhone) — opcional
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_DISPONIVEL = True
except Exception:  # noqa: BLE001
    HEIF_DISPONIVEL = False

logger = logging.getLogger(__name__)

EXTENSOES_SUPORTADAS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
EXTENSOES_TEMPORARIAS = (".tmp", ".part", ".partial", ".crdownload", ".download", ".filepart", ".swp")
PAGINAS_TEXTO_PREVIA = 6


# --------------------------------------------------------------------------- #
# Deteção e preparação
# --------------------------------------------------------------------------- #
def detectar_mime(dados: bytes) -> str:
    """Identifica PDF/JPEG/PNG/WEBP/HEIC pelos primeiros bytes."""
    if dados[:5] == b"%PDF-":
        return "application/pdf"
    if dados[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if dados[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        return "image/webp"
    if dados[4:8] == b"ftyp" and dados[8:12] in {b"heic", b"heix", b"heim", b"heis", b"mif1", b"msf1", b"hevc"}:
        return "image/heic"
    raise ArquivoInvalidoError(
        "Formato não suportado. Envie PDF, JPEG, PNG, WEBP ou HEIC.",
        {"formatos_suportados": ["pdf", "jpg", "png", "webp", "heic"]},
    )


@dataclass(frozen=True)
class ArquivoPreparado:
    """Conteúdo pronto para o LLM, com texto nativo do PDF (se existir)."""

    dados: bytes
    mime_type: str
    texto_extraido: str
    paginas: int


def _preparar_imagem(dados: bytes, lado_maximo: int) -> ArquivoPreparado:
    try:
        with Image.open(io.BytesIO(dados)) as imagem:
            imagem.load()
            imagem = ImageOps.exif_transpose(imagem)
            if imagem.mode in ("RGBA", "LA", "P"):
                convertida = imagem.convert("RGBA")
                fundo = Image.new("RGB", convertida.size, (255, 255, 255))
                fundo.paste(convertida, mask=convertida.split()[-1])
                imagem = fundo
            elif imagem.mode != "RGB":
                imagem = imagem.convert("RGB")
            if max(imagem.size) > lado_maximo:
                imagem.thumbnail((lado_maximo, lado_maximo), Image.Resampling.LANCZOS)
            saida = io.BytesIO()
            imagem.save(saida, format="JPEG", quality=90, optimize=True)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ArquivoCorrompidoError(f"Imagem ilegível ou corrompida: {exc}") from exc
    return ArquivoPreparado(dados=saida.getvalue(), mime_type="image/jpeg", texto_extraido="", paginas=1)


def _preparar_pdf(dados: bytes) -> ArquivoPreparado:
    try:
        leitor = PdfReader(io.BytesIO(dados))
        if leitor.is_encrypted:
            try:
                if not leitor.decrypt(""):
                    raise ArquivoCorrompidoError("O PDF está protegido por senha.")
            except ArquivoCorrompidoError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ArquivoCorrompidoError("O PDF está protegido por senha.") from exc
        paginas = len(leitor.pages)
        if paginas == 0:
            raise ArquivoCorrompidoError("O PDF não contém páginas.")
        partes = []
        for pagina in leitor.pages[:PAGINAS_TEXTO_PREVIA]:
            try:
                partes.append(pagina.extract_text() or "")
            except Exception as exc:  # noqa: BLE001 — página sem texto extraível
                logger.debug("Falha ao extrair texto de página do PDF: %s", exc)
    except ArquivoCorrompidoError:
        raise
    except (PyPdfError, ValueError, OSError, KeyError, AttributeError, RecursionError) as exc:
        raise ArquivoCorrompidoError(f"PDF ilegível ou corrompido: {exc}") from exc
    return ArquivoPreparado(
        dados=dados, mime_type="application/pdf", texto_extraido="\n".join(partes), paginas=paginas
    )


def preparar_arquivo(dados: bytes, lado_maximo_px: int = 2800) -> ArquivoPreparado:
    """Valida e otimiza o ficheiro recebido (buffer em memória)."""
    if not dados:
        raise ArquivoInvalidoError("O ficheiro enviado está vazio.")
    mime = detectar_mime(dados)
    if mime == "application/pdf":
        return _preparar_pdf(dados)
    if mime == "image/heic" and not HEIF_DISPONIVEL:
        raise ArquivoInvalidoError("HEIC não suportado neste servidor (instale pillow-heif).")
    return _preparar_imagem(dados, lado_maximo_px)


# --------------------------------------------------------------------------- #
# Arquivo de ficheiros
# --------------------------------------------------------------------------- #
def sanitizar_nome(nome: str) -> str:
    """Remove caminhos e caracteres perigosos de um nome de ficheiro."""
    base = Path(nome.replace("\\", "/")).name or "arquivo"
    limpo = re.sub(r"[^\w.\-]+", "_", base, flags=re.UNICODE).strip("._") or "arquivo"
    return limpo[-120:]


class FileArchiver:
    """Move ou grava ficheiros nas pastas de destino com nomes únicos."""

    def __init__(self, settings: Settings) -> None:
        self._destinos = {
            "processados": settings.processados_dir,
            "ignorados": settings.ignorados_dir,
            "erros": settings.erros_dir,
        }
        for pasta in self._destinos.values():
            pasta.mkdir(parents=True, exist_ok=True)

    def _caminho_unico(self, destino: str, nome: str, prefixo: Optional[str]) -> Path:
        pasta = self._destinos[destino]
        carimbo = datetime.now().strftime("%Y%m%d_%H%M%S")
        partes = [carimbo] + ([prefixo] if prefixo else []) + [sanitizar_nome(nome)]
        candidato = pasta / "_".join(partes)
        contador = 1
        while candidato.exists():
            candidato = pasta / f"{candidato.stem}_{contador}{candidato.suffix}"
            contador += 1
        return candidato

    def arquivar_bytes(
        self, dados: bytes, nome_original: str, destino: str, report_id: str, nota: Optional[str] = None
    ) -> Optional[Path]:
        """Grava o buffer recebido por upload no destino; nunca levanta exceção."""
        try:
            caminho = self._caminho_unico(destino, nome_original, report_id[:8])
            caminho.write_bytes(dados)
            if nota is not None:
                self.escrever_log(caminho, nota)
            return caminho
        except OSError as exc:
            logger.error("Não foi possível arquivar '%s' em %s: %s", nome_original, destino, exc)
            return None

    def mover(self, origem: Path, destino: str, report_id: Optional[str] = None) -> Path:
        """Move um ficheiro da pasta de entrada para o destino."""
        caminho = self._caminho_unico(destino, origem.name, report_id[:8] if report_id else None)
        shutil.move(str(origem), str(caminho))
        return caminho

    @staticmethod
    def escrever_log(arquivo: Path, conteudo: str) -> None:
        """Escreve ``<arquivo>.log`` ao lado do ficheiro arquivado."""
        try:
            registo = f"[{datetime.now().isoformat(timespec='seconds')}]\n{conteudo}\n"
            Path(f"{arquivo}.log").write_text(registo, encoding="utf-8")
        except OSError as exc:
            logger.error("Não foi possível escrever o log de %s: %s", arquivo, exc)


# --------------------------------------------------------------------------- #
# Watchdog
# --------------------------------------------------------------------------- #
def aguardar_arquivo_estavel(
    caminho: Path, intervalo_s: float = 1.0, verificacoes: int = 3, timeout_s: float = 180.0
) -> bool:
    """Espera até o ficheiro terminar de ser copiado/gravado.

    Considera estável quando tamanho e *mtime* permanecem iguais em ``verificacoes``
    leituras consecutivas, o ficheiro abre para leitura e (no Windows) pode ser renomeado
    para si próprio, o que falha enquanto outro processo mantém o bloqueio.
    """
    limite = time.monotonic() + timeout_s
    ultimo: Optional[tuple] = None
    estaveis = 0
    while time.monotonic() < limite:
        try:
            info = caminho.stat()
        except FileNotFoundError:
            return False
        except OSError:
            time.sleep(intervalo_s)
            continue

        assinatura = (info.st_size, info.st_mtime_ns)
        if info.st_size > 0 and assinatura == ultimo:
            estaveis += 1
        else:
            estaveis = 0
        ultimo = assinatura

        if estaveis >= verificacoes - 1:
            try:
                with open(caminho, "rb"):
                    pass
                os.rename(caminho, caminho)
                return True
            except FileNotFoundError:
                return False
            except OSError:
                estaveis = 0  # ainda bloqueado por outro processo
        time.sleep(intervalo_s)
    return False


def _ignorar_nome(nome: str) -> bool:
    minusculo = nome.lower()
    return (
        minusculo.startswith((".", "~$"))
        or minusculo.endswith(EXTENSOES_TEMPORARIAS)
        or minusculo in {"thumbs.db", "desktop.ini"}
    )


class _EntradaEventHandler(FileSystemEventHandler):
    """Encaminha eventos de criação/movimentação para o :class:`FolderWatcher`."""

    def __init__(self, watcher: "FolderWatcher") -> None:
        super().__init__()
        self._watcher = watcher

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.agendar(Path(os.fsdecode(event.src_path)))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._watcher.agendar(Path(os.fsdecode(event.dest_path)))


class FolderWatcher:
    """Monitoriza ``storage/entrada/`` e processa cada ficheiro num pool de threads."""

    def __init__(
        self,
        settings: Settings,
        callback: Callable[[Path], None],
        archiver: FileArchiver,
    ) -> None:
        self._settings = settings
        self._pasta: Path = settings.entrada_dir
        self._callback = callback
        self._archiver = archiver
        self._em_processamento: Set[Path] = set()
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=settings.watcher_workers, thread_name_prefix="entrada-worker"
        )
        self._observer: Optional[Observer] = None  # type: ignore[valid-type]
        self._ativo = False

    @property
    def ativo(self) -> bool:
        return self._ativo and self._observer is not None and self._observer.is_alive()

    def start(self) -> None:
        """Inicia o observador e processa ficheiros já existentes na pasta."""
        if self._ativo:
            return
        self._pasta.mkdir(parents=True, exist_ok=True)
        classe = PollingObserver if self._settings.watcher_polling else Observer
        self._observer = classe()
        self._observer.schedule(_EntradaEventHandler(self), str(self._pasta), recursive=False)
        self._observer.daemon = True
        self._observer.start()
        self._ativo = True
        logger.info(
            "Watcher iniciado em %s (%s).",
            self._pasta,
            "polling" if self._settings.watcher_polling else "eventos nativos",
        )
        for existente in sorted(self._pasta.iterdir()):
            if existente.is_file():
                self.agendar(existente)

    def stop(self) -> None:
        """Encerra o observador e o pool de trabalho."""
        self._ativo = False
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=5)
            except RuntimeError as exc:
                logger.debug("Observador já parado: %s", exc)
        self._executor.shutdown(wait=False, cancel_futures=True)
        logger.info("Watcher encerrado.")

    def agendar(self, caminho: Path) -> None:
        """Agenda o processamento de um ficheiro (idempotente por caminho)."""
        if _ignorar_nome(caminho.name):
            return
        with self._lock:
            if caminho in self._em_processamento:
                return
            self._em_processamento.add(caminho)
        try:
            self._executor.submit(self._processar, caminho)
        except RuntimeError:
            with self._lock:
                self._em_processamento.discard(caminho)

    def _processar(self, caminho: Path) -> None:
        try:
            estavel = aguardar_arquivo_estavel(
                caminho,
                intervalo_s=self._settings.watcher_stable_interval_s,
                verificacoes=self._settings.watcher_stable_checks,
                timeout_s=self._settings.watcher_timeout_s,
            )
            if not caminho.exists():
                return
            if not estavel:
                self._mover_para_erros(
                    caminho, "Tempo esgotado à espera de que a transferência do ficheiro terminasse."
                )
                return
            if caminho.suffix.lower() not in EXTENSOES_SUPORTADAS:
                self._mover_para_erros(
                    caminho, f"Extensão '{caminho.suffix}' não suportada. Aceites: {sorted(EXTENSOES_SUPORTADAS)}."
                )
                return
            logger.info("Processando ficheiro da entrada: %s", caminho.name)
            self._callback(caminho)
        except Exception:  # noqa: BLE001 — um ficheiro nunca derruba o watcher
            logger.exception("Erro inesperado ao processar %s", caminho)
            if caminho.exists():
                self._mover_para_erros(caminho, "Erro inesperado no processamento (ver log do servidor).")
        finally:
            with self._lock:
                self._em_processamento.discard(caminho)

    def _mover_para_erros(self, caminho: Path, motivo: str) -> None:
        try:
            destino = self._archiver.mover(caminho, "erros")
            self._archiver.escrever_log(destino, motivo)
            logger.warning("Ficheiro %s movido para erros: %s", caminho.name, motivo)
        except OSError as exc:
            logger.error("Não foi possível mover %s para erros: %s", caminho, exc)
