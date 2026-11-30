"""Testes unitários do cliente Ollama (respostas HTTP simuladas, sem rede nem modelo real)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import io
import json
from typing import Any, Dict

import httpx
import pytest
from PIL import Image

from app.config import Settings
from app.exceptions import ExtracaoError, ExtratorIndisponivelError
from app.schemas.extraction_schema import (
    MetodoFosforo,
    TipoDocumento,
    UnidadeCatiao,
    UnidadeGranulometria,
    UnidadeMateriaOrganica,
)
from app.schemas.vlm_schema import (
    normalizar_metodo_fosforo,
    normalizar_unidade_catiao,
    normalizar_unidade_mo,
)
from app.services.extractor_ollama import OllamaExtractor, limpar_json
from app.services.image_processor import DocumentoProcessado, ImageProcessor
from conftest import MODELO_TESTE, FakeOllama, amostra_vlm, resposta_chat


@pytest.fixture()
def settings() -> Settings:
    return dataclasses.replace(
        Settings.from_env(),
        ollama_base_url="http://ollama.test:11434",
        ollama_model=MODELO_TESTE,
        ollama_timeout_s=180.0,
        ollama_max_retries=2,
        ollama_num_ctx=12288,
        ollama_num_predict=4096,
    )


@pytest.fixture()
def documento() -> DocumentoProcessado:
    buffer = io.BytesIO()
    Image.new("RGB", (640, 480), (250, 250, 250)).save(buffer, format="PNG")
    return ImageProcessor().processar(buffer.getvalue())


def _extrator(settings: Settings, fake: FakeOllama) -> OllamaExtractor:
    return OllamaExtractor(settings, transport=fake.transport, espera_base_s=0.0)


def _extrair(settings: Settings, fake: FakeOllama, documento: DocumentoProcessado) -> Any:
    return asyncio.run(_extrator(settings, fake).extrair(documento))


def _laudo(**campos: Any) -> str:
    base: Dict[str, Any] = {"classificacao_documento": "laudo_analitico_solo", "metodo_fosforo": "resina"}
    base.update(campos)
    return json.dumps(base, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# Payload e mapeamento
# --------------------------------------------------------------------------- #
class TestPayloadEMapeamento:
    def test_payload_enviado_ao_ollama(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        _extrair(settings, fake_ollama, documento)

        pedido = fake_ollama.pedidos[0]
        assert pedido.method == "POST"
        assert str(pedido.url) == "http://ollama.test:11434/api/chat"
        corpo = fake_ollama.pedidos_chat[0]
        assert corpo["model"] == MODELO_TESTE
        assert corpo["stream"] is False
        assert corpo["format"] == "json"
        assert corpo["options"] == {"temperature": 0.0, "num_ctx": 12288, "num_predict": 4096}

        sistema, usuario = corpo["messages"]
        assert sistema["role"] == "system"
        assert "OCR" in sistema["content"] and "mehlich1" in sistema["content"]
        assert "vírgula decimal" in sistema["content"]
        assert usuario["role"] == "user" and len(usuario["images"]) == 1
        assert base64.b64decode(usuario["images"][0])[:3] == b"\xff\xd8\xff"  # JPEG

    def test_mapeia_saida_bruta_para_esquema_interno(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        laudo = _extrair(settings, fake_ollama, documento)

        assert laudo.classificacao_documento == TipoDocumento.LAUDO_ANALITICO_SOLO
        assert laudo.metodo_fosforo == MetodoFosforo.RESINA
        assert laudo.metadados.nome_fazenda == "Fazenda Boa Vista"
        assert laudo.metadados.localidade == "Franca/SP"
        assert laudo.metadados.protocolo == "2025/001"
        assert laudo.metadados.cliente_proprietario == "João da Silva"
        assert laudo.unidades.unidade_calcio == UnidadeCatiao.MMOLC_DM3
        assert laudo.unidades.unidade_ctc == UnidadeCatiao.MMOLC_DM3
        assert laudo.unidades.unidade_potassio == UnidadeCatiao.MMOLC_DM3
        assert laudo.unidades.unidade_materia_organica == UnidadeMateriaOrganica.G_DM3
        assert laudo.unidades.unidade_granulometria == UnidadeGranulometria.G_KG
        assert len(laudo.amostras) == 3
        primeira = laudo.amostras[0]
        assert (primeira.talhao, primeira.profundidade_rotulo) == ("104", "0-20")
        assert (primeira.calcio, primeira.magnesio, primeira.potassio) == (15.0, 4.0, 1.0)
        assert (primeira.h_al, primeira.aluminio, primeira.soma_bases, primeira.ctc) == (60.0, 6.0, 20.0, 80.0)
        assert primeira.argila == 450.0 and primeira.fosforo == 6.0

    def test_k_sem_unidade_fica_para_inferencia_do_normalizador(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(
            _laudo(amostras=[amostra_vlm(identificacao="1", ca=2.0, mg=0.8, k=78.2, unidade_bases="cmolc/dm3")])
        )
        laudo = _extrair(settings, fake_ollama, documento)
        assert laudo.unidades.unidade_calcio == UnidadeCatiao.CMOLC_DM3
        assert laudo.unidades.unidade_potassio == UnidadeCatiao.DESCONHECIDA
        assert laudo.unidades.unidade_granulometria == UnidadeGranulometria.DESCONHECIDA

    def test_documento_nao_agronomico_devolve_amostras_vazias(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(
            json.dumps({"classificacao_documento": "certificado_institucional", "amostras": []})
        )
        laudo = _extrair(settings, fake_ollama, documento)
        assert laudo.classificacao_documento == TipoDocumento.CERTIFICADO_INSTITUCIONAL
        assert laudo.amostras == []

    def test_classificacao_corrigida_quando_ha_ph_e_complexo_de_troca(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(
            _laudo(
                classificacao_documento="outro_nao_agronomico",
                amostras=[amostra_vlm(identificacao="7", ph_cacl2=4.8, h_al=5.2, ca=1.0, mg=0.4, k=0.1)],
            )
        )
        laudo = _extrair(settings, fake_ollama, documento)
        assert laudo.classificacao_documento == TipoDocumento.LAUDO_ANALITICO_SOLO
        assert len(laudo.amostras) == 1
        assert "classificou o documento" in (laudo.observacoes_leitura or "")


# --------------------------------------------------------------------------- #
# Limpeza de JSON
# --------------------------------------------------------------------------- #
class TestLimpezaJson:
    def test_remove_cerca_markdown_e_texto_em_volta(self) -> None:
        texto = 'Segue a extração:\n```json\n{"metodo_fosforo": "resina", "amostras": []}\n```\nAtenciosamente.'
        assert limpar_json(texto) == {"metodo_fosforo": "resina", "amostras": []}

    def test_cerca_sem_linguagem_e_objeto_solto(self) -> None:
        assert limpar_json('```\n{"a": 1}\n```') == {"a": 1}
        assert limpar_json('O resultado é {"a": {"b": "x}y"}} fim') == {"a": {"b": "x}y"}}

    def test_repara_virgula_decimal_virgulas_finais_e_literais_python(self) -> None:
        texto = '{"amostras": [{"ca": 1,5, "mg": 0,75, "al": None,},], "ok": True}'
        assert limpar_json(texto) == {"amostras": [{"ca": 1.5, "mg": 0.75, "al": None}], "ok": True}

    def test_lista_de_amostras_na_raiz_e_objeto_embrulhado(self) -> None:
        assert limpar_json('[{"identificacao": "1"}]') == {"amostras": [{"identificacao": "1"}]}
        assert limpar_json('{"laudo": {"amostras": []}}') == {"amostras": []}

    @pytest.mark.parametrize("texto", ["", "   ", "não consegui ler a imagem", '{"amostras": [', "42"])
    def test_texto_sem_json_utilizavel(self, texto: str) -> None:
        with pytest.raises(ValueError):
            limpar_json(texto)

    def test_valores_textuais_e_sinonimos_sao_normalizados(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(
            "```json\n"
            + _laudo(
                metodo_fosforo="Mehlich-1 (duplo ácido)",
                amostras=[
                    amostra_vlm(identificacao=12, ph_cacl2="5,2", ca="<0,5", mg="-", p="1.234,5",
                                unidade_bases="cmol(+)/dm³", unidade_mo="dag/kg", materia_organica="2,8")
                ],
            )
            + "\n```"
        )
        laudo = _extrair(settings, fake_ollama, documento)
        a = laudo.amostras[0]
        assert laudo.metodo_fosforo == MetodoFosforo.MEHLICH1
        assert a.talhao == "12" and a.ph_cacl2 == 5.2 and a.calcio == 0.5 and a.magnesio is None
        assert a.fosforo == 1234.5 and a.materia_organica == 2.8
        assert laudo.unidades.unidade_calcio == UnidadeCatiao.CMOLC_DM3
        assert laudo.unidades.unidade_materia_organica == UnidadeMateriaOrganica.DAG_KG

    @pytest.mark.parametrize(
        ("texto", "esperado"),
        [
            ("Resina trocadora de íons", MetodoFosforo.RESINA),
            ("mehlich1", MetodoFosforo.MEHLICH1),
            ("Carolina do Norte", MetodoFosforo.MEHLICH1),
            ("bray", MetodoFosforo.BRAY_OLSEN),
            ("Olsen", MetodoFosforo.BRAY_OLSEN),
            ("Mehlich-3", MetodoFosforo.DESCONHECIDO),
            (None, MetodoFosforo.DESCONHECIDO),
        ],
    )
    def test_metodo_fosforo(self, texto: Any, esperado: MetodoFosforo) -> None:
        assert normalizar_metodo_fosforo(texto) == esperado

    def test_unidades(self) -> None:
        assert normalizar_unidade_catiao("meq/100 cm³") == UnidadeCatiao.CMOLC_DM3
        assert normalizar_unidade_catiao("mmol c/dm3") == UnidadeCatiao.MMOLC_DM3
        assert normalizar_unidade_catiao("ppm") == UnidadeCatiao.PPM
        assert normalizar_unidade_catiao("mg/dm3") == UnidadeCatiao.MG_DM3
        assert normalizar_unidade_catiao(None) == UnidadeCatiao.DESCONHECIDA
        assert normalizar_unidade_mo("%") == UnidadeMateriaOrganica.PERCENTUAL
        assert normalizar_unidade_mo("g/kg") == UnidadeMateriaOrganica.G_KG


# --------------------------------------------------------------------------- #
# Retentativas e erros
# --------------------------------------------------------------------------- #
class TestRetentativas:
    def test_repete_erros_transitorios_ate_ter_sucesso(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat += [
            httpx.Response(503, json={"error": "server busy"}),
            httpx.Response(500, json={"error": "llama runner process has terminated"}),
        ]
        laudo = _extrair(settings, fake_ollama, documento)
        assert len(laudo.amostras) == 3
        assert len(fake_ollama.pedidos_chat) == 3  # 1 tentativa + 2 retentativas

    def test_esgota_as_duas_retentativas(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat += [httpx.Response(503, json={"error": "busy"}) for _ in range(4)]
        with pytest.raises(ExtracaoError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert erro.value.detalhes["http_status_upstream"] == 503
        assert len(fake_ollama.pedidos_chat) == 3

    def test_sem_retentativas_quando_configurado_zero(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(httpx.Response(502, json={"error": "bad gateway"}))
        with pytest.raises(ExtracaoError):
            _extrair(dataclasses.replace(settings, ollama_max_retries=0), fake_ollama, documento)
        assert len(fake_ollama.pedidos_chat) == 1

    def test_ollama_offline_gera_extrator_indisponivel(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.offline = True
        with pytest.raises(ExtratorIndisponivelError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert erro.value.http_status == 503
        assert "ollama serve" in erro.value.mensagem
        assert len(fake_ollama.pedidos) == 3

    def test_modelo_nao_instalado_nao_e_repetido(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(
            httpx.Response(404, json={"error": f'model "{MODELO_TESTE}" not found, try pulling it first'})
        )
        with pytest.raises(ExtratorIndisponivelError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert f"ollama pull {MODELO_TESTE}" in erro.value.mensagem
        assert len(fake_ollama.pedidos_chat) == 1

    def test_pedido_rejeitado_nao_e_repetido(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(httpx.Response(400, json={"error": "invalid image data"}))
        with pytest.raises(ExtracaoError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert "invalid image data" in erro.value.mensagem
        assert len(fake_ollama.pedidos_chat) == 1

    def test_timeout_nao_e_repetido(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(httpx.ReadTimeout("timed out"))
        with pytest.raises(ExtracaoError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert "OLLAMA_TIMEOUT_SECONDS" in erro.value.mensagem
        assert len(fake_ollama.pedidos_chat) == 1

    def test_resposta_truncada_pelo_limite_de_tokens(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append(resposta_chat('{"amostras": [{"identificacao": "1"', done_reason="length"))
        with pytest.raises(ExtracaoError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert "OLLAMA_NUM_PREDICT" in erro.value.mensagem

    def test_json_invalido_aciona_pedido_de_correcao(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat.append("Desculpe, a tabela mostra valores de pH e cálcio.")
        laudo = _extrair(settings, fake_ollama, documento)

        assert len(laudo.amostras) == 3
        segundo = fake_ollama.pedidos_chat[1]["messages"]
        assert [m["role"] for m in segundo] == ["system", "user", "assistant", "user"]
        assert segundo[2]["content"].startswith("Desculpe")
        assert "não é um JSON válido" in segundo[3]["content"]
        assert segundo[1]["images"], "a imagem deve ser reenviada na correção"

    def test_json_invalido_persistente_gera_erro_de_extracao(
        self, settings: Settings, fake_ollama: FakeOllama, documento: DocumentoProcessado
    ) -> None:
        fake_ollama.respostas_chat += ["sem json"] * 3
        with pytest.raises(ExtracaoError) as erro:
            _extrair(settings, fake_ollama, documento)
        assert erro.value.http_status == 502
        assert erro.value.detalhes["resposta_inicio"] == "sem json"
        assert len(fake_ollama.pedidos_chat) == 3


# --------------------------------------------------------------------------- #
# Diagnóstico (/api/tags)
# --------------------------------------------------------------------------- #
class TestSaude:
    def test_modelo_instalado(self, settings: Settings, fake_ollama: FakeOllama) -> None:
        saude = asyncio.run(_extrator(settings, fake_ollama).verificar_saude())
        assert saude.pronto and saude.status == "ok"
        assert MODELO_TESTE in saude.modelos_instalados
        assert fake_ollama.pedidos[0].url.path == "/api/tags"

    def test_modelo_ausente(self, settings: Settings, fake_ollama: FakeOllama) -> None:
        fake_ollama.modelos = ["llama3.2:3b"]
        saude = asyncio.run(_extrator(settings, fake_ollama).verificar_saude())
        assert saude.online and not saude.modelo_disponivel
        assert saude.status == "modelo_ausente"
        assert f"ollama pull {MODELO_TESTE}" in saude.mensagem

    def test_offline(self, settings: Settings, fake_ollama: FakeOllama) -> None:
        fake_ollama.offline = True
        saude = asyncio.run(_extrator(settings, fake_ollama).verificar_saude())
        assert saude.status == "offline" and not saude.pronto

    def test_tag_latest_implicita(self, settings: Settings, fake_ollama: FakeOllama) -> None:
        fake_ollama.modelos = ["qwen2.5vl:latest"]
        sem_tag = dataclasses.replace(settings, ollama_model="qwen2.5vl")
        assert asyncio.run(_extrator(sem_tag, fake_ollama).verificar_saude()).pronto
        assert not asyncio.run(_extrator(settings, fake_ollama).verificar_saude()).pronto
