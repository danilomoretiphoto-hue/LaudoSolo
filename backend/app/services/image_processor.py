"""Pré-processamento de laudos para o modelo de visão local (Qwen-VL via Ollama).

Modelos de visão locais são sensíveis a resoluções extremas: cada bloco de 28×28 px
vira um *token* visual, e imagens enormes estouram a janela de contexto e a memória.
Este módulo padroniza qualquer entrada numa ou mais imagens JPEG compactas:

1. Deteção do formato por *magic bytes* (nunca confia no ``Content-Type`` do cliente).
2. PDF → rasterização RGB das primeiras ``pdf_max_pages`` páginas a ``pdf_render_dpi`` DPI
   (PyMuPDF), extraindo também a camada de texto para a triagem offline do Gatekeeper.
3. Fotos → correção da orientação EXIF e remoção do canal alfa (fundo branco).
4. Redimensionamento para que o maior lado não exceda ``max_image_dimension``,
   preservando a proporção.
5. Compressão JPEG (``image_jpeg_quality``) e codificação base64 para o payload do Ollama.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass
from typing import List, Tuple

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.exceptions import ArquivoCorrompidoError, ArquivoInvalidoError

try:  # PyMuPDF >= 1.24.3 expõe o módulo ``pymupdf``; versões anteriores apenas ``fitz``.
    import pymupdf
except ImportError:  # pragma: no cover - depende da versão instalada
    import fitz as pymupdf  # type: ignore[no-redef]

try:  # HEIC/HEIF (fotos de iPhone) — opcional
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_DISPONIVEL = True
except Exception:  # noqa: BLE001
    HEIF_DISPONIVEL = False

logger = logging.getLogger(__name__)

MIME_PDF = "application/pdf"
MIME_JPEG = "image/jpeg"
FORMATOS_SUPORTADOS = ("pdf", "jpg", "png", "webp", "heic")
PAGINAS_TEXTO_PREVIA = 6
# Teto de segurança para páginas fora do padrão (pôsteres, plantas): reduz o DPI efetivo.
_LADO_MAXIMO_RENDER_PX = 6000
_PONTOS_POR_POLEGADA = 72.0


# --------------------------------------------------------------------------- #
# Resultado
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class DocumentoProcessado:
    """Documento pronto para o modelo de visão.

    Attributes:
        imagens: JPEGs já redimensionados, um por página enviada ao modelo.
        dimensoes: ``(largura, altura)`` em px de cada imagem de ``imagens``.
        mime_original: formato detetado do ficheiro recebido.
        texto_extraido: camada de texto nativa do PDF (vazia para imagens/digitalizações).
        paginas_total: número de páginas do documento original (1 para imagens).
    """

    imagens: Tuple[bytes, ...]
    dimensoes: Tuple[Tuple[int, int], ...]
    mime_original: str
    texto_extraido: str
    paginas_total: int

    @property
    def paginas_enviadas(self) -> int:
        return len(self.imagens)

    @property
    def mime_type(self) -> str:
        """Formato das imagens processadas (sempre JPEG)."""
        return MIME_JPEG

    def imagens_base64(self) -> List[str]:
        """Imagens codificadas em base64 (campo ``images`` da API ``/api/chat`` do Ollama)."""
        return [codificar_base64(imagem) for imagem in self.imagens]


# --------------------------------------------------------------------------- #
# Funções puras
# --------------------------------------------------------------------------- #
def detectar_mime(dados: bytes) -> str:
    """Identifica PDF/JPEG/PNG/WEBP/HEIC pelos primeiros bytes.

    Raises:
        ArquivoInvalidoError: formato não suportado.
    """
    if dados[:5] == b"%PDF-":
        return MIME_PDF
    if dados[:3] == b"\xff\xd8\xff":
        return MIME_JPEG
    if dados[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        return "image/webp"
    if dados[4:8] == b"ftyp" and dados[8:12] in {b"heic", b"heix", b"heim", b"heis", b"mif1", b"msf1", b"hevc"}:
        return "image/heic"
    raise ArquivoInvalidoError(
        "Formato não suportado. Envie PDF, JPEG, PNG, WEBP ou HEIC.",
        {"formatos_suportados": list(FORMATOS_SUPORTADOS)},
    )


def para_rgb(imagem: Image.Image) -> Image.Image:
    """Converte para RGB, compondo transparências sobre fundo branco."""
    if imagem.mode in ("RGBA", "LA", "P"):
        convertida = imagem.convert("RGBA")
        fundo = Image.new("RGB", convertida.size, (255, 255, 255))
        fundo.paste(convertida, mask=convertida.split()[-1])
        return fundo
    if imagem.mode != "RGB":
        return imagem.convert("RGB")
    return imagem


def redimensionar(imagem: Image.Image, lado_maximo: int) -> Image.Image:
    """Reduz a imagem para que o maior lado seja ``<= lado_maximo`` (nunca amplia)."""
    if max(imagem.size) <= lado_maximo:
        return imagem
    reduzida = imagem.copy()
    reduzida.thumbnail((lado_maximo, lado_maximo), Image.Resampling.LANCZOS)
    return reduzida


def comprimir_jpeg(imagem: Image.Image, qualidade: int) -> bytes:
    """Serializa a imagem RGB como JPEG otimizado."""
    saida = io.BytesIO()
    imagem.save(saida, format="JPEG", quality=qualidade, optimize=True)
    return saida.getvalue()


def codificar_base64(dados: bytes) -> str:
    """Codifica bytes em base64 ASCII (sem prefixo ``data:``)."""
    return base64.b64encode(dados).decode("ascii")


# --------------------------------------------------------------------------- #
# Serviço
# --------------------------------------------------------------------------- #
class ImageProcessor:
    """Converte uploads (PDF/imagem) em JPEGs compactos para o modelo de visão."""

    def __init__(
        self,
        max_dimensao_px: int = 1800,
        qualidade_jpeg: int = 85,
        dpi_pdf: int = 200,
        max_paginas_pdf: int = 1,
    ) -> None:
        self._max_dimensao = max_dimensao_px
        self._qualidade = qualidade_jpeg
        self._dpi = dpi_pdf
        self._max_paginas = max(1, max_paginas_pdf)

    @classmethod
    def from_settings(cls, settings: Settings) -> "ImageProcessor":
        return cls(
            max_dimensao_px=settings.max_image_dimension,
            qualidade_jpeg=settings.image_jpeg_quality,
            dpi_pdf=settings.pdf_render_dpi,
            max_paginas_pdf=settings.pdf_max_pages,
        )

    def processar(self, dados: bytes) -> DocumentoProcessado:
        """Valida, rasteriza (se PDF), redimensiona e comprime o ficheiro recebido.

        Raises:
            ArquivoInvalidoError: ficheiro vazio ou formato não suportado.
            ArquivoCorrompidoError: imagem/PDF ilegível, protegido por senha ou sem páginas.
        """
        if not dados:
            raise ArquivoInvalidoError("O ficheiro enviado está vazio.")
        mime = detectar_mime(dados)
        if mime == MIME_PDF:
            return self._processar_pdf(dados)
        if mime == "image/heic" and not HEIF_DISPONIVEL:
            raise ArquivoInvalidoError("HEIC não suportado neste servidor (instale pillow-heif).")
        return self._processar_imagem(dados, mime)

    # ------------------------------------------------------------------ #
    def _finalizar(self, imagem: Image.Image) -> Tuple[bytes, Tuple[int, int]]:
        pronta = redimensionar(para_rgb(imagem), self._max_dimensao)
        return comprimir_jpeg(pronta, self._qualidade), pronta.size

    def _processar_imagem(self, dados: bytes, mime: str) -> DocumentoProcessado:
        try:
            with Image.open(io.BytesIO(dados)) as original:
                original.load()
                orientada = ImageOps.exif_transpose(original)
                jpeg, tamanho = self._finalizar(orientada)
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
            raise ArquivoCorrompidoError(f"Imagem ilegível ou corrompida: {exc}") from exc
        return DocumentoProcessado(
            imagens=(jpeg,), dimensoes=(tamanho,), mime_original=mime, texto_extraido="", paginas_total=1
        )

    def _dpi_efetivo(self, pagina: "pymupdf.Page") -> float:
        lado_pt = max(pagina.rect.width, pagina.rect.height) or _PONTOS_POR_POLEGADA
        dpi_teto = _LADO_MAXIMO_RENDER_PX / (lado_pt / _PONTOS_POR_POLEGADA)
        return min(float(self._dpi), dpi_teto)

    def _processar_pdf(self, dados: bytes) -> DocumentoProcessado:
        try:
            with pymupdf.open(stream=dados, filetype="pdf") as documento:
                if documento.needs_pass and not documento.authenticate(""):
                    raise ArquivoCorrompidoError("O PDF está protegido por senha.")
                total = documento.page_count
                if total == 0:
                    raise ArquivoCorrompidoError("O PDF não contém páginas legíveis.")

                textos: List[str] = []
                for indice in range(min(total, PAGINAS_TEXTO_PREVIA)):
                    try:
                        textos.append(documento[indice].get_text() or "")
                    except RuntimeError as exc:  # página sem texto extraível
                        logger.debug("Falha ao extrair texto da página %d: %s", indice + 1, exc)

                imagens: List[bytes] = []
                dimensoes: List[Tuple[int, int]] = []
                for indice in range(min(total, self._max_paginas)):
                    pagina = documento[indice]
                    pixmap = pagina.get_pixmap(
                        dpi=int(self._dpi_efetivo(pagina)), colorspace=pymupdf.csRGB, alpha=False
                    )
                    imagem = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
                    jpeg, tamanho = self._finalizar(imagem)
                    imagens.append(jpeg)
                    dimensoes.append(tamanho)
        except ArquivoCorrompidoError:
            raise
        except (RuntimeError, ValueError, OSError, MemoryError) as exc:
            # Os erros do MuPDF (FileDataError, EmptyFileError...) derivam de RuntimeError.
            raise ArquivoCorrompidoError(f"PDF ilegível ou corrompido: {exc}") from exc

        if total > len(imagens):
            logger.info(
                "PDF com %d páginas: %d enviada(s) ao modelo (PDF_MAX_PAGES).", total, len(imagens)
            )
        return DocumentoProcessado(
            imagens=tuple(imagens),
            dimensoes=tuple(dimensoes),
            mime_original=MIME_PDF,
            texto_extraido="\n".join(textos),
            paginas_total=total,
        )
