"""Esquema da saída bruta do modelo de visão local (Qwen-VL via Ollama).

Modelos pequenos (2–7 B parâmetros) erram formatação com frequência: números como
texto (``"1,5"``), unidades escritas de formas diferentes (``"mmol c/dm³"``), chaves
ausentes ou listas no lugar de objetos. Por isso este esquema é **tolerante**:

* todos os campos são opcionais e chaves desconhecidas são ignoradas;
* números passam por :func:`coagir_numero` (vírgula decimal, ``"<0,5"``, ``"-"``);
* unidades, método de P e classificação são normalizados por sinónimos.

:meth:`VlmLaudo.para_extracao` converte o resultado para o esquema canónico interno
(:class:`LaudoExtractionSchema`), consumido sem alterações pelo Gatekeeper, pelo
normalizador e pelo motor agronómico.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.extraction_schema import (
    AmostraExtraida,
    LaudoExtractionSchema,
    MetadadosLaudo,
    MetodoFosforo,
    TipoDocumento,
    UnidadeCatiao,
    UnidadeGranulometria,
    UnidadeMateriaOrganica,
    UnidadesLaudo,
    coagir_numero,
)

_E = TypeVar("_E", UnidadeCatiao, UnidadeMateriaOrganica, UnidadeGranulometria)

_TEXTOS_NULOS = {"", "-", "—", "–", "null", "none", "nulo", "n/a", "na", "nd", "n/d", "desconhecido", "desconhecida"}

# Campos que, juntos, só aparecem em laudos de fertilidade (não em ensaios geoquímicos).
_CAMPOS_PH = ("ph_cacl2", "ph_h2o")
_CAMPOS_COMPLEXO_TROCA = ("h_al", "sb", "ctc", "v_percent")


# --------------------------------------------------------------------------- #
# Normalização de texto, unidades e categorias
# --------------------------------------------------------------------------- #
def _chave(texto: str) -> str:
    """Minúsculas, sem acentos, sem espaços e com ³ → 3 (para comparar unidades)."""
    sem_acentos = unicodedata.normalize("NFKD", texto.replace("³", "3")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", "", sem_acentos.lower())


def texto_opcional(valor: Any) -> Optional[str]:
    """Converte para ``str`` limpa ou ``None`` quando vazio/marcador nulo."""
    if valor is None or isinstance(valor, (dict, list)):
        return None
    texto = str(valor).strip()
    return None if texto.lower() in _TEXTOS_NULOS else texto


def normalizar_unidade_catiao(valor: Any) -> UnidadeCatiao:
    """Mapeia variações (``cmol(+)/dm³``, ``meq/100cm3``, ``mmolc``, ``ppm``) para a enumeração."""
    texto = texto_opcional(valor)
    if texto is None:
        return UnidadeCatiao.DESCONHECIDA
    chave = _chave(texto)
    if "mmol" in chave or "meq/dm3" in chave or "meq/l" in chave:
        return UnidadeCatiao.MMOLC_DM3
    if "cmol" in chave or "meq/100" in chave:
        return UnidadeCatiao.CMOLC_DM3
    if "ppm" in chave:
        return UnidadeCatiao.PPM
    if chave.startswith("mg/"):
        return UnidadeCatiao.MG_DM3
    return UnidadeCatiao.DESCONHECIDA


def normalizar_unidade_mo(valor: Any) -> UnidadeMateriaOrganica:
    """Mapeia ``g/dm3``, ``g/kg``, ``dag/kg`` e ``%`` (M.O.)."""
    texto = texto_opcional(valor)
    if texto is None:
        return UnidadeMateriaOrganica.DESCONHECIDA
    chave = _chave(texto)
    if "dag" in chave:
        return UnidadeMateriaOrganica.DAG_KG
    if "%" in chave or "percent" in chave:
        return UnidadeMateriaOrganica.PERCENTUAL
    if chave.startswith("g/kg"):
        return UnidadeMateriaOrganica.G_KG
    if chave.startswith("g/dm") or chave.startswith("g/l"):
        return UnidadeMateriaOrganica.G_DM3
    return UnidadeMateriaOrganica.DESCONHECIDA


def normalizar_unidade_granulometria(valor: Any) -> UnidadeGranulometria:
    """Mapeia ``g/kg`` e ``%`` (``dag/kg`` equivale a %)."""
    texto = texto_opcional(valor)
    if texto is None:
        return UnidadeGranulometria.DESCONHECIDA
    chave = _chave(texto)
    if "dag" in chave or "%" in chave or "percent" in chave:
        return UnidadeGranulometria.PERCENTUAL
    if chave.startswith("g/kg"):
        return UnidadeGranulometria.G_KG
    return UnidadeGranulometria.DESCONHECIDA


def normalizar_metodo_fosforo(valor: Any) -> MetodoFosforo:
    """Resina, Mehlich-1 (``duplo ácido``/``Carolina do Norte``) ou Bray/Olsen.

    Mehlich-3 e textos ambíguos tornam-se ``desconhecido``: as tabelas de interpretação
    nunca devem ser misturadas entre métodos.
    """
    texto = texto_opcional(valor)
    if texto is None:
        return MetodoFosforo.DESCONHECIDO
    chave = re.sub(r"[^a-z0-9]", "", _chave(texto))
    if "resin" in chave:
        return MetodoFosforo.RESINA
    if "mehlich3" in chave or chave == "m3":
        return MetodoFosforo.DESCONHECIDO
    if "mehlich" in chave or "duploacido" in chave or "carolina" in chave or chave in {"m1", "mehlich1"}:
        return MetodoFosforo.MEHLICH1
    if "bray" in chave or "olsen" in chave:
        return MetodoFosforo.BRAY_OLSEN
    return MetodoFosforo.DESCONHECIDO


def normalizar_classificacao(valor: Any) -> Optional[TipoDocumento]:
    """Classificação documental; ``None`` quando o modelo não a informou."""
    texto = texto_opcional(valor)
    if texto is None:
        return None
    chave = _chave(texto)
    for tipo in TipoDocumento:
        if chave == tipo.value:
            return tipo
    if "laudo" in chave or "solo" in chave or "fertilidade" in chave:
        return TipoDocumento.LAUDO_ANALITICO_SOLO
    if "certificado" in chave or "proficiencia" in chave:
        return TipoDocumento.CERTIFICADO_INSTITUCIONAL
    if "geoquim" in chave or "mineral" in chave:
        return TipoDocumento.ENSAIO_GEOQUIMICO
    return TipoDocumento.OUTRO_NAO_AGRONOMICO


def _moda(valores: Iterable[_E], desconhecida: _E) -> tuple[_E, bool]:
    """Unidade mais frequente entre as amostras e se houve divergência entre elas."""
    contagem = Counter(v for v in valores if v != desconhecida)
    if not contagem:
        return desconhecida, False
    return contagem.most_common(1)[0][0], len(contagem) > 1


# --------------------------------------------------------------------------- #
# Modelos
# --------------------------------------------------------------------------- #
class VlmMetadados(BaseModel):
    """Cabeçalho do laudo conforme devolvido pelo modelo de visão."""

    model_config = ConfigDict(extra="ignore")

    laboratorio: Optional[str] = None
    numero_laudo: Optional[str] = None
    data_emissao: Optional[str] = None
    proprietario: Optional[str] = None
    municipio_uf: Optional[str] = None
    fazenda: Optional[str] = None
    cultura: Optional[str] = None

    @field_validator("*", mode="before")
    @classmethod
    def _texto(cls, valor: Any) -> Optional[str]:
        return texto_opcional(valor)


_CAMPOS_NUMERICOS_VLM = (
    "ph_cacl2", "ph_h2o", "materia_organica", "p", "k", "ca", "mg", "al", "h_al",
    "sb", "ctc", "v_percent", "m_percent", "s_so4", "b", "cu", "fe", "mn", "zn",
    "argila_percent", "silte_percent", "areia_percent",
)


class VlmAmostra(BaseModel):
    """Uma linha do laudo (talhão × profundidade) como lida pelo modelo de visão.

    Os campos do contrato original da especificação são mantidos; ``codigo_amostra``,
    ``unidade_k``, ``sb``, ``ctc``, ``v_percent``, ``m_percent``, micronutrientes e
    silte/areia são extensões opcionais que permitem a auditoria estequiométrica.
    """

    model_config = ConfigDict(extra="ignore")

    identificacao: Optional[str] = None
    codigo_amostra: Optional[str] = None
    profundidade: Optional[str] = None
    ph_cacl2: Optional[float] = None
    ph_h2o: Optional[float] = None
    materia_organica: Optional[float] = None
    unidade_mo: UnidadeMateriaOrganica = UnidadeMateriaOrganica.DESCONHECIDA
    p: Optional[float] = None
    unidade_p: Optional[str] = None
    k: Optional[float] = None
    unidade_k: UnidadeCatiao = UnidadeCatiao.DESCONHECIDA
    ca: Optional[float] = None
    mg: Optional[float] = None
    al: Optional[float] = None
    h_al: Optional[float] = None
    unidade_bases: UnidadeCatiao = UnidadeCatiao.DESCONHECIDA
    sb: Optional[float] = None
    ctc: Optional[float] = None
    v_percent: Optional[float] = None
    m_percent: Optional[float] = None
    s_so4: Optional[float] = None
    b: Optional[float] = None
    cu: Optional[float] = None
    fe: Optional[float] = None
    mn: Optional[float] = None
    zn: Optional[float] = None
    argila_percent: Optional[float] = None
    silte_percent: Optional[float] = None
    areia_percent: Optional[float] = None
    unidade_granulometria: UnidadeGranulometria = UnidadeGranulometria.DESCONHECIDA

    @field_validator("identificacao", "codigo_amostra", "profundidade", "unidade_p", mode="before")
    @classmethod
    def _texto(cls, valor: Any) -> Optional[str]:
        return texto_opcional(valor)

    @field_validator(*_CAMPOS_NUMERICOS_VLM, mode="before")
    @classmethod
    def _numero(cls, valor: Any) -> Optional[float]:
        return coagir_numero(valor)

    @field_validator("unidade_bases", "unidade_k", mode="before")
    @classmethod
    def _unidade_catiao(cls, valor: Any) -> UnidadeCatiao:
        return normalizar_unidade_catiao(valor)

    @field_validator("unidade_mo", mode="before")
    @classmethod
    def _unidade_mo(cls, valor: Any) -> UnidadeMateriaOrganica:
        return normalizar_unidade_mo(valor)

    @field_validator("unidade_granulometria", mode="before")
    @classmethod
    def _unidade_granulometria(cls, valor: Any) -> UnidadeGranulometria:
        return normalizar_unidade_granulometria(valor)

    def tem_dados_de_fertilidade(self) -> bool:
        """pH e complexo de troca juntos: assinatura de um laudo de fertilidade."""
        tem_ph = any(getattr(self, c) is not None for c in _CAMPOS_PH)
        tem_troca = any(getattr(self, c) is not None for c in _CAMPOS_COMPLEXO_TROCA)
        return tem_ph and tem_troca


class VlmLaudo(BaseModel):
    """Raiz do JSON devolvido pelo modelo de visão local."""

    model_config = ConfigDict(extra="ignore")

    classificacao_documento: Optional[TipoDocumento] = None
    justificativa_classificacao: Optional[str] = None
    metadados: VlmMetadados = Field(default_factory=VlmMetadados)
    metodo_fosforo: MetodoFosforo = MetodoFosforo.DESCONHECIDO
    amostras: List[VlmAmostra] = Field(default_factory=list)
    observacoes_leitura: Optional[str] = None

    @field_validator("classificacao_documento", mode="before")
    @classmethod
    def _classificacao(cls, valor: Any) -> Optional[TipoDocumento]:
        return normalizar_classificacao(valor)

    @field_validator("justificativa_classificacao", "observacoes_leitura", mode="before")
    @classmethod
    def _texto(cls, valor: Any) -> Optional[str]:
        if isinstance(valor, list):
            valor = "; ".join(str(v) for v in valor if v)
        return texto_opcional(valor)

    @field_validator("metadados", mode="before")
    @classmethod
    def _metadados(cls, valor: Any) -> Dict[str, Any]:
        return valor if isinstance(valor, dict) else {}

    @field_validator("metodo_fosforo", mode="before")
    @classmethod
    def _metodo(cls, valor: Any) -> MetodoFosforo:
        return normalizar_metodo_fosforo(valor)

    @field_validator("amostras", mode="before")
    @classmethod
    def _amostras(cls, valor: Any) -> List[Dict[str, Any]]:
        if isinstance(valor, dict):
            valor = [valor]
        if not isinstance(valor, list):
            return []
        return [item for item in valor if isinstance(item, dict)]

    # ------------------------------------------------------------------ #
    # Conversão para o esquema canónico interno
    # ------------------------------------------------------------------ #
    def para_extracao(self) -> LaudoExtractionSchema:
        """Converte a leitura bruta em :class:`LaudoExtractionSchema`.

        * As unidades por amostra são consolidadas na unidade mais frequente do laudo
          (divergências são registadas em ``observacoes_leitura``).
        * ``unidade_bases`` aplica-se a Ca, Mg, Al, H+Al, SB e CTC; o K usa ``unidade_k``
          e, na falta dela, a unidade é inferida pelo normalizador pela magnitude.
        * Granulometria usa ``unidade_granulometria``; sem ela, o normalizador infere a
          unidade (e emite aviso). Valores > 100 declarados em % são tratados como g/kg.
        * Nenhuma conversão numérica é feita aqui: isso cabe ao normalizador.
        """
        notas: List[str] = []
        amostras = self.amostras

        un_bases, div_bases = _moda((a.unidade_bases for a in amostras), UnidadeCatiao.DESCONHECIDA)
        un_k, div_k = _moda((a.unidade_k for a in amostras), UnidadeCatiao.DESCONHECIDA)
        un_mo, div_mo = _moda((a.unidade_mo for a in amostras), UnidadeMateriaOrganica.DESCONHECIDA)
        if div_bases or div_k or div_mo:
            notas.append(
                "Unidades divergentes entre amostras; adotada a mais frequente "
                f"(bases: {un_bases.value}; K: {un_k.value}; M.O.: {un_mo.value})."
            )

        # Sem unidade declarada, o normalizador infere % × g/kg pela soma argila+silte+areia.
        un_gran, _ = _moda((a.unidade_granulometria for a in amostras), UnidadeGranulometria.DESCONHECIDA)
        granulometria = [
            v for a in amostras for v in (a.argila_percent, a.silte_percent, a.areia_percent) if v is not None
        ]
        if un_gran == UnidadeGranulometria.PERCENTUAL and granulometria and max(granulometria) > 100.0:
            un_gran = UnidadeGranulometria.G_KG
            notas.append("Granulometria declarada em % com valores > 100: interpretada em g/kg.")

        classificacao = self.classificacao_documento or TipoDocumento.LAUDO_ANALITICO_SOLO
        justificativa = self.justificativa_classificacao or "Classificação feita pelo modelo de visão local."
        if classificacao != TipoDocumento.LAUDO_ANALITICO_SOLO and any(
            a.tem_dados_de_fertilidade() for a in amostras
        ):
            notas.append(
                f"O modelo classificou o documento como '{classificacao.value}', mas extraiu pH e "
                "complexo de troca; tratado como laudo de fertilidade."
            )
            classificacao = TipoDocumento.LAUDO_ANALITICO_SOLO
            justificativa = "Tabela com pH e complexo de troca (classificação corrigida pela validação)."

        unidades = UnidadesLaudo(
            unidade_calcio=un_bases,
            unidade_magnesio=un_bases,
            unidade_potassio=un_k,
            unidade_aluminio=un_bases,
            unidade_h_al=un_bases,
            unidade_soma_bases=un_bases,
            unidade_ctc=un_bases,
            unidade_materia_organica=un_mo,
            unidade_granulometria=un_gran,
        )
        md = self.metadados
        metadados = MetadadosLaudo(
            nome_fazenda=md.fazenda,
            localidade=md.municipio_uf,
            laboratorio=md.laboratorio,
            protocolo=md.numero_laudo,
            cliente_proprietario=md.proprietario,
            data_emissao=md.data_emissao,
            cultura=md.cultura,
        )
        extraidas = [
            AmostraExtraida(
                talhao=a.identificacao or a.codigo_amostra or f"Amostra {indice}",
                identificacao_amostra=a.codigo_amostra,
                profundidade_rotulo=a.profundidade,
                profundidade_inicial_cm=None,
                profundidade_final_cm=None,
                ph_cacl2=a.ph_cacl2,
                ph_agua=a.ph_h2o,
                materia_organica=a.materia_organica,
                fosforo=a.p,
                potassio=a.k,
                calcio=a.ca,
                magnesio=a.mg,
                aluminio=a.al,
                h_al=a.h_al,
                soma_bases=a.sb,
                ctc=a.ctc,
                v_percent=a.v_percent,
                m_percent=a.m_percent,
                enxofre=a.s_so4,
                boro=a.b,
                cobre=a.cu,
                ferro=a.fe,
                manganes=a.mn,
                zinco=a.zn,
                argila=a.argila_percent,
                silte=a.silte_percent,
                areia=a.areia_percent,
            )
            for indice, a in enumerate(amostras, start=1)
        ]

        observacoes = "; ".join(filter(None, [self.observacoes_leitura, *notas])) or None
        return LaudoExtractionSchema(
            classificacao_documento=classificacao,
            justificativa_classificacao=justificativa,
            metadados=metadados,
            unidades=unidades,
            metodo_fosforo=self.metodo_fosforo,
            amostras=extraidas if classificacao == TipoDocumento.LAUDO_ANALITICO_SOLO else [],
            observacoes_leitura=observacoes,
        )
