"""Triagem documental (Gatekeeper): laudo analítico válido × documento a descartar.

A triagem ocorre em duas etapas complementares:

1. **Triagem prévia (offline)** — quando o PDF possui camada de texto, procura-se
   marcadores de certificados institucionais (PAQLF/Embrapa) e ensaios geoquímicos
   (água régia, ICP-OES, CPRM). Se houver evidência clara, o documento é descartado
   sem consumir chamadas ao LLM. Digitalizações e fotos seguem para o modelo.
2. **Triagem pós-extração** — valida a classificação documental devolvida pelo Gemini
   e a existência de amostras com dados numéricos.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import List, Literal, Pattern

from app.schemas.extraction_schema import LaudoExtractionSchema, TipoDocumento

logger = logging.getLogger(__name__)

CategoriaTriagem = Literal["aprovado", "ignorar", "erro"]

_TEXTO_MINIMO_CHARS = 40
_MARCADORES_ESPECIFICOS_MINIMOS = 3


@dataclass(frozen=True)
class DecisaoTriagem:
    categoria: CategoriaTriagem
    tipo_documento: str
    motivo: str

    @property
    def aprovado(self) -> bool:
        return self.categoria == "aprovado"


def _normalizar(texto: str) -> str:
    sem_acentos = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", sem_acentos.lower())


def _compilar(padroes: List[str]) -> List[Pattern[str]]:
    return [re.compile(p) for p in padroes]


# Marcadores específicos de laudos de fertilidade (alto poder discriminante).
_MARCADORES_ESPECIFICOS = _compilar(
    [
        r"\btalhao\b|\bgleba\b",
        r"saturacao por bases|sat\.? por bases|\bv ?%",
        r"\bctc\b|capacidade de troca",
        r"h ?\+ ?al\b",
        r"mmolc|cmolc|meq/100",
        r"materia organica|\bm\.?o\.?\b",
        r"ph ?\(?(cacl2|h2o|agua)",
    ]
)
# Marcadores genéricos (aparecem também em outros documentos).
_MARCADORES_GENERICOS = _compilar(
    [r"fosforo", r"potassio", r"calcio", r"magnesio", r"argila", r"analise (quimica|de solo)", r"amostra"]
)

_MARCADORES_GEOQUIMICOS = _compilar(
    [r"agua regia", r"icp[ -]?(oes|ms|aes)", r"\bcprm\b", r"geoquimic", r"mineralogic", r"digestao"]
)
_MARCADORES_CERTIFICADO = _compilar(
    [
        r"certificado de excelencia",
        r"\bpaqlf\b",
        r"ensaio de proficiencia|programa de proficiencia",
        r"certificamos que",
        r"certificado de (qualidade|proficiencia|participacao)",
    ]
)


def _contar(padroes: List[Pattern[str]], texto: str) -> int:
    return sum(1 for p in padroes if p.search(texto))


class GatekeeperService:
    """Decide se um documento deve seguir para extração ou ser arquivado como ignorado."""

    def triagem_previa(self, texto_extraido: str) -> DecisaoTriagem:
        """Triagem offline baseada na camada de texto do PDF (quando existir)."""
        texto = _normalizar(texto_extraido or "")
        if len(texto) < _TEXTO_MINIMO_CHARS:
            return DecisaoTriagem(
                "aprovado",
                TipoDocumento.LAUDO_ANALITICO_SOLO.value,
                "Sem camada de texto (foto/digitalização): triagem delegada ao modelo multimodal.",
            )

        especificos = _contar(_MARCADORES_ESPECIFICOS, texto)
        geoquimicos = _contar(_MARCADORES_GEOQUIMICOS, texto)
        certificado = _contar(_MARCADORES_CERTIFICADO, texto)

        if (geoquimicos or certificado) and especificos < _MARCADORES_ESPECIFICOS_MINIMOS:
            if geoquimicos >= certificado:
                tipo = TipoDocumento.ENSAIO_GEOQUIMICO
                motivo = (
                    "Ensaio geoquímico/mineiro (ex.: água régia, ICP-OES, CPRM) sem matriz "
                    "de fertilidade do solo."
                )
            else:
                tipo = TipoDocumento.CERTIFICADO_INSTITUCIONAL
                motivo = (
                    "Certificado institucional de qualidade/proficiência (ex.: PAQLF/Embrapa Solos) "
                    "sem amostras de campo."
                )
            logger.info("Triagem prévia descartou o documento: %s", tipo.value)
            return DecisaoTriagem("ignorar", tipo.value, motivo)

        return DecisaoTriagem(
            "aprovado",
            TipoDocumento.LAUDO_ANALITICO_SOLO.value,
            f"Marcadores de laudo de fertilidade detectados ({especificos} específicos).",
        )

    def avaliar_extracao(self, laudo: LaudoExtractionSchema) -> DecisaoTriagem:
        """Valida a classificação do LLM e a presença de dados utilizáveis."""
        tipo = laudo.classificacao_documento
        if tipo != TipoDocumento.LAUDO_ANALITICO_SOLO:
            return DecisaoTriagem("ignorar", tipo.value, laudo.justificativa_classificacao)
        if not laudo.amostras:
            return DecisaoTriagem(
                "erro",
                tipo.value,
                "O documento foi reconhecido como laudo, mas nenhuma amostra pôde ser extraída. "
                "Tente uma imagem mais nítida ou o PDF original.",
            )
        return DecisaoTriagem("aprovado", tipo.value, laudo.justificativa_classificacao)
