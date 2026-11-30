"""Motor agronómico: estequiometria do complexo de troca, textura e prescrição.

Todas as funções de cálculo são puras e documentadas com a respetiva equação para
facilitar auditoria técnica e testes unitários.

Decisões de projeto relevantes (documentadas para transparência agronómica):

* Inconsistência de cálculo: SB e CTC são comparados em erro relativo (> 5% **e**
  > 0,05 cmolc/dm³, para absorver o arredondamento dos laboratórios); V% e m% são
  comparados em pontos percentuais absolutos (> 5 p.p.).
* Calagem é prescrita para camadas superficiais (início < 20 cm). Em subsuperfície
  (início ≥ 20 cm) aplica-se o critério de gessagem, pois o calcário não se move no perfil.
* Níveis de P são interpretados com a tabela do método informado (Resina/IAC ou
  Mehlich-1/Embrapa Cerrados, esta última por classe textural). Bray/Olsen e método
  desconhecido não são classificados.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.schemas.api_response_schema import (
    AmostraNormalizada,
    AvaliacaoFosforo,
    BalancoQuimico,
    EquilibrioCationico,
    IndicadoresExecutivos,
    MediaFosforo,
    PrincipioAtivo,
    Prescricao,
    Severidade,
    TalhaoResultado,
    Textura,
)
from app.services.catalog_service import (
    CALCARIO_CALCITICO,
    CALCARIO_DOLOMITICO,
    CLORETO_POTASSIO,
    GESSO_AGRICOLA,
    SULFATO_POTASSIO,
    SUPERFOSFATO_SIMPLES,
    SUPERFOSFATO_TRIPLO,
    CatalogService,
)
from app.services.normalizer_service import LaudoNormalizado

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Constantes agronómicas
# --------------------------------------------------------------------------- #
LIMITE_SUBSUPERFICIE_CM: float = 20.0
V_ZONA_CRITICA: float = 50.0
V2_PADRAO: float = 70.0
PRNT_PADRAO: float = 85.0
TOLERANCIA_RELATIVA_PERCENT: float = 5.0
TOLERANCIA_ABSOLUTA_CMOLC: float = 0.05
TOLERANCIA_PONTOS_PERCENTUAIS: float = 5.0

GESSO_AL_LIMITE_CMOLC: float = 0.5
GESSO_M_LIMITE_PERCENT: float = 20.0
GESSO_CA_LIMITE_CMOLC: float = 0.4
GESSO_DOSE_MINIMA_T_HA: float = 1.0
GESSO_DOSE_MAXIMA_T_HA: float = 1.5
GESSO_FATOR_ARGILA: float = 50.0  # NG (kg/ha) = 50 × %argila

CA_MG_IDEAL: Tuple[float, float] = (3.0, 4.0)
MG_K_IDEAL: Tuple[float, float] = (3.0, 4.0)
SATURACAO_K_MINIMA_PERCENT: float = 3.0
MG_ADEQUADO_CMOLC: float = 0.8
ENXOFRE_DEFICIENTE_MG_DM3: float = 10.0

MG_K_POR_CMOLC: float = 391.0
KG_HA_POR_MG_DM3: float = 2.0  # camada 0–20 cm, densidade ≈ 1 kg/dm³
K_PARA_K2O: float = 1.2046

# Dose de referência de P2O5 (kg/ha) para níveis deficientes.
DOSE_P2O5_KG_HA: Dict[str, float] = {"muito_baixo": 100.0, "baixo": 60.0}

# Tabelas de interpretação do P (mg/dm³). Cada lista traz limites superiores
# inclusivos de [muito_baixo, baixo, medio, (adequado|alto)]; acima disso, o último nível.
_P_RESINA_LIMITES: List[Tuple[float, str]] = [
    (6.0, "muito_baixo"),
    (15.0, "baixo"),
    (40.0, "medio"),
    (80.0, "alto"),
]
_P_MEHLICH_LIMITES: Dict[str, List[float]] = {
    "arenosa": [6.0, 12.0, 18.0],
    "media": [5.0, 10.0, 15.0],
    "argilosa": [3.0, 5.0, 8.0],
    "muito_argilosa": [2.0, 3.0, 4.0],
}
_P_MEHLICH_FAIXA_ARGILA: Dict[str, str] = {
    "arenosa": "argila ≤ 15%",
    "media": "argila 16–35%",
    "argilosa": "argila 36–60%",
    "muito_argilosa": "argila > 60%",
}
_ROTULOS_P: Dict[str, str] = {
    "muito_baixo": "Muito baixo",
    "baixo": "Baixo",
    "medio": "Médio",
    "adequado": "Adequado",
    "alto": "Alto",
    "muito_alto": "Muito alto",
    "indeterminado": "Indeterminado",
}


@dataclass(frozen=True)
class ParametrosPrescricao:
    """Parâmetros configuráveis da calagem (padrão: V2 = 70% e PRNT = 85%)."""

    v2_percent: float = V2_PADRAO
    prnt_percent: float = PRNT_PADRAO

    def __post_init__(self) -> None:
        if not (0.0 < self.v2_percent <= 100.0):
            raise ValueError("V2 deve estar no intervalo (0, 100].")
        if not (0.0 < self.prnt_percent <= 100.0):
            raise ValueError("PRNT deve estar no intervalo (0, 100].")


@dataclass(frozen=True)
class AvaliacaoGessagem:
    dose_t_ha: float
    gatilhos: Tuple[str, ...]
    metodo: str


# --------------------------------------------------------------------------- #
# Utilitários
# --------------------------------------------------------------------------- #
def _fmt(valor: float, casas: int = 1) -> str:
    """Formata número no padrão brasileiro (vírgula decimal, ponto de milhar)."""
    texto = f"{valor:,.{casas}f}"
    return texto.replace(",", "§").replace(".", ",").replace("§", ".")


def _arred(valor: Optional[float], casas: int = 4) -> Optional[float]:
    return None if valor is None else round(valor, casas)


# --------------------------------------------------------------------------- #
# Estequiometria do complexo de troca
# --------------------------------------------------------------------------- #
def calcular_sb(ca: Optional[float], mg: Optional[float], k: Optional[float]) -> Optional[float]:
    """SB = Ca + Mg + K (cmolc/dm³). ``None`` se algum componente faltar."""
    if ca is None or mg is None or k is None:
        return None
    return ca + mg + k


def calcular_ctc(sb: Optional[float], h_al: Optional[float]) -> Optional[float]:
    """CTC (T) = SB + (H+Al)."""
    if sb is None or h_al is None:
        return None
    return sb + h_al


def calcular_v(sb: Optional[float], ctc: Optional[float]) -> Optional[float]:
    """V% = SB / CTC × 100."""
    if sb is None or ctc is None or ctc <= 0:
        return None
    return sb / ctc * 100.0


def calcular_m(al: Optional[float], sb: Optional[float]) -> Optional[float]:
    """m% = Al / (SB + Al) × 100."""
    if al is None or sb is None or (sb + al) <= 0:
        return None
    return al / (sb + al) * 100.0


def _diverge_cmolc(calculado: Optional[float], impresso: Optional[float]) -> bool:
    if calculado is None or impresso is None:
        return False
    diferenca = abs(calculado - impresso)
    if diferenca <= TOLERANCIA_ABSOLUTA_CMOLC:
        return False
    referencia = abs(impresso) if impresso != 0 else abs(calculado)
    return diferenca / referencia * 100.0 > TOLERANCIA_RELATIVA_PERCENT


def _diverge_percentual(calculado: Optional[float], impresso: Optional[float]) -> bool:
    if calculado is None or impresso is None:
        return False
    return abs(calculado - impresso) > TOLERANCIA_PONTOS_PERCENTUAIS


def calcular_balanco(amostra: AmostraNormalizada) -> BalancoQuimico:
    """Recalcula SB, CTC, V% e m% e audita contra os valores impressos no laudo."""
    detalhes: List[str] = []

    sb_calc = calcular_sb(amostra.ca_cmolc, amostra.mg_cmolc, amostra.k_cmolc)
    sb_ef = sb_calc if sb_calc is not None else amostra.sb_impresso_cmolc

    h_al = amostra.h_al_cmolc
    h_al_derivado = False
    if h_al is None and amostra.ctc_impresso_cmolc is not None and amostra.sb_impresso_cmolc is not None:
        derivado = amostra.ctc_impresso_cmolc - amostra.sb_impresso_cmolc
        if derivado >= 0:
            h_al = derivado
            h_al_derivado = True

    ctc_calc = None if h_al_derivado else calcular_ctc(sb_ef, h_al)
    ctc_ef = ctc_calc if ctc_calc is not None else amostra.ctc_impresso_cmolc

    v_calc = calcular_v(sb_ef, ctc_ef)
    m_calc = calcular_m(amostra.al_cmolc, sb_ef)
    v_ef = v_calc if v_calc is not None else amostra.v_impresso_percent
    m_ef = m_calc if m_calc is not None else amostra.m_impresso_percent

    if _diverge_cmolc(sb_calc, amostra.sb_impresso_cmolc):
        detalhes.append(
            f"SB recalculada ({sb_calc:.2f}) difere da impressa ({amostra.sb_impresso_cmolc:.2f} cmolc/dm³)."
        )
    if _diverge_cmolc(ctc_calc, amostra.ctc_impresso_cmolc):
        detalhes.append(
            f"CTC recalculada ({ctc_calc:.2f}) difere da impressa ({amostra.ctc_impresso_cmolc:.2f} cmolc/dm³)."
        )
    if _diverge_percentual(v_calc, amostra.v_impresso_percent):
        detalhes.append(
            f"V% recalculado ({v_calc:.1f}%) difere do impresso ({amostra.v_impresso_percent:.1f}%)."
        )
    if _diverge_percentual(m_calc, amostra.m_impresso_percent):
        detalhes.append(
            f"m% recalculado ({m_calc:.1f}%) difere do impresso ({amostra.m_impresso_percent:.1f}%)."
        )

    return BalancoQuimico(
        sb_cmolc=_arred(sb_ef),
        ctc_cmolc=_arred(ctc_ef),
        v_percent=_arred(v_ef),
        m_percent=_arred(m_ef),
        h_al_cmolc=_arred(h_al),
        sb_impresso_cmolc=amostra.sb_impresso_cmolc,
        ctc_impresso_cmolc=amostra.ctc_impresso_cmolc,
        v_impresso_percent=amostra.v_impresso_percent,
        m_impresso_percent=amostra.m_impresso_percent,
        valores_recalculados=sb_calc is not None,
        inconsistencia_calculo=bool(detalhes),
        detalhes_inconsistencia=detalhes,
    )


# --------------------------------------------------------------------------- #
# Textura
# --------------------------------------------------------------------------- #
def classificar_textura(
    argila_g_kg: Optional[float],
    ctc_cmolc: Optional[float] = None,
    mo_g_dm3: Optional[float] = None,
) -> Textura:
    """Classifica a textura pela argila (g/kg) ou infere por CTC e M.O. se ausente."""
    if argila_g_kg is not None:
        if argila_g_kg > 600.0:
            return Textura(
                classe="Muito Argilosa",
                codigo="muito_argilosa",
                origem="granulometria",
                argila_g_kg=argila_g_kg,
                solo_provavel="Elevada probabilidade de Latossolo Vermelho ou Latossolo Vermelho-Amarelo ácrico",
            )
        if argila_g_kg >= 350.0:
            return Textura(
                classe="Argilosa",
                codigo="argilosa",
                origem="granulometria",
                argila_g_kg=argila_g_kg,
                solo_provavel="Provável Latossolo Vermelho-Escuro ou Nitossolo",
            )
        if argila_g_kg >= 150.0:
            return Textura(
                classe="Média",
                codigo="media",
                origem="granulometria",
                argila_g_kg=argila_g_kg,
                solo_provavel="Textura média",
            )
        return Textura(
            classe="Arenosa",
            codigo="arenosa",
            origem="granulometria",
            argila_g_kg=argila_g_kg,
            solo_provavel="Provável Neossolo Quartzarênico",
        )

    if ctc_cmolc is not None and mo_g_dm3 is not None:
        if ctc_cmolc < 6.0 and mo_g_dm3 <= 15.0:
            return Textura(
                classe="Provável Arenosa / Média-Arenosa",
                codigo="arenosa",
                origem="inferida_ctc_mo",
                observacao="Alto risco de lixiviação (CTC < 6,0 cmolc/dm³ e M.O. ≤ 15 g/dm³).",
            )
        if ctc_cmolc >= 10.0 and mo_g_dm3 >= 25.0:
            return Textura(
                classe="Provável Argilosa",
                codigo="argilosa",
                origem="inferida_ctc_mo",
                observacao="Inferida por CTC ≥ 10,0 cmolc/dm³ e M.O. ≥ 25 g/dm³.",
            )
    return Textura(
        classe="Indeterminada",
        codigo="indeterminada",
        origem="indeterminada",
        observacao="Sem granulometria nem combinação CTC × M.O. conclusiva.",
    )


# --------------------------------------------------------------------------- #
# Severidade
# --------------------------------------------------------------------------- #
def classificar_severidade(v_percent: Optional[float], v2: float = V2_PADRAO) -> Tuple[Severidade, str]:
    """Agrupa por zona de risco: crítica (V<50), manutenção (50≤V<V2), equilibrada (V≥V2)."""
    if v_percent is None:
        return "indeterminado", "Indeterminada"
    if v_percent < V_ZONA_CRITICA:
        return "critico", "Zona Crítica"
    if v_percent < v2:
        return "atencao", "Zona de Manutenção"
    return "equilibrado", "Zona Equilibrada"


# --------------------------------------------------------------------------- #
# Calagem
# --------------------------------------------------------------------------- #
def calcular_necessidade_calagem(
    v1_percent: float,
    ctc_cmolc: float,
    v2_percent: float = V2_PADRAO,
    prnt_percent: float = PRNT_PADRAO,
) -> float:
    """NC (t/ha) = (V2 − V1) × CTC / PRNT. Devolve 0 quando V1 ≥ V2."""
    if prnt_percent <= 0:
        raise ValueError("PRNT deve ser positivo.")
    if v1_percent >= v2_percent:
        return 0.0
    return max(0.0, (v2_percent - v1_percent) * ctc_cmolc / prnt_percent)


def escolher_calcario(relacao_ca_mg: Optional[float], mg_cmolc: Optional[float]) -> str:
    """Calcítico quando Mg já é suficiente e Ca/Mg < 3; caso contrário, dolomítico."""
    if (
        relacao_ca_mg is not None
        and mg_cmolc is not None
        and relacao_ca_mg < CA_MG_IDEAL[0]
        and mg_cmolc >= MG_ADEQUADO_CMOLC
    ):
        return CALCARIO_CALCITICO
    return CALCARIO_DOLOMITICO


# --------------------------------------------------------------------------- #
# Gessagem
# --------------------------------------------------------------------------- #
def avaliar_gessagem(
    al_cmolc: Optional[float],
    m_percent: Optional[float],
    ca_cmolc: Optional[float],
    argila_g_kg: Optional[float],
) -> Optional[AvaliacaoGessagem]:
    """Avalia a necessidade de gesso em subsuperfície; ``None`` se nenhum gatilho disparar."""
    gatilhos: List[str] = []
    if al_cmolc is not None and al_cmolc > GESSO_AL_LIMITE_CMOLC:
        gatilhos.append(f"Al³⁺ = {_fmt(al_cmolc, 2)} cmolc/dm³ (> 0,5)")
    if m_percent is not None and m_percent > GESSO_M_LIMITE_PERCENT:
        gatilhos.append(f"m% = {_fmt(m_percent, 1)}% (> 20%)")
    if ca_cmolc is not None and ca_cmolc < GESSO_CA_LIMITE_CMOLC:
        gatilhos.append(f"Ca²⁺ = {_fmt(ca_cmolc, 2)} cmolc/dm³ (< 0,4)")
    if not gatilhos:
        return None

    if argila_g_kg is not None:
        argila_percent = argila_g_kg / 10.0
        ng_kg_ha = GESSO_FATOR_ARGILA * argila_percent
        return AvaliacaoGessagem(
            dose_t_ha=round(ng_kg_ha / 1000.0, 2),
            gatilhos=tuple(gatilhos),
            metodo=f"NG = 50 × %argila = 50 × {_fmt(argila_percent, 1)} = {_fmt(ng_kg_ha, 0)} kg/ha",
        )
    dose = GESSO_DOSE_MAXIMA_T_HA if len(gatilhos) >= 2 else GESSO_DOSE_MINIMA_T_HA
    return AvaliacaoGessagem(
        dose_t_ha=dose,
        gatilhos=tuple(gatilhos),
        metodo="Dose fixa de 1,0–1,5 t/ha (1,5 t/ha com ≥ 2 gatilhos; sem argila para NG = 50 × %argila)",
    )


# --------------------------------------------------------------------------- #
# Equilíbrio catiónico e potássio
# --------------------------------------------------------------------------- #
def _status_faixa(valor: float, faixa: Tuple[float, float]) -> str:
    if valor < faixa[0]:
        return "baixa"
    if valor > faixa[1]:
        return "alta"
    return "ideal"


def avaliar_equilibrio(
    ca: Optional[float], mg: Optional[float], k: Optional[float], ctc: Optional[float]
) -> EquilibrioCationico:
    """Relações Ca/Mg e Mg/K (ideal 3:1–4:1) e saturação por K (%K = K/CTC × 100)."""
    resultado = EquilibrioCationico()
    if ca is not None and mg is not None and mg > 0:
        relacao = ca / mg
        resultado.relacao_ca_mg = round(relacao, 2)
        resultado.status_ca_mg = _status_faixa(relacao, CA_MG_IDEAL)  # type: ignore[assignment]
    if mg is not None and k is not None and k > 0:
        relacao = mg / k
        resultado.relacao_mg_k = round(relacao, 2)
        resultado.status_mg_k = _status_faixa(relacao, MG_K_IDEAL)  # type: ignore[assignment]
    if k is not None and ctc is not None and ctc > 0:
        saturacao = k / ctc * 100.0
        resultado.saturacao_k_percent = round(saturacao, 2)
        resultado.status_k = "baixa" if saturacao < SATURACAO_K_MINIMA_PERCENT else "adequada"
    return resultado


def calcular_dose_k2o(
    k_cmolc: float, ctc_cmolc: float, alvo_saturacao_percent: float = SATURACAO_K_MINIMA_PERCENT
) -> float:
    """K₂O (kg/ha) necessário para elevar o K a ``alvo`` % da CTC (camada 0–20 cm).

    ΔK (cmolc/dm³) × 391 → mg/dm³ de K; × 2 → kg K/ha; × 1,2046 → kg K₂O/ha.
    """
    k_alvo = ctc_cmolc * alvo_saturacao_percent / 100.0
    delta = max(0.0, k_alvo - k_cmolc)
    return delta * MG_K_POR_CMOLC * KG_HA_POR_MG_DM3 * K_PARA_K2O


# --------------------------------------------------------------------------- #
# Fósforo
# --------------------------------------------------------------------------- #
def classificar_fosforo(
    p_mg_dm3: Optional[float], metodo: str, textura_codigo: str
) -> AvaliacaoFosforo:
    """Classifica o P pela tabela do método informado (nunca cruza Resina × Mehlich-1)."""
    base = AvaliacaoFosforo(valor_mg_dm3=p_mg_dm3, metodo=metodo)
    if p_mg_dm3 is None:
        base.tabela_referencia = "P não informado no laudo"
        return base

    if metodo == "resina":
        nivel = "muito_alto"
        for limite, nome in _P_RESINA_LIMITES:
            if p_mg_dm3 <= limite:
                nivel = nome
                break
        base.nivel = nivel  # type: ignore[assignment]
        base.nivel_rotulo = _ROTULOS_P[nivel]
        base.tabela_referencia = "P-resina (IAC, Boletim 100 — culturas anuais)"
        base.faixas = "≤ 6 muito baixo · 7–15 baixo · 16–40 médio · 41–80 alto · > 80 muito alto"
        return base

    if metodo == "mehlich1":
        limites = _P_MEHLICH_LIMITES.get(textura_codigo)
        if limites is None:
            base.tabela_referencia = (
                "Mehlich-1 (Embrapa Cerrados) depende da classe textural: informe a granulometria."
            )
            return base
        nomes = ["muito_baixo", "baixo", "medio"]
        nivel = "adequado"
        for limite, nome in zip(limites, nomes):
            if p_mg_dm3 <= limite:
                nivel = nome
                break
        base.nivel = nivel  # type: ignore[assignment]
        base.nivel_rotulo = _ROTULOS_P[nivel]
        base.tabela_referencia = f"P-Mehlich-1 (Embrapa Cerrados — {_P_MEHLICH_FAIXA_ARGILA[textura_codigo]})"
        base.faixas = (
            f"≤ {limites[0]:g} muito baixo · ≤ {limites[1]:g} baixo · ≤ {limites[2]:g} médio · "
            f"> {limites[2]:g} adequado"
        )
        return base

    if metodo == "bray_olsen":
        base.tabela_referencia = "Bray/Olsen: sem tabela de referência embutida; interpretar manualmente."
    else:
        base.tabela_referencia = "Método de extração não identificado: nível não classificado."
    return base


# --------------------------------------------------------------------------- #
# Motor principal
# --------------------------------------------------------------------------- #
def _e_superficial(amostra: AmostraNormalizada) -> bool:
    inicio = amostra.profundidade_inicial_cm
    return inicio is None or inicio < LIMITE_SUBSUPERFICIE_CM


class AgronomicEngine:
    """Orquestra balanço, textura, equilíbrio e prescrições para cada talhão/camada."""

    def __init__(self, catalog: CatalogService) -> None:
        self._catalog = catalog

    # ------------------------------------------------------------------ #
    def analisar_laudo(
        self, laudo: LaudoNormalizado, params: Optional[ParametrosPrescricao] = None
    ) -> Tuple[List[TalhaoResultado], IndicadoresExecutivos]:
        parametros = params or ParametrosPrescricao()
        talhoes = [self.analisar_amostra(a, parametros) for a in laudo.amostras]
        return talhoes, consolidar_indicadores(talhoes)

    def analisar_amostra(
        self, amostra: AmostraNormalizada, params: Optional[ParametrosPrescricao] = None
    ) -> TalhaoResultado:
        parametros = params or ParametrosPrescricao()
        balanco = calcular_balanco(amostra)
        textura = classificar_textura(amostra.argila_g_kg, balanco.ctc_cmolc, amostra.mo_g_dm3)
        superficial = _e_superficial(amostra)
        severidade, zona = classificar_severidade(balanco.v_percent, parametros.v2_percent)
        equilibrio: Optional[EquilibrioCationico] = None
        if amostra.ca_cmolc is not None or amostra.mg_cmolc is not None or amostra.k_cmolc is not None:
            equilibrio = avaliar_equilibrio(
                amostra.ca_cmolc, amostra.mg_cmolc, amostra.k_cmolc, balanco.ctc_cmolc
            )
        fosforo = classificar_fosforo(amostra.p_mg_dm3, amostra.metodo_p, textura.codigo)

        avisos: List[str] = list(amostra.avisos)
        avisos.extend(balanco.detalhes_inconsistencia)
        prescricoes: List[Prescricao] = []

        if superficial:
            self._prescrever_calagem(amostra, balanco, equilibrio, parametros, prescricoes, avisos)
            self._prescrever_potassio(amostra, balanco, equilibrio, prescricoes)
            self._prescrever_fosforo(amostra, fosforo, textura, prescricoes)
        else:
            self._prescrever_gessagem(amostra, balanco, prescricoes)
            if balanco.v_percent is not None and balanco.v_percent < parametros.v2_percent:
                avisos.append(
                    "V% < meta em subsuperfície: a calagem é dimensionada pela camada superficial; "
                    "avalie a gessagem para melhorar o ambiente radicular."
                )

        if textura.codigo == "arenosa":
            avisos.append(
                "Textura arenosa/média-arenosa: alto risco de lixiviação — parcele as adubações "
                "potássica e nitrogenada."
            )

        return TalhaoResultado(
            talhao=amostra.talhao,
            identificacao_amostra=amostra.identificacao_amostra,
            profundidade_rotulo=amostra.profundidade_rotulo or "Não informada",
            profundidade_inicial_cm=amostra.profundidade_inicial_cm,
            profundidade_final_cm=amostra.profundidade_final_cm,
            camada_superficial=superficial,
            severidade=severidade,
            zona_risco=zona,
            amostra=amostra,
            balanco=balanco,
            textura=textura,
            equilibrio=equilibrio,
            fosforo=fosforo,
            prescricoes=prescricoes,
            avisos=avisos,
        )

    # ------------------------------------------------------------------ #
    # Prescrições
    # ------------------------------------------------------------------ #
    def _prescrever_calagem(
        self,
        amostra: AmostraNormalizada,
        balanco: BalancoQuimico,
        equilibrio: Optional[EquilibrioCationico],
        params: ParametrosPrescricao,
        saida: List[Prescricao],
        avisos: List[str],
    ) -> None:
        v1 = balanco.v_percent
        if v1 is None or v1 >= params.v2_percent:
            return
        ctc = balanco.ctc_cmolc
        if ctc is None:
            avisos.append("V% abaixo da meta, mas a CTC é indisponível: não foi possível calcular a calagem.")
            return
        necessidade = calcular_necessidade_calagem(v1, ctc, params.v2_percent, params.prnt_percent)
        if necessidade <= 0:
            return

        relacao = equilibrio.relacao_ca_mg if equilibrio else None
        tipo = escolher_calcario(relacao, amostra.mg_cmolc)
        principio = self._catalog.obter(tipo)
        if tipo == CALCARIO_CALCITICO:
            motivo = (
                f"Mg já adequado ({_fmt(amostra.mg_cmolc or 0, 2)} cmolc/dm³) e Ca/Mg baixa "
                f"({_fmt(relacao or 0, 1)}:1): calcítico evita agravar o excesso de Mg."
            )
        else:
            motivo = "Calcário dolomítico fornece Mg e corrige a acidez (Mg baixo ou relação Ca/Mg ≥ 3:1)."
        saida.append(
            Prescricao(
                tipo="calagem",
                titulo="Calagem",
                dose_valor=round(necessidade, 2),
                dose_unidade="t/ha",
                dose_texto=f"{_fmt(necessidade, 1)} t/ha de {principio.nome}",
                detalhe=(
                    f"NC = (V₂ − V₁) × CTC / PRNT = ({_fmt(params.v2_percent, 0)} − {_fmt(v1, 1)}) × "
                    f"{_fmt(ctc, 2)} / {_fmt(params.prnt_percent, 0)}"
                ),
                justificativa=f"V% = {_fmt(v1, 1)}% abaixo da meta de {_fmt(params.v2_percent, 0)}%. {motivo}",
                prioridade="alta" if v1 < V_ZONA_CRITICA else "media",
                principio_ativo=principio,
            )
        )

    def _prescrever_gessagem(
        self, amostra: AmostraNormalizada, balanco: BalancoQuimico, saida: List[Prescricao]
    ) -> None:
        avaliacao = avaliar_gessagem(
            amostra.al_cmolc, balanco.m_percent, amostra.ca_cmolc, amostra.argila_g_kg
        )
        if avaliacao is None:
            return
        principio = self._catalog.obter(GESSO_AGRICOLA)
        saida.append(
            Prescricao(
                tipo="gessagem",
                titulo="Gessagem (condicionamento de subsuperfície)",
                dose_valor=avaliacao.dose_t_ha,
                dose_unidade="t/ha",
                dose_texto=f"{_fmt(avaliacao.dose_t_ha, 1)} t/ha de {principio.nome}",
                detalhe=avaliacao.metodo,
                justificativa="Gatilhos: " + "; ".join(avaliacao.gatilhos) + ".",
                prioridade="alta" if len(avaliacao.gatilhos) >= 2 else "media",
                principio_ativo=principio,
            )
        )

    def _prescrever_potassio(
        self,
        amostra: AmostraNormalizada,
        balanco: BalancoQuimico,
        equilibrio: Optional[EquilibrioCationico],
        saida: List[Prescricao],
    ) -> None:
        if (
            equilibrio is None
            or equilibrio.status_k != "baixa"
            or amostra.k_cmolc is None
            or balanco.ctc_cmolc is None
        ):
            return
        k2o = calcular_dose_k2o(amostra.k_cmolc, balanco.ctc_cmolc)
        if k2o <= 0:
            return
        enxofre_baixo = amostra.s_mg_dm3 is not None and amostra.s_mg_dm3 < ENXOFRE_DEFICIENTE_MG_DM3
        principio = self._catalog.obter(SULFATO_POTASSIO if enxofre_baixo else CLORETO_POTASSIO)
        produto_kg = self._produto_por_nutriente(principio, k2o)
        origem_fonte = (
            "S baixo no solo: SOP fornece K e S, sem cloro."
            if enxofre_baixo
            else "KCl é a fonte padrão (60% K₂O); use SOP em culturas sensíveis ao cloro."
        )
        saida.append(
            Prescricao(
                tipo="potassio",
                titulo="Adubação potássica corretiva",
                dose_valor=round(produto_kg, 0),
                dose_unidade="kg/ha",
                dose_texto=f"{_fmt(produto_kg, 0)} kg/ha de {principio.nome}",
                detalhe=f"Equivale a {_fmt(k2o, 0)} kg/ha de K₂O para atingir 3% de saturação por K na CTC.",
                justificativa=(
                    f"%K = {_fmt(equilibrio.saturacao_k_percent or 0, 2)}% (< 3%). {origem_fonte} "
                    "Parcele a dose em solos arenosos."
                ),
                prioridade="media",
                principio_ativo=principio,
            )
        )

    def _prescrever_fosforo(
        self,
        amostra: AmostraNormalizada,
        fosforo: AvaliacaoFosforo,
        textura: Textura,
        saida: List[Prescricao],
    ) -> None:
        dose_p2o5 = DOSE_P2O5_KG_HA.get(fosforo.nivel)
        if dose_p2o5 is None:
            return
        enxofre_baixo = amostra.s_mg_dm3 is not None and amostra.s_mg_dm3 < ENXOFRE_DEFICIENTE_MG_DM3
        usar_ssp = textura.codigo == "arenosa" or enxofre_baixo
        principio = self._catalog.obter(SUPERFOSFATO_SIMPLES if usar_ssp else SUPERFOSFATO_TRIPLO)
        produto_kg = self._produto_por_nutriente(principio, dose_p2o5)
        motivo = (
            "SSP priorizado: solo arenoso e/ou carência de enxofre."
            if usar_ssp
            else "TSP: fósforo concentrado, sem necessidade de aporte de enxofre."
        )
        saida.append(
            Prescricao(
                tipo="fosforo",
                titulo="Adubação fosfatada",
                dose_valor=round(produto_kg, 0),
                dose_unidade="kg/ha",
                dose_texto=f"{_fmt(produto_kg, 0)} kg/ha de {principio.nome}",
                detalhe=(
                    f"Equivale a {_fmt(dose_p2o5, 0)} kg/ha de P₂O₅ (dose de referência; ajuste à cultura "
                    "e à produtividade esperada)."
                ),
                justificativa=(
                    f"P {fosforo.nivel_rotulo.lower()} ({_fmt(fosforo.valor_mg_dm3 or 0, 1)} mg/dm³; "
                    f"{fosforo.tabela_referencia}). {motivo}"
                ),
                prioridade="alta" if fosforo.nivel == "muito_baixo" else "media",
                principio_ativo=principio,
            )
        )

    @staticmethod
    def _produto_por_nutriente(principio: PrincipioAtivo, nutriente_kg_ha: float) -> float:
        teor = principio.teor_referencia_percent
        if not teor or teor <= 0:
            raise ValueError(f"Princípio ativo {principio.id} não possui teor de referência.")
        return nutriente_kg_ha / (teor / 100.0)


# --------------------------------------------------------------------------- #
# Indicadores executivos
# --------------------------------------------------------------------------- #
def consolidar_indicadores(talhoes: Sequence[TalhaoResultado]) -> IndicadoresExecutivos:
    """Média de V%, nº de talhões críticos e média de P (agrupada por método)."""
    superficiais = [t for t in talhoes if t.camada_superficial]
    base = superficiais if superficiais else list(talhoes)

    valores_v = [t.balanco.v_percent for t in base if t.balanco.v_percent is not None]
    media_v = round(sum(valores_v) / len(valores_v), 1) if valores_v else None

    criticos = {t.talhao for t in base if t.severidade == "critico"}

    por_metodo: Dict[str, List[float]] = {}
    for t in base:
        if t.amostra.p_mg_dm3 is not None:
            por_metodo.setdefault(t.amostra.metodo_p, []).append(t.amostra.p_mg_dm3)
    medias = [
        MediaFosforo(metodo=metodo, media_mg_dm3=round(sum(v) / len(v), 2), amostras=len(v))
        for metodo, v in por_metodo.items()
    ]

    return IndicadoresExecutivos(
        media_v_percent=media_v,
        talhoes_criticos=len(criticos),
        total_talhoes=len({t.talhao for t in talhoes}),
        total_amostras=len(talhoes),
        media_fosforo=medias,
    )
