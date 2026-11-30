"""Testes unitários do motor agronómico, do normalizador e do gatekeeper."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from app.schemas.api_response_schema import AmostraNormalizada
from app.schemas.extraction_schema import (
    AmostraExtraida,
    LaudoExtractionSchema,
    MetadadosLaudo,
    TipoDocumento,
    UnidadeCatiao,
    UnidadeGranulometria,
    UnidadeMateriaOrganica,
    UnidadesLaudo,
)
from app.services.agronomic_engine import (
    AgronomicEngine,
    ParametrosPrescricao,
    avaliar_equilibrio,
    avaliar_gessagem,
    calcular_balanco,
    calcular_ctc,
    calcular_dose_k2o,
    calcular_m,
    calcular_necessidade_calagem,
    calcular_sb,
    calcular_v,
    classificar_fosforo,
    classificar_severidade,
    classificar_textura,
    consolidar_indicadores,
    escolher_calcario,
)
from app.services.catalog_service import CatalogService
from app.services.gatekeeper_service import GatekeeperService
from app.services.normalizer_service import (
    NormalizerService,
    converter_granulometria_para_g_kg,
    converter_mo_para_g_dm3,
    converter_para_cmolc,
    extrair_profundidade,
)


def _amostra(**kwargs: Any) -> AmostraNormalizada:
    base: Dict[str, Any] = {"talhao": "104", "metodo_p": "resina"}
    base.update(kwargs)
    return AmostraNormalizada(**base)


def _extraida(**kwargs: Any) -> AmostraExtraida:
    campos: Dict[str, Any] = {nome: None for nome in AmostraExtraida.model_fields}
    campos["talhao"] = "104"
    campos.update(kwargs)
    return AmostraExtraida(**campos)


def _laudo(amostras: list, **unidades: Any) -> LaudoExtractionSchema:
    un: Dict[str, Any] = {
        "unidade_calcio": UnidadeCatiao.MMOLC_DM3,
        "unidade_magnesio": UnidadeCatiao.MMOLC_DM3,
        "unidade_potassio": UnidadeCatiao.MMOLC_DM3,
        "unidade_aluminio": UnidadeCatiao.MMOLC_DM3,
        "unidade_h_al": UnidadeCatiao.MMOLC_DM3,
        "unidade_soma_bases": UnidadeCatiao.MMOLC_DM3,
        "unidade_ctc": UnidadeCatiao.MMOLC_DM3,
        "unidade_materia_organica": UnidadeMateriaOrganica.G_DM3,
        "unidade_granulometria": UnidadeGranulometria.G_KG,
    }
    un.update(unidades)
    return LaudoExtractionSchema(
        classificacao_documento="laudo_analitico_solo",
        justificativa_classificacao="Laudo com tabela de nutrientes.",
        metadados=MetadadosLaudo(**{n: None for n in MetadadosLaudo.model_fields}),
        unidades=UnidadesLaudo(**un),
        metodo_fosforo="resina",
        amostras=amostras,
        observacoes_leitura=None,
    )


# --------------------------------------------------------------------------- #
# Estequiometria
# --------------------------------------------------------------------------- #
class TestEstequiometria:
    def test_sb_ctc_v_m(self) -> None:
        sb = calcular_sb(3.0, 1.0, 0.2)
        assert sb == pytest.approx(4.2)
        ctc = calcular_ctc(sb, 4.8)
        assert ctc == pytest.approx(9.0)
        assert calcular_v(sb, ctc) == pytest.approx(46.6667, rel=1e-4)
        assert calcular_m(0.5, sb) == pytest.approx(10.6383, rel=1e-4)

    def test_componentes_ausentes_devolvem_none(self) -> None:
        assert calcular_sb(1.0, None, 0.2) is None
        assert calcular_ctc(None, 3.0) is None
        assert calcular_v(2.0, 0.0) is None
        assert calcular_m(None, 2.0) is None

    def test_balanco_consistente(self) -> None:
        a = _amostra(
            ca_cmolc=3.0, mg_cmolc=1.0, k_cmolc=0.2, h_al_cmolc=4.8, al_cmolc=0.5,
            sb_impresso_cmolc=4.2, ctc_impresso_cmolc=9.0, v_impresso_percent=46.7, m_impresso_percent=10.6,
        )
        b = calcular_balanco(a)
        assert b.inconsistencia_calculo is False
        assert b.valores_recalculados is True
        assert b.v_percent == pytest.approx(46.6667, rel=1e-3)

    def test_balanco_sinaliza_inconsistencia_acima_de_5_porcento(self) -> None:
        a = _amostra(
            ca_cmolc=3.0, mg_cmolc=1.0, k_cmolc=0.2, h_al_cmolc=4.8,
            sb_impresso_cmolc=5.5, ctc_impresso_cmolc=10.3,
        )
        b = calcular_balanco(a)
        assert b.inconsistencia_calculo is True
        assert any("SB" in d for d in b.detalhes_inconsistencia)

    def test_diferenca_de_arredondamento_nao_sinaliza(self) -> None:
        a = _amostra(
            ca_cmolc=3.04, mg_cmolc=1.01, k_cmolc=0.2, h_al_cmolc=4.8,
            sb_impresso_cmolc=4.2, ctc_impresso_cmolc=9.0, v_impresso_percent=46.7,
        )
        assert calcular_balanco(a).inconsistencia_calculo is False

    def test_h_al_derivado_de_ctc_e_sb_impressos(self) -> None:
        a = _amostra(sb_impresso_cmolc=4.0, ctc_impresso_cmolc=10.0, al_cmolc=0.2)
        b = calcular_balanco(a)
        assert b.h_al_cmolc == pytest.approx(6.0)
        assert b.v_percent == pytest.approx(40.0)
        assert b.inconsistencia_calculo is False


# --------------------------------------------------------------------------- #
# Textura
# --------------------------------------------------------------------------- #
class TestTextura:
    @pytest.mark.parametrize(
        "argila, esperado",
        [
            (700.0, "Muito Argilosa"),
            (600.0, "Argilosa"),
            (350.0, "Argilosa"),
            (349.9, "Média"),
            (150.0, "Média"),
            (149.9, "Arenosa"),
            (50.0, "Arenosa"),
        ],
    )
    def test_limites_granulometricos(self, argila: float, esperado: str) -> None:
        t = classificar_textura(argila)
        assert t.classe == esperado
        assert t.origem == "granulometria"

    def test_inferencia_arenosa(self) -> None:
        t = classificar_textura(None, ctc_cmolc=4.5, mo_g_dm3=12.0)
        assert t.classe == "Provável Arenosa / Média-Arenosa"
        assert t.codigo == "arenosa"
        assert t.origem == "inferida_ctc_mo"

    def test_inferencia_argilosa(self) -> None:
        t = classificar_textura(None, ctc_cmolc=10.0, mo_g_dm3=25.0)
        assert t.classe == "Provável Argilosa"

    def test_inferencia_inconclusiva(self) -> None:
        assert classificar_textura(None, ctc_cmolc=8.0, mo_g_dm3=20.0).codigo == "indeterminada"
        assert classificar_textura(None).codigo == "indeterminada"


# --------------------------------------------------------------------------- #
# Calagem, severidade e gessagem
# --------------------------------------------------------------------------- #
class TestPrescricao:
    def test_formula_de_calagem(self) -> None:
        # (70 − 40) × 8 / 85 = 2,8235 t/ha
        assert calcular_necessidade_calagem(40.0, 8.0) == pytest.approx(2.8235, rel=1e-4)

    def test_calagem_nula_quando_v_atinge_meta(self) -> None:
        assert calcular_necessidade_calagem(70.0, 8.0) == 0.0
        assert calcular_necessidade_calagem(85.0, 8.0) == 0.0

    def test_calagem_com_parametros_personalizados(self) -> None:
        assert calcular_necessidade_calagem(50.0, 10.0, v2_percent=60.0, prnt_percent=100.0) == pytest.approx(1.0)

    def test_prnt_invalido(self) -> None:
        with pytest.raises(ValueError):
            calcular_necessidade_calagem(40.0, 8.0, prnt_percent=0.0)
        with pytest.raises(ValueError):
            ParametrosPrescricao(v2_percent=120.0)

    @pytest.mark.parametrize(
        "v, sev, zona",
        [
            (30.0, "critico", "Zona Crítica"),
            (49.99, "critico", "Zona Crítica"),
            (50.0, "atencao", "Zona de Manutenção"),
            (69.99, "atencao", "Zona de Manutenção"),
            (70.0, "equilibrado", "Zona Equilibrada"),
            (None, "indeterminado", "Indeterminada"),
        ],
    )
    def test_zonas_de_risco(self, v: Any, sev: str, zona: str) -> None:
        assert classificar_severidade(v) == (sev, zona)

    def test_gessagem_nao_dispara_sem_gatilhos(self) -> None:
        assert avaliar_gessagem(0.3, 10.0, 0.8, 400.0) is None

    def test_gessagem_por_aluminio_com_dose_ng(self) -> None:
        r = avaliar_gessagem(0.9, 10.0, 0.8, 400.0)
        assert r is not None
        assert len(r.gatilhos) == 1
        assert r.dose_t_ha == pytest.approx(2.0)  # 50 × 40% = 2000 kg/ha

    def test_gessagem_dose_fixa_sem_argila(self) -> None:
        um = avaliar_gessagem(0.1, 25.0, 1.0, None)
        dois = avaliar_gessagem(0.9, 30.0, 0.3, None)
        assert um is not None and um.dose_t_ha == 1.0
        assert dois is not None and dois.dose_t_ha == 1.5 and len(dois.gatilhos) == 3

    def test_gessagem_por_calcio_baixo(self) -> None:
        r = avaliar_gessagem(0.0, 0.0, 0.3, None)
        assert r is not None and "Ca²⁺" in r.gatilhos[0]

    def test_equilibrio_cationico(self) -> None:
        e = avaliar_equilibrio(ca=3.5, mg=1.0, k=0.3, ctc=10.0)
        assert e.relacao_ca_mg == pytest.approx(3.5)
        assert e.status_ca_mg == "ideal"
        assert e.relacao_mg_k == pytest.approx(3.33, abs=0.01)
        assert e.status_mg_k == "ideal"
        assert e.saturacao_k_percent == pytest.approx(3.0)
        assert e.status_k == "adequada"

    def test_equilibrio_desbalanceado(self) -> None:
        e = avaliar_equilibrio(ca=1.5, mg=1.0, k=0.1, ctc=10.0)
        assert e.status_ca_mg == "baixa"
        assert e.status_mg_k == "alta"
        assert e.status_k == "baixa"

    def test_dose_k2o(self) -> None:
        # alvo 0,30 − 0,10 = 0,20 cmolc → 78,2 mg/dm³ → 156,4 kg K/ha → 188,4 kg K2O/ha
        assert calcular_dose_k2o(0.10, 10.0) == pytest.approx(188.4, abs=0.2)
        assert calcular_dose_k2o(0.40, 10.0) == 0.0

    def test_escolha_do_calcario(self) -> None:
        assert escolher_calcario(2.0, 1.2) == "calcario_calcitico"
        assert escolher_calcario(2.0, 0.4) == "calcario_dolomitico"
        assert escolher_calcario(5.0, 1.0) == "calcario_dolomitico"
        assert escolher_calcario(None, None) == "calcario_dolomitico"


# --------------------------------------------------------------------------- #
# Fósforo — método preservado
# --------------------------------------------------------------------------- #
class TestFosforo:
    def test_resina(self) -> None:
        assert classificar_fosforo(5.0, "resina", "argilosa").nivel == "muito_baixo"
        assert classificar_fosforo(12.0, "resina", "argilosa").nivel == "baixo"
        assert classificar_fosforo(30.0, "resina", "argilosa").nivel == "medio"
        assert classificar_fosforo(60.0, "resina", "argilosa").nivel == "alto"
        assert classificar_fosforo(90.0, "resina", "argilosa").nivel == "muito_alto"

    def test_mehlich_depende_da_textura(self) -> None:
        assert classificar_fosforo(5.0, "mehlich1", "muito_argilosa").nivel == "adequado"
        assert classificar_fosforo(5.0, "mehlich1", "arenosa").nivel == "muito_baixo"

    def test_mesmo_valor_resina_x_mehlich_nao_se_mistura(self) -> None:
        resina = classificar_fosforo(5.0, "resina", "muito_argilosa")
        mehlich = classificar_fosforo(5.0, "mehlich1", "muito_argilosa")
        assert resina.nivel == "muito_baixo"
        assert mehlich.nivel == "adequado"
        assert resina.tabela_referencia != mehlich.tabela_referencia

    def test_mehlich_sem_textura_e_metodos_sem_tabela(self) -> None:
        assert classificar_fosforo(5.0, "mehlich1", "indeterminada").nivel == "indeterminado"
        assert classificar_fosforo(5.0, "bray_olsen", "media").nivel == "indeterminado"
        assert classificar_fosforo(5.0, "desconhecido", "media").nivel == "indeterminado"
        assert classificar_fosforo(None, "resina", "media").nivel == "indeterminado"


# --------------------------------------------------------------------------- #
# Normalizador
# --------------------------------------------------------------------------- #
class TestNormalizador:
    def test_conversoes_basicas(self) -> None:
        assert converter_para_cmolc(30.0, UnidadeCatiao.MMOLC_DM3, "calcio") == pytest.approx(3.0)
        assert converter_para_cmolc(3.0, UnidadeCatiao.CMOLC_DM3, "calcio") == 3.0
        assert converter_para_cmolc(78.2, UnidadeCatiao.MG_DM3, "potassio") == pytest.approx(0.2)
        assert converter_para_cmolc(391.0, UnidadeCatiao.PPM, "potassio") == pytest.approx(1.0)
        assert converter_para_cmolc(400.0, UnidadeCatiao.PPM, "calcio") == pytest.approx(2.0)
        assert converter_para_cmolc(243.0, UnidadeCatiao.PPM, "magnesio") == pytest.approx(2.0)
        assert converter_para_cmolc(None, UnidadeCatiao.PPM, "calcio") is None

    def test_conversoes_invalidas(self) -> None:
        with pytest.raises(ValueError):
            converter_para_cmolc(10.0, UnidadeCatiao.MG_DM3, "ctc")
        with pytest.raises(ValueError):
            converter_para_cmolc(10.0, UnidadeCatiao.DESCONHECIDA, "calcio")

    def test_materia_organica(self) -> None:
        assert converter_mo_para_g_dm3(2.5, UnidadeMateriaOrganica.DAG_KG) == pytest.approx(25.0)
        assert converter_mo_para_g_dm3(2.5, UnidadeMateriaOrganica.PERCENTUAL) == pytest.approx(25.0)
        assert converter_mo_para_g_dm3(25.0, UnidadeMateriaOrganica.G_DM3) == 25.0
        assert converter_mo_para_g_dm3(25.0, UnidadeMateriaOrganica.G_KG) == 25.0

    def test_granulometria(self) -> None:
        assert converter_granulometria_para_g_kg(45.0, UnidadeGranulometria.PERCENTUAL) == pytest.approx(450.0)
        assert converter_granulometria_para_g_kg(450.0, UnidadeGranulometria.G_KG) == 450.0

    def test_profundidade(self) -> None:
        assert extrair_profundidade("0-20") == (0.0, 20.0)
        assert extrair_profundidade("20 a 40 cm") == (20.0, 40.0)
        assert extrair_profundidade("25–50") == (25.0, 50.0)
        assert extrair_profundidade("superficial") == (None, None)
        assert extrair_profundidade(None) == (None, None)

    def test_laudo_mmolc_iac_completo(self) -> None:
        bruta = _extraida(
            talhao="105", profundidade_rotulo="0-20", calcio=30.0, magnesio=10.0, potassio=2.0,
            h_al=48.0, aluminio=5.0, soma_bases=42.0, ctc=90.0, materia_organica=2.5, fosforo=14.0,
        )
        laudo = _laudo([bruta], unidade_materia_organica=UnidadeMateriaOrganica.DAG_KG)
        r = NormalizerService().normalizar(laudo)
        a = r.amostras[0]
        assert (a.ca_cmolc, a.mg_cmolc, a.k_cmolc) == pytest.approx((3.0, 1.0, 0.2))
        assert a.h_al_cmolc == pytest.approx(4.8)
        assert a.al_cmolc == pytest.approx(0.5)
        assert a.mo_g_dm3 == pytest.approx(25.0)
        assert a.p_mg_dm3 == 14.0
        assert a.metodo_p == "resina"
        assert (a.profundidade_inicial_cm, a.profundidade_final_cm) == (0.0, 20.0)
        assert a.profundidade_rotulo == "0–20 cm"

    def test_k_em_mg_dm3_com_catioes_em_cmolc(self) -> None:
        bruta = _extraida(calcio=3.0, magnesio=1.0, potassio=78.2, h_al=4.0)
        laudo = _laudo(
            [bruta],
            unidade_calcio=UnidadeCatiao.CMOLC_DM3, unidade_magnesio=UnidadeCatiao.CMOLC_DM3,
            unidade_potassio=UnidadeCatiao.MG_DM3, unidade_h_al=UnidadeCatiao.CMOLC_DM3,
        )
        a = NormalizerService().normalizar(laudo).amostras[0]
        assert a.k_cmolc == pytest.approx(0.2)
        assert a.ca_cmolc == 3.0

    def test_unidade_desconhecida_e_inferida_com_aviso(self) -> None:
        bruta = _extraida(calcio=30.0, magnesio=10.0, potassio=2.0, h_al=48.0)
        laudo = _laudo(
            [bruta],
            unidade_calcio=UnidadeCatiao.DESCONHECIDA, unidade_magnesio=UnidadeCatiao.DESCONHECIDA,
            unidade_potassio=UnidadeCatiao.DESCONHECIDA, unidade_h_al=UnidadeCatiao.DESCONHECIDA,
        )
        r = NormalizerService().normalizar(laudo)
        a = r.amostras[0]
        assert a.ca_cmolc == pytest.approx(3.0)
        assert a.k_cmolc == pytest.approx(0.2)
        assert a.h_al_cmolc == pytest.approx(4.8)
        assert any("não declarada" in aviso for aviso in r.avisos)

    def test_valores_invalidos_sao_descartados(self) -> None:
        bruta = _extraida(calcio=-3.0, magnesio=10.0, ph_cacl2=19.0, v_percent=250.0)
        a = NormalizerService().normalizar(_laudo([bruta])).amostras[0]
        assert a.ca_cmolc is None
        assert a.ph_cacl2 is None
        assert a.v_impresso_percent is None
        assert len(a.avisos) == 3

    def test_linha_sem_dados_e_ignorada(self) -> None:
        r = NormalizerService().normalizar(_laudo([_extraida(talhao="vazio")]))
        assert r.amostras == []
        assert any("vazio" in a for a in r.avisos)

    def test_coercao_de_numeros_textuais(self) -> None:
        a = _extraida(fosforo="12,5", potassio="<0,5", calcio="1.234,5", magnesio="n/d")
        assert a.fosforo == 12.5
        assert a.potassio == 0.5
        assert a.calcio == 1234.5
        assert a.magnesio is None


# --------------------------------------------------------------------------- #
# Motor completo
# --------------------------------------------------------------------------- #
class TestMotor:
    def setup_method(self) -> None:
        self.engine = AgronomicEngine(CatalogService())

    def test_amostra_critica_gera_calagem_com_produtos(self) -> None:
        a = _amostra(
            ca_cmolc=1.5, mg_cmolc=0.4, k_cmolc=0.1, h_al_cmolc=6.0, al_cmolc=0.8,
            mo_g_dm3=30.0, p_mg_dm3=5.0, argila_g_kg=450.0, profundidade_inicial_cm=0.0,
            profundidade_final_cm=20.0,
        )
        r = self.engine.analisar_amostra(a)
        assert r.severidade == "critico"
        assert r.camada_superficial is True
        # SB = 2,0 ; CTC = 8,0 ; V = 25% ; NC = 45 × 8 / 85 = 4,235 t/ha
        assert r.balanco.v_percent == pytest.approx(25.0)
        calagem = next(p for p in r.prescricoes if p.tipo == "calagem")
        assert calagem.dose_valor == pytest.approx(4.24, abs=0.01)
        assert calagem.principio_ativo is not None
        assert calagem.principio_ativo.id == "calcario_dolomitico"
        assert len(calagem.principio_ativo.produtos) == 3
        assert "t/ha de Calcário Dolomítico" in calagem.dose_texto
        tipos = {p.tipo for p in r.prescricoes}
        assert {"potassio", "fosforo"} <= tipos
        assert r.textura.classe == "Argilosa"

    def test_calcario_calcitico_quando_mg_alto_e_ca_mg_baixa(self) -> None:
        a = _amostra(ca_cmolc=2.0, mg_cmolc=1.2, k_cmolc=0.4, h_al_cmolc=6.0, profundidade_inicial_cm=0.0)
        r = self.engine.analisar_amostra(a)
        calagem = next(p for p in r.prescricoes if p.tipo == "calagem")
        assert calagem.principio_ativo is not None and calagem.principio_ativo.id == "calcario_calcitico"

    def test_amostra_equilibrada_nao_gera_calagem(self) -> None:
        a = _amostra(ca_cmolc=5.0, mg_cmolc=1.5, k_cmolc=0.5, h_al_cmolc=2.5, p_mg_dm3=50.0)
        r = self.engine.analisar_amostra(a)
        assert r.severidade == "equilibrado"
        assert not any(p.tipo == "calagem" for p in r.prescricoes)

    def test_subsuperficie_prescreve_gesso_e_nao_calagem(self) -> None:
        a = _amostra(
            ca_cmolc=0.3, mg_cmolc=0.2, k_cmolc=0.05, h_al_cmolc=5.0, al_cmolc=1.2, argila_g_kg=500.0,
            profundidade_inicial_cm=20.0, profundidade_final_cm=40.0,
        )
        r = self.engine.analisar_amostra(a)
        assert r.camada_superficial is False
        assert [p.tipo for p in r.prescricoes] == ["gessagem"]
        gesso = r.prescricoes[0]
        assert gesso.dose_valor == pytest.approx(2.5)  # 50 × 50% = 2500 kg/ha
        assert gesso.principio_ativo is not None and gesso.principio_ativo.id == "gesso_agricola"
        assert any("subsuperfície" in av for av in r.avisos)

    def test_solo_arenoso_usa_ssp(self) -> None:
        a = _amostra(
            ca_cmolc=1.0, mg_cmolc=0.4, k_cmolc=0.15, h_al_cmolc=2.0, mo_g_dm3=10.0, p_mg_dm3=4.0,
            profundidade_inicial_cm=0.0,
        )
        r = self.engine.analisar_amostra(a)
        assert r.textura.codigo == "arenosa"
        fosforo = next(p for p in r.prescricoes if p.tipo == "fosforo")
        assert fosforo.principio_ativo is not None and fosforo.principio_ativo.id == "superfosfato_simples"
        assert any("lixiviação" in av for av in r.avisos)

    def test_potassio_usa_sop_com_enxofre_baixo(self) -> None:
        a = _amostra(
            ca_cmolc=3.0, mg_cmolc=1.0, k_cmolc=0.1, h_al_cmolc=4.0, s_mg_dm3=5.0, profundidade_inicial_cm=0.0
        )
        r = self.engine.analisar_amostra(a)
        k = next(p for p in r.prescricoes if p.tipo == "potassio")
        assert k.principio_ativo is not None and k.principio_ativo.id == "sulfato_de_potassio"

    def test_indicadores_executivos_e_p_por_metodo(self) -> None:
        resina = [
            _amostra(talhao="104", ca_cmolc=1.0, mg_cmolc=0.5, k_cmolc=0.1, h_al_cmolc=6.0, p_mg_dm3=10.0),
            _amostra(talhao="105", ca_cmolc=5.0, mg_cmolc=1.5, k_cmolc=0.5, h_al_cmolc=2.0, p_mg_dm3=30.0),
        ]
        mehlich = [_amostra(talhao="107", metodo_p="mehlich1", ca_cmolc=3.0, mg_cmolc=1.0, k_cmolc=0.2,
                            h_al_cmolc=5.0, p_mg_dm3=4.0)]
        talhoes = [self.engine.analisar_amostra(a) for a in resina + mehlich]
        ind = consolidar_indicadores(talhoes)
        assert ind.total_talhoes == 3
        # 104: V = 21,1% · 105: V = 77,8% · 107: V = 45,7% → dois talhões abaixo de 50%
        assert ind.talhoes_criticos == 2
        assert ind.media_v_percent == pytest.approx(48.2, abs=0.1)
        medias = {m.metodo: m.media_mg_dm3 for m in ind.media_fosforo}
        assert medias == {"resina": 20.0, "mehlich1": 4.0}

    def test_calagem_sem_ctc_gera_aviso(self) -> None:
        a = _amostra(v_impresso_percent=40.0)
        r = self.engine.analisar_amostra(a)
        assert r.severidade == "critico"
        assert r.prescricoes == []
        assert any("CTC" in av for av in r.avisos)


# --------------------------------------------------------------------------- #
# Gatekeeper
# --------------------------------------------------------------------------- #
class TestGatekeeper:
    def test_descarta_certificado_paqlf(self) -> None:
        texto = (
            "CERTIFICADO DE EXCELÊNCIA — Programa PAQLF. Certificamos que o laboratório participou do "
            "ensaio de proficiência promovido pela Embrapa Solos no ano de 2024."
        )
        d = GatekeeperService().triagem_previa(texto)
        assert d.categoria == "ignorar"
        assert d.tipo_documento == "certificado_institucional"

    def test_descarta_ensaio_geoquimico(self) -> None:
        texto = "Relatório de ensaio geoquímico — digestão com água régia e leitura por ICP-OES para a CPRM."
        d = GatekeeperService().triagem_previa(texto)
        assert d.categoria == "ignorar"
        assert d.tipo_documento == "ensaio_geoquimico"

    def test_aprova_laudo_com_selo_paqlf(self) -> None:
        texto = (
            "Laboratório Agro — selo PAQLF. Laudo de análise de solo. Talhão 104 amostra 0-20 cm. "
            "pH CaCl2, M.O. g/dm3, P resina, K mmolc/dm3, Ca, Mg, H+Al, SB, CTC, V%."
        )
        assert GatekeeperService().triagem_previa(texto).aprovado

    def test_sem_texto_delega_ao_modelo(self) -> None:
        assert GatekeeperService().triagem_previa("").aprovado

    def test_avaliacao_pos_extracao(self) -> None:
        gk = GatekeeperService()
        laudo = _laudo([_extraida(calcio=3.0)])
        assert gk.avaliar_extracao(laudo).aprovado
        vazio = _laudo([])
        assert gk.avaliar_extracao(vazio).categoria == "erro"
        certificado = laudo.model_copy(
            update={"classificacao_documento": TipoDocumento.CERTIFICADO_INSTITUCIONAL}
        )
        assert gk.avaliar_extracao(certificado).categoria == "ignorar"


class TestCatalogo:
    def test_catalogo_padrao_e_extensivel(self) -> None:
        c = CatalogService()
        assert len(c.listar()) == 7
        assert len(c.equivalentes("gesso_agricola")) == 3
        assert {p.id for p in c.buscar("potassio")} == {"cloreto_de_potassio", "sulfato_de_potassio"}
        novo = c.obter("cloreto_de_potassio").model_copy(update={"id": "kcl_x"})
        c.registrar(novo)
        assert len(c.listar()) == 8
        with pytest.raises(Exception):
            c.registrar(novo)
