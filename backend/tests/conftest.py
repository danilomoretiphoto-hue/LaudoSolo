"""Fixtures partilhadas: servidor Ollama simulado via ``httpx.MockTransport`` (sem rede)."""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Union

import httpx
import pytest

MODELO_TESTE = "qwen2.5vl:3b"

RespostaFalsa = Union[httpx.Response, Exception, str, Callable[[httpx.Request], httpx.Response]]


def resposta_chat(conteudo: str, done_reason: str = "stop", status: int = 200) -> httpx.Response:
    """Corpo no formato de ``POST /api/chat`` com ``stream=false``."""
    return httpx.Response(
        status,
        json={
            "model": MODELO_TESTE,
            "created_at": "2026-10-31T12:00:00Z",
            "message": {"role": "assistant", "content": conteudo},
            "done": True,
            "done_reason": done_reason,
            "prompt_eval_count": 2900,
            "eval_count": 640,
        },
    )


def amostra_vlm(**campos: Any) -> Dict[str, Any]:
    """Amostra no esquema bruto do modelo de visão, com todas as chaves a ``null``."""
    base: Dict[str, Any] = {
        chave: None
        for chave in (
            "identificacao", "codigo_amostra", "profundidade", "ph_cacl2", "ph_h2o", "materia_organica",
            "unidade_mo", "p", "unidade_p", "k", "unidade_k", "ca", "mg", "al", "h_al", "unidade_bases",
            "sb", "ctc", "v_percent", "m_percent", "s_so4", "b", "cu", "fe", "mn", "zn",
            "argila_percent", "silte_percent", "areia_percent", "unidade_granulometria",
        )
    }
    base.update(campos)
    return base


def laudo_iac_vlm() -> Dict[str, Any]:
    """Laudo multitalhão no padrão IAC (mmolc/dm³, P-resina, argila em g/kg)."""
    iac = {"unidade_bases": "mmolc/dm3", "unidade_k": "mmolc/dm3", "unidade_mo": "g/dm3", "unidade_p": "mg/dm3"}
    return {
        "classificacao_documento": "laudo_analitico_solo",
        "metadados": {
            "laboratorio": "Lab Teste", "numero_laudo": "2025/001", "data_emissao": "10/03/2025",
            "proprietario": "João da Silva", "fazenda": "Fazenda Boa Vista", "municipio_uf": "Franca/SP",
            "cultura": None,
        },
        "metodo_fosforo": "resina",
        "amostras": [
            amostra_vlm(identificacao="104", profundidade="0-20", ca=15.0, mg=4.0, k=1.0, h_al=60.0, al=6.0,
                        sb=20.0, ctc=80.0, v_percent=25.0, materia_organica=28.0, p=6.0,
                        argila_percent=450.0, unidade_granulometria="g/kg", **iac),
            amostra_vlm(identificacao="104", profundidade="20-40", ca=3.0, mg=2.0, k=0.5, h_al=50.0, al=12.0,
                        argila_percent=470.0, unidade_granulometria="g/kg", **iac),
            # V% impresso (60) diverge do recalculado (71,6) em mais de 5 p.p.
            amostra_vlm(identificacao="105", profundidade="0-20", ca=45.0, mg=15.0, k=3.0, h_al=25.0,
                        sb=63.0, ctc=88.0, v_percent=60.0, materia_organica=30.0, p=40.0, **iac),
        ],
        "observacoes_leitura": None,
    }


class FakeOllama:
    """Servidor Ollama simulado.

    * ``GET /api/tags`` devolve ``modelos``.
    * ``POST /api/chat`` consome ``respostas_chat`` (fila) e, vazia, devolve ``conteudo_padrao``.
      Cada item da fila pode ser um ``httpx.Response``, uma exceção a levantar, uma string
      (conteúdo do modelo) ou uma função ``request -> Response``.
    * ``offline = True`` simula ligação recusada em qualquer rota.
    """

    def __init__(self) -> None:
        self.modelos: List[str] = [MODELO_TESTE, "llama3.2:3b"]
        self.respostas_chat: List[RespostaFalsa] = []
        self.conteudo_padrao: str = json.dumps(laudo_iac_vlm(), ensure_ascii=False)
        self.offline = False
        self.pedidos: List[httpx.Request] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handler)

    @property
    def pedidos_chat(self) -> List[Dict[str, Any]]:
        return [json.loads(r.content) for r in self.pedidos if r.url.path == "/api/chat"]

    def _handler(self, request: httpx.Request) -> httpx.Response:
        self.pedidos.append(request)
        if self.offline:
            raise httpx.ConnectError("[Errno 111] Connection refused", request=request)
        if request.url.path == "/api/tags" and request.method == "GET":
            return httpx.Response(200, json={"models": [{"name": n, "model": n, "size": 1} for n in self.modelos]})
        if request.url.path == "/api/chat" and request.method == "POST":
            if not self.respostas_chat:
                return resposta_chat(self.conteudo_padrao)
            item = self.respostas_chat.pop(0)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, httpx.Response):
                return item
            if isinstance(item, str):
                return resposta_chat(item)
            return item(request)
        return httpx.Response(404, json={"error": "rota inexistente"})


@pytest.fixture()
def fake_ollama() -> FakeOllama:
    return FakeOllama()
