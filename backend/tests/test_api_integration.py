"""Testes de integração da API e do watchdog (Gemini simulado — sem rede)."""

from __future__ import annotations

import importlib
import io
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import get_settings
from app.schemas.extraction_schema import AmostraExtraida, LaudoExtractionSchema


def _laudo_simulado() -> LaudoExtractionSchema:
    def amostra(**kw: Any) -> Dict[str, Any]:
        base: Dict[str, Any] = {nome: None for nome in AmostraExtraida.model_fields}
        base.update(kw)
        return base

    return LaudoExtractionSchema.model_validate(
        {
            "classificacao_documento": "laudo_analitico_solo",
            "justificativa_classificacao": "Tabela de fertilidade multitalhão.",
            "metadados": {
                "nome_fazenda": "Fazenda Boa Vista", "localidade": "Franca/SP", "laboratorio": "Lab Teste",
                "protocolo": "2025/001", "cliente_proprietario": None, "data_emissao": "10/03/2025", "cultura": None,
            },
            "unidades": {
                "unidade_calcio": "mmolc/dm3", "unidade_magnesio": "mmolc/dm3", "unidade_potassio": "mmolc/dm3",
                "unidade_aluminio": "mmolc/dm3", "unidade_h_al": "mmolc/dm3", "unidade_soma_bases": "mmolc/dm3",
                "unidade_ctc": "mmolc/dm3", "unidade_materia_organica": "g/dm3", "unidade_granulometria": "g/kg",
            },
            "metodo_fosforo": "resina",
            "amostras": [
                amostra(talhao="104", profundidade_rotulo="0-20", calcio=15.0, magnesio=4.0, potassio=1.0,
                        h_al=60.0, aluminio=6.0, soma_bases=20.0, ctc=80.0, materia_organica=28.0, fosforo=6.0,
                        argila=450.0),
                amostra(talhao="104", profundidade_rotulo="20-40", calcio=3.0, magnesio=2.0, potassio=0.5,
                        h_al=50.0, aluminio=12.0, argila=470.0),
                amostra(talhao="105", profundidade_rotulo="0-20", calcio=45.0, magnesio=15.0, potassio=3.0,
                        h_al=25.0, soma_bases=63.0, ctc=88.0, materia_organica=30.0, fosforo=40.0),
            ],
            "observacoes_leitura": None,
        }
    )


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 200), (240, 240, 240)).save(buf, format="PNG")
    return buf.getvalue()


def _pdf_com_texto(texto: str) -> bytes:
    conteudo = f"BT /F1 12 Tf 40 700 Td ({texto}) Tj ET".encode("latin-1")
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(conteudo)).encode() + b" >>\nstream\n" + conteudo + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    saida = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objetos, start=1):
        offsets.append(len(saida))
        saida += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(saida)
    saida += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        saida += f"{off:010d} 00000 n \n".encode()
    saida += f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(saida)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5vl:3b")
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    monkeypatch.setenv("FRONTEND_DIR", str(tmp_path / "sem-frontend"))
    get_settings.cache_clear()
    import app.main as main

    main = importlib.reload(main)
    monkeypatch.setattr(
        main.ExtractionService, "extrair", lambda self, dados, mime: _laudo_simulado(), raising=True
    )
    with TestClient(main.app) as c:
        yield c
    get_settings.cache_clear()


def test_health(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    corpo = r.json()
    assert corpo["status"] == "ok" and corpo["gemini_configurado"] is True
    assert corpo["ollama_modelo"] == "qwen2.5vl:3b"
    assert isinstance(corpo["ollama_disponivel"], bool)


def test_upload_png_e_recuperacao(client: TestClient) -> None:
    r = client.post("/api/v1/laudos/upload", files={"arquivo": ("foto.png", _png_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    laudo = r.json()["laudo"]
    assert laudo["metadados"]["nome_fazenda"] == "Fazenda Boa Vista"
    assert len(laudo["talhoes"]) == 3
    t104 = laudo["talhoes"][0]
    assert t104["balanco"]["sb_cmolc"] == pytest.approx(2.0)
    assert t104["balanco"]["ctc_cmolc"] == pytest.approx(8.0)
    assert t104["balanco"]["v_percent"] == pytest.approx(25.0)
    assert t104["severidade"] == "critico"
    assert any(p["tipo"] == "calagem" for p in t104["prescricoes"])
    assert laudo["talhoes"][1]["camada_superficial"] is False
    assert [p["tipo"] for p in laudo["talhoes"][1]["prescricoes"]] == ["gessagem"]
    assert laudo["indicadores"]["talhoes_criticos"] == 1
    assert laudo["indicadores"]["media_fosforo"][0]["metodo"] == "resina"

    rid = r.json()["report_id"]
    g = client.get(f"/api/v1/laudos/{rid}")
    assert g.status_code == 200 and g.json()["report_id"] == rid

    storage = Path(get_settings().storage_dir)
    assert len(list((storage / "processados").glob("*.png"))) == 1
    assert (storage / "resultados" / f"{rid}.json").is_file()


@pytest.mark.parametrize(
    ("nome", "dados", "mime_type"),
    [
        ("foto.png", _png_bytes(), "image/png"),
        ("laudo.pdf", _pdf_com_texto("LAUDO DE ANALISE DE SOLO"), "application/pdf"),
    ],
)
def test_upload_ollama_seleciona_motor_local(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    nome: str,
    dados: bytes,
    mime_type: str,
) -> None:
    import app.main as main

    async def extrair_com_ollama(self: Any, documento: Any) -> LaudoExtractionSchema:
        assert documento.imagens
        return _laudo_simulado()

    monkeypatch.setattr(main.OllamaExtractor, "extrair", extrair_com_ollama)
    r = client.post(
        "/api/v1/laudos/upload",
        files={"arquivo": (nome, dados, mime_type)},
        data={"provider": "ollama"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["laudo"]["modelo_llm"] == "qwen2.5vl:3b"


def test_provider_invalido_e_rejeitado(client: TestClient) -> None:
    r = client.post(
        "/api/v1/laudos/upload",
        files={"arquivo": ("foto.png", _png_bytes(), "image/png")},
        data={"provider": "outro"},
    )
    assert r.status_code == 422
    assert r.json()["erro"]["codigo"] == "REQUISICAO_INVALIDA"


def test_laudo_inexistente_e_id_invalido(client: TestClient) -> None:
    for rid in ("0" * 32, "xyz"):
        r = client.get(f"/api/v1/laudos/{rid}")
        assert r.status_code == 404
        assert r.json()["sucesso"] is False and r.json()["erro"]["codigo"] == "LAUDO_NAO_ENCONTRADO"
    # Tentativa de path traversal: rejeitada ainda no roteamento, também em JSON estruturado.
    r = client.get("/api/v1/laudos/../../etc/passwd")
    assert r.status_code == 404 and r.json()["sucesso"] is False


def test_formato_invalido_e_arquivo_vazio(client: TestClient) -> None:
    r = client.post("/api/v1/laudos/upload", files={"arquivo": ("a.txt", b"ola mundo", "text/plain")})
    assert r.status_code == 415 and r.json()["erro"]["codigo"] == "ARQUIVO_INVALIDO"
    r = client.post("/api/v1/laudos/upload", files={"arquivo": ("vazio.pdf", b"", "application/pdf")})
    assert r.status_code == 415


def test_pdf_corrompido_vai_para_erros(client: TestClient) -> None:
    r = client.post(
        "/api/v1/laudos/upload", files={"arquivo": ("quebrado.pdf", b"%PDF-1.4 isto nao e um pdf", "application/pdf")}
    )
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "ARQUIVO_CORROMPIDO"
    erros = Path(get_settings().storage_dir) / "erros"
    assert list(erros.glob("*.pdf")) and list(erros.glob("*.log"))


def test_certificado_paqlf_e_ignorado_sem_chamar_llm(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main

    def _nao_deve_chamar(self: Any, dados: bytes, mime: str) -> None:
        raise AssertionError("O LLM não deveria ser chamado para certificados.")

    monkeypatch.setattr(main.ExtractionService, "extrair", _nao_deve_chamar)
    pdf = _pdf_com_texto(
        "CERTIFICADO DE EXCELENCIA PAQLF Embrapa Solos. Certificamos que o laboratorio participou "
        "do ensaio de proficiencia."
    )
    r = client.post("/api/v1/laudos/upload", files={"arquivo": ("certificado.pdf", pdf, "application/pdf")})
    assert r.status_code == 422, r.text
    assert r.json()["erro"]["codigo"] == "DOCUMENTO_NAO_AGRONOMICO"
    assert r.json()["erro"]["detalhes"]["tipo_documento"] == "certificado_institucional"
    assert list((Path(get_settings().storage_dir) / "ignorados").glob("*.pdf"))


def test_parametros_invalidos_e_catalogo(client: TestClient) -> None:
    r = client.post(
        "/api/v1/laudos/upload",
        files={"arquivo": ("foto.png", _png_bytes(), "image/png")},
        data={"v2": "150", "prnt": "85"},
    )
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "PARAMETROS_INVALIDOS"

    r = client.post("/api/v1/laudos/upload", data={"v2": "70"})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "REQUISICAO_INVALIDA"

    cat = client.get("/api/v1/catalogo").json()
    assert cat["total"] == 7


def test_watcher_processa_arquivo_da_entrada(client: TestClient, tmp_path: Path) -> None:
    """Fluxo completo da pasta monitorizada, incluindo cópia em andamento."""
    import app.main as main
    from app.utils.file_handler import FileArchiver, FolderWatcher

    settings = get_settings()
    pipeline = main.app.state.pipeline
    watcher = FolderWatcher(settings, pipeline.processar_arquivo_entrada, FileArchiver(settings))
    watcher.start()
    try:
        origem = tmp_path / "foto_lote.png"
        origem.write_bytes(_png_bytes())
        destino = settings.entrada_dir / "foto_lote.png"
        shutil.copy(origem, destino)

        processados = settings.processados_dir
        limite = time.monotonic() + 20
        while time.monotonic() < limite and not list(processados.glob("*foto_lote.png")):
            time.sleep(0.3)
        assert list(processados.glob("*foto_lote.png")), "o ficheiro não foi processado"
        assert not destino.exists()
        assert watcher.ativo
    finally:
        watcher.stop()
