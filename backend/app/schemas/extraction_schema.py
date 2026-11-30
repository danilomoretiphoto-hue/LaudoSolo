"""Modelos Pydantic estritos usados como ``response_schema`` do Gemini.

Convenções importantes:

* Todos os campos são *obrigatórios porém anuláveis* (``Optional[...] = Field(...)``).
  Assim o modelo é forçado a emitir todas as chaves e a escrever ``null`` quando o
  valor não consta no laudo, em vez de inventar números.
* Os valores são extraídos **exatamente como impressos** no laudo. A conversão de
  unidades é responsabilidade exclusiva do ``normalizer_service``.
"""

from __future__ import annotations

import math
import re
from enum import Enum
from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TipoDocumento(str, Enum):
    """Classificação documental feita pelo modelo multimodal."""

    LAUDO_ANALITICO_SOLO = "laudo_analitico_solo"
    CERTIFICADO_INSTITUCIONAL = "certificado_institucional"
    ENSAIO_GEOQUIMICO = "ensaio_geoquimico"
    OUTRO_NAO_AGRONOMICO = "outro_nao_agronomico"


class MetodoFosforo(str, Enum):
    """Método de extração do fósforo — nunca misturar tabelas entre métodos."""

    RESINA = "resina"
    MEHLICH1 = "mehlich1"
    BRAY_OLSEN = "bray_olsen"
    DESCONHECIDO = "desconhecido"


class UnidadeCatiao(str, Enum):
    CMOLC_DM3 = "cmolc/dm3"
    MMOLC_DM3 = "mmolc/dm3"
    MG_DM3 = "mg/dm3"
    PPM = "ppm"
    DESCONHECIDA = "desconhecida"


class UnidadeMateriaOrganica(str, Enum):
    G_DM3 = "g/dm3"
    G_KG = "g/kg"
    DAG_KG = "dag/kg"
    PERCENTUAL = "%"
    DESCONHECIDA = "desconhecida"


class UnidadeGranulometria(str, Enum):
    G_KG = "g/kg"
    PERCENTUAL = "%"
    DESCONHECIDA = "desconhecida"


_VALORES_NULOS = {"", "-", "—", "–", "nd", "n/d", "na", "n/a", "nulo", "null", "tr", "traco", "traços"}


def coagir_numero(valor: Any) -> Optional[float]:
    """Converte valores textuais de laudos (``"12,5"``, ``"<1"``, ``"1.234,5"``) em float.

    Devolve ``None`` para valores ausentes ou ilegíveis, nunca levanta exceção.
    """
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        numero = float(valor)
        return numero if math.isfinite(numero) else None
    if isinstance(valor, str):
        texto = valor.strip().lower().replace(" ", "")
        if texto in _VALORES_NULOS:
            return None
        texto = re.sub(r"^[<>≤≥~]+", "", texto)
        if "," in texto and "." in texto:
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", ".")
        try:
            numero = float(texto)
        except ValueError:
            return None
        return numero if math.isfinite(numero) else None
    return None


class MetadadosLaudo(BaseModel):
    """Cabeçalho do laudo (propriedade, laboratório e identificação)."""

    model_config = ConfigDict(str_strip_whitespace=True)

    nome_fazenda: Optional[str] = Field(..., description="Nome da fazenda/propriedade/sítio.")
    localidade: Optional[str] = Field(..., description="Município/UF ou localidade da propriedade.")
    laboratorio: Optional[str] = Field(..., description="Nome do laboratório emissor do laudo.")
    protocolo: Optional[str] = Field(..., description="Número de protocolo/laudo/ordem de serviço.")
    cliente_proprietario: Optional[str] = Field(..., description="Nome do cliente ou proprietário.")
    data_emissao: Optional[str] = Field(..., description="Data de emissão/recebimento, como impressa.")
    cultura: Optional[str] = Field(..., description="Cultura indicada no laudo, se houver.")


class UnidadesLaudo(BaseModel):
    """Unidades de medida declaradas nos cabeçalhos das colunas do laudo."""

    unidade_calcio: UnidadeCatiao = Field(..., description="Unidade da coluna Ca.")
    unidade_magnesio: UnidadeCatiao = Field(..., description="Unidade da coluna Mg.")
    unidade_potassio: UnidadeCatiao = Field(..., description="Unidade da coluna K.")
    unidade_aluminio: UnidadeCatiao = Field(..., description="Unidade da coluna Al.")
    unidade_h_al: UnidadeCatiao = Field(..., description="Unidade da coluna H+Al.")
    unidade_soma_bases: UnidadeCatiao = Field(..., description="Unidade da coluna SB / S.")
    unidade_ctc: UnidadeCatiao = Field(..., description="Unidade da coluna CTC / T.")
    unidade_materia_organica: UnidadeMateriaOrganica = Field(
        ..., description="Unidade da coluna M.O. / matéria orgânica."
    )
    unidade_granulometria: UnidadeGranulometria = Field(
        ..., description="Unidade de argila/silte/areia."
    )


CAMPOS_NUMERICOS_AMOSTRA = (
    "profundidade_inicial_cm",
    "profundidade_final_cm",
    "ph_cacl2",
    "ph_agua",
    "materia_organica",
    "fosforo",
    "potassio",
    "calcio",
    "magnesio",
    "aluminio",
    "h_al",
    "soma_bases",
    "ctc",
    "v_percent",
    "m_percent",
    "enxofre",
    "boro",
    "cobre",
    "ferro",
    "manganes",
    "zinco",
    "argila",
    "silte",
    "areia",
)


class AmostraExtraida(BaseModel):
    """Uma linha do laudo: um talhão numa determinada camada de profundidade."""

    model_config = ConfigDict(str_strip_whitespace=True)

    talhao: str = Field(
        ...,
        description="Identificador do talhão/gleba/área (ex.: '104'). Se inexistente, use o código da amostra ou 'Amostra N'.",
    )
    identificacao_amostra: Optional[str] = Field(..., description="Código/número da amostra no laboratório.")
    profundidade_rotulo: Optional[str] = Field(..., description="Rótulo da profundidade como impresso (ex.: '0-20 cm').")
    profundidade_inicial_cm: Optional[float] = Field(..., description="Profundidade inicial da camada em cm.")
    profundidade_final_cm: Optional[float] = Field(..., description="Profundidade final da camada em cm.")
    ph_cacl2: Optional[float] = Field(..., description="pH em CaCl2.")
    ph_agua: Optional[float] = Field(..., description="pH em água (H2O).")
    materia_organica: Optional[float] = Field(..., description="Matéria orgânica (M.O.), valor impresso.")
    fosforo: Optional[float] = Field(..., description="Fósforo (P), valor impresso em mg/dm3 (= ppm).")
    potassio: Optional[float] = Field(..., description="Potássio (K), valor impresso.")
    calcio: Optional[float] = Field(..., description="Cálcio (Ca), valor impresso.")
    magnesio: Optional[float] = Field(..., description="Magnésio (Mg), valor impresso.")
    aluminio: Optional[float] = Field(..., description="Alumínio trocável (Al3+), valor impresso.")
    h_al: Optional[float] = Field(..., description="Acidez potencial (H+Al), valor impresso.")
    soma_bases: Optional[float] = Field(..., description="Soma de bases (SB ou S), valor impresso.")
    ctc: Optional[float] = Field(..., description="CTC a pH 7 (T), valor impresso.")
    v_percent: Optional[float] = Field(..., description="Saturação por bases V%, valor impresso.")
    m_percent: Optional[float] = Field(..., description="Saturação por alumínio m%, valor impresso.")
    enxofre: Optional[float] = Field(..., description="Enxofre (S-SO4) em mg/dm3.")
    boro: Optional[float] = Field(..., description="Boro (B) em mg/dm3.")
    cobre: Optional[float] = Field(..., description="Cobre (Cu) em mg/dm3.")
    ferro: Optional[float] = Field(..., description="Ferro (Fe) em mg/dm3.")
    manganes: Optional[float] = Field(..., description="Manganês (Mn) em mg/dm3.")
    zinco: Optional[float] = Field(..., description="Zinco (Zn) em mg/dm3.")
    argila: Optional[float] = Field(..., description="Teor de argila, valor impresso.")
    silte: Optional[float] = Field(..., description="Teor de silte, valor impresso.")
    areia: Optional[float] = Field(..., description="Teor de areia total, valor impresso.")

    @field_validator(*CAMPOS_NUMERICOS_AMOSTRA, mode="before")
    @classmethod
    def _coagir_campos_numericos(cls, valor: Any) -> Optional[float]:
        return coagir_numero(valor)


class LaudoExtractionSchema(BaseModel):
    """Esquema raiz devolvido pelo Gemini (``response_schema``)."""

    model_config = ConfigDict(str_strip_whitespace=True)

    classificacao_documento: TipoDocumento = Field(
        ..., description="Tipo do documento recebido, conforme as regras de triagem."
    )
    justificativa_classificacao: str = Field(
        ..., description="Justificativa curta (1-2 frases) da classificação do documento."
    )
    metadados: MetadadosLaudo = Field(..., description="Metadados do cabeçalho do laudo.")
    unidades: UnidadesLaudo = Field(..., description="Unidades declaradas nas colunas do laudo.")
    metodo_fosforo: MetodoFosforo = Field(
        ..., description="Método de extração do P declarado no laudo (resina, mehlich1, bray_olsen)."
    )
    amostras: List[AmostraExtraida] = Field(
        ..., description="Uma entrada por talhão e por camada de profundidade. Vazio se não for laudo."
    )
    observacoes_leitura: Optional[str] = Field(
        ..., description="Ressalvas de leitura (valores ilegíveis, colunas cortadas, etc.)."
    )
