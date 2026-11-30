"""Padronizador de unidades laboratoriais para valores agronómicos canónicos.

Unidades canónicas de saída:

* Catiões trocáveis, H+Al, SB e CTC → cmolc/dm³
* Matéria orgânica → g/dm³
* Granulometria → g/kg
* Fósforo → mg/dm³ (sempre acompanhado do método de extração, que é preservado)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from app.schemas.api_response_schema import AmostraNormalizada
from app.schemas.extraction_schema import (
    AmostraExtraida,
    LaudoExtractionSchema,
    UnidadeCatiao,
    UnidadeGranulometria,
    UnidadeMateriaOrganica,
)

logger = logging.getLogger(__name__)

FATOR_MMOLC_PARA_CMOLC: float = 10.0
FATOR_PERCENTUAL_PARA_G: float = 10.0  # dag/kg ou % → g/dm³ (ou g/kg)

# mg/dm³ (ou ppm) correspondentes a 1 cmolc/dm³ de cada catião.
MG_DM3_POR_CMOLC = {
    "potassio": 391.0,
    "calcio": 200.0,
    "magnesio": 121.5,
    "aluminio": 90.0,  # 9,0 g/eq (27/3) → 90 mg por cmolc
}

# Acima destes valores brutos, a coluna é presumida em mmolc/dm³ (unidade não declarada).
_LIMIARES_MMOLC = {
    "calcio": 15.0,
    "magnesio": 8.0,
    "aluminio": 5.0,
    "h_al": 25.0,
    "soma_bases": 25.0,
    "ctc": 30.0,
}

_REGEX_PROFUNDIDADE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:-|–|—|a|à|até)\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE
)


@dataclass
class LaudoNormalizado:
    """Resultado da normalização de um laudo completo."""

    amostras: List[AmostraNormalizada] = field(default_factory=list)
    metodo_fosforo: str = "desconhecido"
    avisos: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Conversões puras (testáveis isoladamente)
# --------------------------------------------------------------------------- #
def converter_para_cmolc(
    valor: Optional[float], unidade: UnidadeCatiao, elemento: str
) -> Optional[float]:
    """Converte um valor de catião/acidez para cmolc/dm³.

    ``elemento`` ∈ {potassio, calcio, magnesio, aluminio, h_al, soma_bases, ctc}.
    Levanta ``ValueError`` quando a conversão é impossível (unidade desconhecida ou
    massa equivalente indisponível, ex.: CTC em mg/dm³).
    """
    if valor is None:
        return None
    if unidade == UnidadeCatiao.CMOLC_DM3:
        return valor
    if unidade == UnidadeCatiao.MMOLC_DM3:
        return valor / FATOR_MMOLC_PARA_CMOLC
    if unidade in (UnidadeCatiao.MG_DM3, UnidadeCatiao.PPM):
        divisor = MG_DM3_POR_CMOLC.get(elemento)
        if divisor is None:
            raise ValueError(f"Conversão de {elemento} em mg/dm³ não é definida.")
        return valor / divisor
    raise ValueError(f"Unidade desconhecida para {elemento}.")


def converter_mo_para_g_dm3(valor: Optional[float], unidade: UnidadeMateriaOrganica) -> Optional[float]:
    """M.O. → g/dm³ (dag/kg e % são multiplicados por 10; g/kg ≈ g/dm³)."""
    if valor is None:
        return None
    if unidade in (UnidadeMateriaOrganica.G_DM3, UnidadeMateriaOrganica.G_KG):
        return valor
    if unidade in (UnidadeMateriaOrganica.DAG_KG, UnidadeMateriaOrganica.PERCENTUAL):
        return valor * FATOR_PERCENTUAL_PARA_G
    raise ValueError("Unidade de matéria orgânica desconhecida.")


def converter_granulometria_para_g_kg(
    valor: Optional[float], unidade: UnidadeGranulometria
) -> Optional[float]:
    """Argila/silte/areia → g/kg (percentual × 10)."""
    if valor is None:
        return None
    if unidade == UnidadeGranulometria.G_KG:
        return valor
    if unidade == UnidadeGranulometria.PERCENTUAL:
        return valor * FATOR_PERCENTUAL_PARA_G
    raise ValueError("Unidade de granulometria desconhecida.")


def extrair_profundidade(rotulo: Optional[str]) -> Tuple[Optional[float], Optional[float]]:
    """Extrai (inicio, fim) em cm de rótulos como ``'0-20'``, ``'20 a 40 cm'``."""
    if not rotulo:
        return None, None
    encontrado = _REGEX_PROFUNDIDADE.search(rotulo)
    if not encontrado:
        return None, None
    inicio = float(encontrado.group(1).replace(",", "."))
    fim = float(encontrado.group(2).replace(",", "."))
    if fim < inicio:
        inicio, fim = fim, inicio
    return inicio, fim


def _valores_coluna(amostras: Sequence[AmostraExtraida], atributo: str) -> List[float]:
    return [
        getattr(a, atributo)
        for a in amostras
        if getattr(a, atributo) is not None
    ]


class NormalizerService:
    """Converte um :class:`LaudoExtractionSchema` bruto em amostras canónicas."""

    def normalizar(self, laudo: LaudoExtractionSchema) -> LaudoNormalizado:
        avisos: List[str] = []
        amostras = laudo.amostras
        un = laudo.unidades

        un_ca = self._resolver_unidade_catiao("calcio", un.unidade_calcio, amostras, "calcio", None, avisos)
        un_mg = self._resolver_unidade_catiao("magnesio", un.unidade_magnesio, amostras, "magnesio", un_ca, avisos)
        un_k = self._resolver_unidade_catiao("potassio", un.unidade_potassio, amostras, "potassio", un_ca, avisos)
        un_al = self._resolver_unidade_catiao("aluminio", un.unidade_aluminio, amostras, "aluminio", un_ca, avisos)
        un_hal = self._resolver_unidade_catiao("h_al", un.unidade_h_al, amostras, "h_al", un_ca, avisos)
        un_sb = self._resolver_unidade_catiao("soma_bases", un.unidade_soma_bases, amostras, "soma_bases", un_ca, avisos)
        un_ctc = self._resolver_unidade_catiao("ctc", un.unidade_ctc, amostras, "ctc", un_ca, avisos)
        un_mo = self._resolver_unidade_mo(un.unidade_materia_organica, amostras, avisos)
        un_gran = self._resolver_unidade_granulometria(un.unidade_granulometria, amostras, avisos)

        metodo = laudo.metodo_fosforo.value
        if metodo == "desconhecido":
            avisos.append(
                "Método de extração do fósforo não identificado no laudo: o nível de P não será "
                "classificado para evitar a mistura de tabelas (Resina × Mehlich-1)."
            )

        normalizadas: List[AmostraNormalizada] = []
        for indice, bruta in enumerate(amostras, start=1):
            resultado = self._normalizar_amostra(
                bruta, indice, metodo, un_ca, un_mg, un_k, un_al, un_hal, un_sb, un_ctc, un_mo, un_gran
            )
            if resultado is not None:
                normalizadas.append(resultado)
            else:
                avisos.append(f"Linha {indice} ('{bruta.talhao}') ignorada: não contém valores numéricos.")

        return LaudoNormalizado(amostras=normalizadas, metodo_fosforo=metodo, avisos=avisos)

    # ------------------------------------------------------------------ #
    # Resolução de unidades
    # ------------------------------------------------------------------ #
    def _resolver_unidade_catiao(
        self,
        elemento: str,
        declarada: UnidadeCatiao,
        amostras: Sequence[AmostraExtraida],
        atributo: str,
        unidade_ca: Optional[UnidadeCatiao],
        avisos: List[str],
    ) -> UnidadeCatiao:
        if declarada != UnidadeCatiao.DESCONHECIDA:
            return declarada
        valores = _valores_coluna(amostras, atributo)
        if not valores:
            return UnidadeCatiao.CMOLC_DM3
        maximo = max(valores)

        if elemento == "potassio":
            if maximo > 12.0:
                inferida = UnidadeCatiao.MG_DM3
            elif unidade_ca == UnidadeCatiao.MMOLC_DM3 or maximo > 1.5:
                inferida = UnidadeCatiao.MMOLC_DM3
            else:
                inferida = UnidadeCatiao.CMOLC_DM3
        else:
            inferida = (
                UnidadeCatiao.MMOLC_DM3 if maximo > _LIMIARES_MMOLC[elemento] else UnidadeCatiao.CMOLC_DM3
            )
        avisos.append(
            f"Unidade de {elemento.replace('_', '+').upper()} não declarada no laudo: "
            f"assumida '{inferida.value}' pela magnitude dos valores (máx. {maximo:g})."
        )
        return inferida

    def _resolver_unidade_mo(
        self,
        declarada: UnidadeMateriaOrganica,
        amostras: Sequence[AmostraExtraida],
        avisos: List[str],
    ) -> UnidadeMateriaOrganica:
        if declarada != UnidadeMateriaOrganica.DESCONHECIDA:
            return declarada
        valores = _valores_coluna(amostras, "materia_organica")
        if not valores:
            return UnidadeMateriaOrganica.G_DM3
        inferida = (
            UnidadeMateriaOrganica.PERCENTUAL if max(valores) <= 10.0 else UnidadeMateriaOrganica.G_DM3
        )
        avisos.append(
            f"Unidade de M.O. não declarada: assumida '{inferida.value}' (máx. {max(valores):g})."
        )
        return inferida

    def _resolver_unidade_granulometria(
        self,
        declarada: UnidadeGranulometria,
        amostras: Sequence[AmostraExtraida],
        avisos: List[str],
    ) -> UnidadeGranulometria:
        if declarada != UnidadeGranulometria.DESCONHECIDA:
            return declarada
        inferida: Optional[UnidadeGranulometria] = None
        for a in amostras:
            if a.argila is not None and a.silte is not None and a.areia is not None:
                soma = a.argila + a.silte + a.areia
                inferida = (
                    UnidadeGranulometria.PERCENTUAL if soma <= 150.0 else UnidadeGranulometria.G_KG
                )
                break
        if inferida is None:
            argilas = _valores_coluna(amostras, "argila")
            if not argilas:
                return UnidadeGranulometria.G_KG
            inferida = (
                UnidadeGranulometria.G_KG if max(argilas) > 100.0 else UnidadeGranulometria.PERCENTUAL
            )
        avisos.append(f"Unidade de granulometria não declarada: assumida '{inferida.value}'.")
        return inferida

    # ------------------------------------------------------------------ #
    # Normalização por amostra
    # ------------------------------------------------------------------ #
    def _normalizar_amostra(
        self,
        bruta: AmostraExtraida,
        indice: int,
        metodo: str,
        un_ca: UnidadeCatiao,
        un_mg: UnidadeCatiao,
        un_k: UnidadeCatiao,
        un_al: UnidadeCatiao,
        un_hal: UnidadeCatiao,
        un_sb: UnidadeCatiao,
        un_ctc: UnidadeCatiao,
        un_mo: UnidadeMateriaOrganica,
        un_gran: UnidadeGranulometria,
    ) -> Optional[AmostraNormalizada]:
        avisos: List[str] = []

        def positivo(valor: Optional[float], nome: str) -> Optional[float]:
            if valor is None:
                return None
            if valor < 0:
                avisos.append(f"{nome} negativo ({valor:g}) descartado.")
                return None
            return valor

        def cation(valor: Optional[float], unidade: UnidadeCatiao, elemento: str, nome: str) -> Optional[float]:
            valor = positivo(valor, nome)
            try:
                return converter_para_cmolc(valor, unidade, elemento)
            except ValueError as exc:
                avisos.append(f"{nome}: {exc} Valor descartado.")
                return None

        def percentual(valor: Optional[float], nome: str) -> Optional[float]:
            valor = positivo(valor, nome)
            if valor is not None and valor > 100.5:
                avisos.append(f"{nome} acima de 100% ({valor:g}) descartado.")
                return None
            return valor

        def ph(valor: Optional[float], nome: str) -> Optional[float]:
            if valor is not None and not (0.0 <= valor <= 14.0):
                avisos.append(f"{nome} fora do intervalo 0–14 ({valor:g}) descartado.")
                return None
            return valor

        try:
            mo = converter_mo_para_g_dm3(positivo(bruta.materia_organica, "M.O."), un_mo)
        except ValueError as exc:
            avisos.append(f"M.O.: {exc}")
            mo = None

        def granulometria(valor: Optional[float], nome: str) -> Optional[float]:
            try:
                return converter_granulometria_para_g_kg(positivo(valor, nome), un_gran)
            except ValueError as exc:
                avisos.append(f"{nome}: {exc}")
                return None

        k = cation(bruta.potassio, un_k, "potassio", "K")
        if k is not None and k > 3.0:
            avisos.append(
                f"K = {k:.2f} cmolc/dm³ é atipicamente alto; verifique a unidade impressa no laudo."
            )

        inicio, fim = bruta.profundidade_inicial_cm, bruta.profundidade_final_cm
        if inicio is None and fim is None:
            inicio, fim = extrair_profundidade(bruta.profundidade_rotulo)
        elif inicio is not None and fim is not None and fim < inicio:
            inicio, fim = fim, inicio

        if inicio is not None and fim is not None:
            rotulo = f"{inicio:g}–{fim:g} cm"
        else:
            rotulo = bruta.profundidade_rotulo or "Não informada"

        resultado = AmostraNormalizada(
            talhao=bruta.talhao or f"Amostra {indice}",
            identificacao_amostra=bruta.identificacao_amostra,
            profundidade_rotulo=rotulo,
            profundidade_inicial_cm=inicio,
            profundidade_final_cm=fim,
            ph_cacl2=ph(bruta.ph_cacl2, "pH CaCl₂"),
            ph_agua=ph(bruta.ph_agua, "pH H₂O"),
            mo_g_dm3=mo,
            p_mg_dm3=positivo(bruta.fosforo, "P"),
            metodo_p=metodo,
            k_cmolc=k,
            ca_cmolc=cation(bruta.calcio, un_ca, "calcio", "Ca"),
            mg_cmolc=cation(bruta.magnesio, un_mg, "magnesio", "Mg"),
            al_cmolc=cation(bruta.aluminio, un_al, "aluminio", "Al"),
            h_al_cmolc=cation(bruta.h_al, un_hal, "h_al", "H+Al"),
            sb_impresso_cmolc=cation(bruta.soma_bases, un_sb, "soma_bases", "SB"),
            ctc_impresso_cmolc=cation(bruta.ctc, un_ctc, "ctc", "CTC"),
            v_impresso_percent=percentual(bruta.v_percent, "V%"),
            m_impresso_percent=percentual(bruta.m_percent, "m%"),
            s_mg_dm3=positivo(bruta.enxofre, "S"),
            b_mg_dm3=positivo(bruta.boro, "B"),
            cu_mg_dm3=positivo(bruta.cobre, "Cu"),
            fe_mg_dm3=positivo(bruta.ferro, "Fe"),
            mn_mg_dm3=positivo(bruta.manganes, "Mn"),
            zn_mg_dm3=positivo(bruta.zinco, "Zn"),
            argila_g_kg=granulometria(bruta.argila, "Argila"),
            silte_g_kg=granulometria(bruta.silte, "Silte"),
            areia_g_kg=granulometria(bruta.areia, "Areia"),
            avisos=avisos,
        )

        campos_dados = [
            v
            for nome, v in resultado.model_dump().items()
            if nome
            not in {"talhao", "identificacao_amostra", "profundidade_rotulo", "metodo_p", "avisos",
                    "profundidade_inicial_cm", "profundidade_final_cm"}
        ]
        if not any(isinstance(v, (int, float)) for v in campos_dados):
            return None
        return resultado
