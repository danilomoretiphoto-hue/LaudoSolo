"""Modelos de domínio normalizado e de resposta da API para os clientes web."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.extraction_schema import MetadadosLaudo

Severidade = Literal["critico", "atencao", "equilibrado", "indeterminado"]


# --------------------------------------------------------------------------- #
# Catálogo
# --------------------------------------------------------------------------- #
class ProdutoComercial(BaseModel):
    nome: str
    fabricante: str
    observacao: Optional[str] = None


class PrincipioAtivo(BaseModel):
    id: str
    nome: str
    nome_quimico: str
    formula: Optional[str] = None
    categoria: str
    especificacao_tecnica: str
    teores: Dict[str, str] = Field(default_factory=dict)
    indicacao: str
    nutriente_referencia: Optional[str] = None
    teor_referencia_percent: Optional[float] = None
    produtos: List[ProdutoComercial] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Dados normalizados (unidades canónicas)
# --------------------------------------------------------------------------- #
class AmostraNormalizada(BaseModel):
    """Amostra com todas as grandezas na unidade agronómica canónica."""

    talhao: str
    identificacao_amostra: Optional[str] = None
    profundidade_rotulo: Optional[str] = None
    profundidade_inicial_cm: Optional[float] = None
    profundidade_final_cm: Optional[float] = None
    ph_cacl2: Optional[float] = None
    ph_agua: Optional[float] = None
    mo_g_dm3: Optional[float] = None
    p_mg_dm3: Optional[float] = None
    metodo_p: str = "desconhecido"
    k_cmolc: Optional[float] = None
    ca_cmolc: Optional[float] = None
    mg_cmolc: Optional[float] = None
    al_cmolc: Optional[float] = None
    h_al_cmolc: Optional[float] = None
    sb_impresso_cmolc: Optional[float] = None
    ctc_impresso_cmolc: Optional[float] = None
    v_impresso_percent: Optional[float] = None
    m_impresso_percent: Optional[float] = None
    s_mg_dm3: Optional[float] = None
    b_mg_dm3: Optional[float] = None
    cu_mg_dm3: Optional[float] = None
    fe_mg_dm3: Optional[float] = None
    mn_mg_dm3: Optional[float] = None
    zn_mg_dm3: Optional[float] = None
    argila_g_kg: Optional[float] = None
    silte_g_kg: Optional[float] = None
    areia_g_kg: Optional[float] = None
    avisos: List[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Resultados do motor agronómico
# --------------------------------------------------------------------------- #
class BalancoQuimico(BaseModel):
    """Valores efetivos (recalculados quando possível) e auditoria do laudo."""

    sb_cmolc: Optional[float] = None
    ctc_cmolc: Optional[float] = None
    v_percent: Optional[float] = None
    m_percent: Optional[float] = None
    h_al_cmolc: Optional[float] = None
    sb_impresso_cmolc: Optional[float] = None
    ctc_impresso_cmolc: Optional[float] = None
    v_impresso_percent: Optional[float] = None
    m_impresso_percent: Optional[float] = None
    valores_recalculados: bool = False
    inconsistencia_calculo: bool = False
    detalhes_inconsistencia: List[str] = Field(default_factory=list)


class Textura(BaseModel):
    classe: str
    codigo: Literal["muito_argilosa", "argilosa", "media", "arenosa", "indeterminada"]
    origem: Literal["granulometria", "inferida_ctc_mo", "indeterminada"]
    solo_provavel: Optional[str] = None
    argila_g_kg: Optional[float] = None
    observacao: Optional[str] = None


class EquilibrioCationico(BaseModel):
    relacao_ca_mg: Optional[float] = None
    status_ca_mg: Literal["ideal", "baixa", "alta", "indeterminado"] = "indeterminado"
    relacao_mg_k: Optional[float] = None
    status_mg_k: Literal["ideal", "baixa", "alta", "indeterminado"] = "indeterminado"
    saturacao_k_percent: Optional[float] = None
    status_k: Literal["adequada", "baixa", "indeterminado"] = "indeterminado"


class AvaliacaoFosforo(BaseModel):
    valor_mg_dm3: Optional[float] = None
    metodo: str = "desconhecido"
    nivel: Literal["muito_baixo", "baixo", "medio", "adequado", "alto", "muito_alto", "indeterminado"] = (
        "indeterminado"
    )
    nivel_rotulo: str = "Indeterminado"
    tabela_referencia: Optional[str] = None
    faixas: Optional[str] = None


class Prescricao(BaseModel):
    tipo: Literal["calagem", "gessagem", "potassio", "fosforo"]
    titulo: str
    dose_valor: float
    dose_unidade: str
    dose_texto: str
    detalhe: Optional[str] = None
    justificativa: str
    prioridade: Literal["alta", "media", "baixa"]
    principio_ativo: Optional[PrincipioAtivo] = None


class TalhaoResultado(BaseModel):
    talhao: str
    identificacao_amostra: Optional[str] = None
    profundidade_rotulo: str
    profundidade_inicial_cm: Optional[float] = None
    profundidade_final_cm: Optional[float] = None
    camada_superficial: bool = True
    severidade: Severidade = "indeterminado"
    zona_risco: str = "Indeterminada"
    amostra: AmostraNormalizada
    balanco: BalancoQuimico
    textura: Textura
    equilibrio: Optional[EquilibrioCationico] = None
    fosforo: AvaliacaoFosforo
    prescricoes: List[Prescricao] = Field(default_factory=list)
    avisos: List[str] = Field(default_factory=list)


class MediaFosforo(BaseModel):
    metodo: str
    media_mg_dm3: float
    amostras: int


class IndicadoresExecutivos(BaseModel):
    media_v_percent: Optional[float] = None
    talhoes_criticos: int = 0
    total_talhoes: int = 0
    total_amostras: int = 0
    media_fosforo: List[MediaFosforo] = Field(default_factory=list)


class ParametrosAplicados(BaseModel):
    v2_percent: float
    prnt_percent: float


# --------------------------------------------------------------------------- #
# Respostas HTTP
# --------------------------------------------------------------------------- #
class LaudoResponse(BaseModel):
    report_id: str
    status: Literal["processado"] = "processado"
    criado_em: str
    arquivo_nome: str
    tipo_documento: str
    justificativa_triagem: str
    metadados: MetadadosLaudo
    metodo_fosforo: str
    indicadores: IndicadoresExecutivos
    talhoes: List[TalhaoResultado]
    avisos: List[str] = Field(default_factory=list)
    parametros: ParametrosAplicados
    modelo_llm: str
    tempo_processamento_s: float


class UploadResponse(BaseModel):
    sucesso: bool = True
    report_id: str
    mensagem: str
    laudo: LaudoResponse


class ErroDetalhe(BaseModel):
    codigo: str
    mensagem: str
    detalhes: Dict[str, Any] = Field(default_factory=dict)


class ErroResponse(BaseModel):
    sucesso: bool = False
    erro: ErroDetalhe


class HealthResponse(BaseModel):
    status: str
    versao: str
    modelo_llm: str
    gemini_configurado: bool
    ollama_modelo: str
    ollama_disponivel: bool
    watcher_ativo: bool


class CatalogoResponse(BaseModel):
    total: int
    principios_ativos: List[PrincipioAtivo]
