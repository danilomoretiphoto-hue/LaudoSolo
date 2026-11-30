"""Extração de laudos com um modelo de visão local (Qwen-VL) servido pelo Ollama.

Fluxo de :meth:`OllamaExtractor.extrair`:

1. ``POST {OLLAMA_BASE_URL}/api/chat`` com ``stream=false``, ``format="json"`` e
   ``temperature=0`` (extração determinística), enviando as páginas em base64.
2. Falhas transitórias (servidor a arrancar, ligação recusada, HTTP 5xx) são repetidas
   com espera exponencial, até ``OLLAMA_MAX_RETRIES`` novas tentativas (padrão: 2).
3. A resposta é limpa (cercas Markdown ```` ```json ````, texto antes/depois do objeto,
   vírgulas finais, vírgula decimal) e validada pelo esquema tolerante :class:`VlmLaudo`.
4. Se o JSON continuar inválido, o modelo recebe a própria resposta e um pedido de
   correção (*fallback*), consumindo uma das tentativas restantes.
5. O resultado é convertido para :class:`LaudoExtractionSchema`, o contrato interno
   consumido pelo Gatekeeper, pelo normalizador e pelo motor agronómico.

Tempos esgotados (``OLLAMA_TIMEOUT_SECONDS``) **não** são repetidos: em CPU, repetir
uma inferência que já excedeu o limite apenas triplicaria a espera do utilizador.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Tuple

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.exceptions import ExtracaoError, ExtratorIndisponivelError, LaudoSoloError
from app.schemas.extraction_schema import LaudoExtractionSchema
from app.schemas.vlm_schema import VlmLaudo
from app.services.image_processor import DocumentoProcessado

logger = logging.getLogger(__name__)

_CODIGOS_TRANSITORIOS = {408, 429, 500, 502, 503, 504}
_TIMEOUT_CONEXAO_S = 10.0
_LIMITE_ECO_RESPOSTA = 6000  # caracteres da resposta inválida reenviados no pedido de correção

SYSTEM_PROMPT = """\
Você é um analista de OCR especializado em laudos brasileiros de análise química de solo \
(laboratórios como IAC, Embrapa, Coopercitrus, TechSolo, Plante Certo, Nativa).
Leia a imagem com atenção e responda SOMENTE com um objeto JSON válido: sem markdown, sem comentários, \
sem texto antes ou depois.

REGRAS
1. Copie os números exatamente como impressos. Não calcule, não converta unidades e não invente valores. \
Campo ausente, ilegível ou "-" vale null.
2. Separador decimal: os laudos usam vírgula decimal. No JSON escreva com ponto: "5,2" -> 5.2; \
"1.234,5" -> 1234.5; "<0,5" -> 0.5. Não confunda ponto de milhar com decimal.
3. Gere uma entrada em "amostras" para cada talhão E para cada profundidade \
(ex.: talhão 104 em 0-20 e 20-40 cm = 2 entradas). "identificacao" é o talhão/gleba; \
"codigo_amostra" é o número da amostra no laboratório.
4. metodo_fosforo: leia o extrator do P no cabeçalho ou rodapé. "resina" = resina trocadora de íons (IAC); \
"mehlich1" = Mehlich-1, duplo ácido ou Carolina do Norte; "bray" = Bray-1 ou Olsen. \
Se o método não estiver escrito, use "desconhecido". Nunca presuma.
5. Unidades: leia o cabeçalho de cada coluna. unidade_bases vale para Ca, Mg, Al, H+Al, SB e CTC: \
"cmolc/dm3" (= meq/100 cm3 = cmol(+)/dm3) ou "mmolc/dm3" (= mmol(+)/dm3). unidade_k é a unidade da coluna K \
("mg/dm3" quando em mg/dm3 ou ppm). unidade_mo: "g/dm3", "g/kg", "dag/kg" ou "%". unidade_p: "mg/dm3" ou "ppm". \
unidade_granulometria: "%" ou "g/kg". Sem unidade escrita, use null.
6. pH: separe pH em CaCl2 (ph_cacl2) de pH em água (ph_h2o). S-SO4 (enxofre, mg/dm3) vai em s_so4. \
A soma de bases (SB, ou "S" no complexo de troca) vai em sb; CTC ou T em ctc; V% em v_percent; m% em m_percent.
7. classificacao_documento: "laudo_analitico_solo" (análise de fertilidade do solo); \
"certificado_institucional" (certificado de qualidade/proficiência, sem amostras); \
"ensaio_geoquimico" (água régia, ICP-OES, mineralogia); "outro_nao_agronomico" (qualquer outro). \
Se não for laudo de solo, devolva "amostras": [].
8. Registre em observacoes_leitura problemas de leitura (foto cortada, borrada, reflexo, colunas ilegíveis).

FORMATO OBRIGATÓRIO (exatamente estas chaves):
{
  "classificacao_documento": "laudo_analitico_solo",
  "metadados": {"laboratorio": null, "numero_laudo": null, "data_emissao": null, "proprietario": null,
                "fazenda": null, "municipio_uf": null, "cultura": null},
  "metodo_fosforo": "desconhecido",
  "amostras": [
    {"identificacao": null, "codigo_amostra": null, "profundidade": null,
     "ph_cacl2": null, "ph_h2o": null, "materia_organica": null, "unidade_mo": null,
     "p": null, "unidade_p": null, "k": null, "unidade_k": null,
     "ca": null, "mg": null, "al": null, "h_al": null, "unidade_bases": null,
     "sb": null, "ctc": null, "v_percent": null, "m_percent": null,
     "s_so4": null, "b": null, "cu": null, "fe": null, "mn": null, "zn": null,
     "argila_percent": null, "silte_percent": null, "areia_percent": null, "unidade_granulometria": null}
  ],
  "observacoes_leitura": null
}
"""

USER_PROMPT = (
    "Extraia deste laudo de análise de solo todos os talhões, profundidades, metadados, unidades "
    "e o método de extração do fósforo, seguindo as regras. Responda apenas com o JSON."
)

PROMPT_CORRECAO = (
    "A sua resposta anterior não é um JSON válido no formato pedido ({motivo}). "
    "Responda novamente APENAS com o objeto JSON completo, usando ponto como separador decimal, "
    "aspas duplas nas chaves e null nos campos ausentes."
)


# --------------------------------------------------------------------------- #
# Limpeza e interpretação do JSON devolvido pelo modelo
# --------------------------------------------------------------------------- #
_CERCA_MARKDOWN = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\r?\n?(.*?)```", re.DOTALL)
_VIRGULA_FINAL = re.compile(r",\s*([}\]])")
_DECIMAL_COM_VIRGULA = re.compile(r"(:\s*-?\d+),(\d+)(?=\s*[,}\]])")
_LITERAIS_PYTHON = {
    re.compile(r"(?<=[:\[,\s])None(?=\s*[,}\]])"): "null",
    re.compile(r"(?<=[:\[,\s])NaN(?=\s*[,}\]])"): "null",
    re.compile(r"(?<=[:\[,\s])True(?=\s*[,}\]])"): "true",
    re.compile(r"(?<=[:\[,\s])False(?=\s*[,}\]])"): "false",
}


def _extrair_bloco_json(texto: str) -> Optional[str]:
    """Devolve o primeiro objeto/lista JSON balanceado de ``texto`` (respeitando strings)."""
    inicio = next((i for i, c in enumerate(texto) if c in "{["), None)
    if inicio is None:
        return None
    profundidade = 0
    em_string = False
    escapado = False
    for indice in range(inicio, len(texto)):
        caractere = texto[indice]
        if em_string:
            if escapado:
                escapado = False
            elif caractere == "\\":
                escapado = True
            elif caractere == '"':
                em_string = False
            continue
        if caractere == '"':
            em_string = True
        elif caractere in "{[":
            profundidade += 1
        elif caractere in "}]":
            profundidade -= 1
            if profundidade == 0:
                return texto[inicio : indice + 1]
    return texto[inicio:]  # desbalanceado (provavelmente truncado): deixa o json.loads decidir


def _reparar_json(texto: str) -> str:
    """Correções conservadoras, aplicadas só quando o JSON original é inválido."""
    reparado = _DECIMAL_COM_VIRGULA.sub(r"\1.\2", texto)
    for padrao, substituto in _LITERAIS_PYTHON.items():
        reparado = padrao.sub(substituto, reparado)
    return _VIRGULA_FINAL.sub(r"\1", reparado)


def _como_objeto_laudo(valor: Any) -> Dict[str, Any]:
    """Aceita o objeto raiz, uma lista de amostras ou um objeto embrulhado (``{"laudo": {...}}``)."""
    if isinstance(valor, dict):
        if "amostras" not in valor and len(valor) == 1:
            interno = next(iter(valor.values()))
            if isinstance(interno, dict) and "amostras" in interno:
                return interno
        return valor
    if isinstance(valor, list) and all(isinstance(item, dict) for item in valor):
        return {"amostras": valor}
    raise ValueError("o JSON devolvido não é um objeto")


def limpar_json(texto: Optional[str]) -> Dict[str, Any]:
    """Extrai e interpreta o JSON da resposta do modelo.

    Remove cercas Markdown (```` ```json ... ``` ````), texto em volta do objeto e, se
    necessário, aplica reparos conservadores (vírgulas finais, vírgula decimal,
    literais Python ``None``/``True``/``False``).

    Raises:
        ValueError: nenhuma interpretação produziu um objeto JSON utilizável.
    """
    if texto is None or not texto.strip():
        raise ValueError("resposta vazia")
    bruto = texto.strip().lstrip("\ufeff")

    candidatos: List[str] = []
    cerca = _CERCA_MARKDOWN.search(bruto)
    if cerca:
        candidatos.append(cerca.group(1).strip())
    candidatos.append(bruto)

    ultimo_erro = "JSON não encontrado na resposta"
    for candidato in candidatos:
        bloco = _extrair_bloco_json(candidato) or candidato
        for variante in (bloco, _reparar_json(bloco)):
            try:
                return _como_objeto_laudo(json.loads(variante))
            except json.JSONDecodeError as exc:
                ultimo_erro = f"JSON inválido: {exc.msg} (posição {exc.pos})"
            except ValueError as exc:
                ultimo_erro = str(exc)
    raise ValueError(ultimo_erro)


def _mesmo_modelo(instalado: str, configurado: str) -> bool:
    """Compara nomes do Ollama tratando ``modelo`` e ``modelo:latest`` como iguais."""

    def normalizar(nome: str) -> str:
        nome = nome.strip().lower()
        return nome if ":" in nome.rsplit("/", 1)[-1] else f"{nome}:latest"

    return normalizar(instalado) == normalizar(configurado)


# --------------------------------------------------------------------------- #
# Diagnóstico
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SaudeOllama:
    """Resultado de ``GET /api/tags``: servidor ativo e modelo configurado instalado."""

    online: bool
    base_url: str
    modelo: str
    modelo_disponivel: bool
    modelos_instalados: Tuple[str, ...] = field(default_factory=tuple)
    latencia_ms: Optional[float] = None
    mensagem: str = ""

    @property
    def status(self) -> Literal["ok", "modelo_ausente", "offline"]:
        if not self.online:
            return "offline"
        return "ok" if self.modelo_disponivel else "modelo_ausente"

    @property
    def pronto(self) -> bool:
        return self.online and self.modelo_disponivel


class _FalhaTransitoria(Exception):
    """Falha que pode desaparecer numa nova tentativa; ``erro`` é o que se levanta no fim."""

    def __init__(self, erro: LaudoSoloError) -> None:
        super().__init__(erro.mensagem)
        self.erro = erro


# --------------------------------------------------------------------------- #
# Cliente
# --------------------------------------------------------------------------- #
class OllamaExtractor:
    """Cliente assíncrono da API ``/api/chat`` do Ollama para extração de laudos.

    Args:
        settings: configuração da aplicação (URL, modelo, timeout, tentativas, contexto).
        transport: transporte HTTPX opcional (``httpx.MockTransport`` nos testes).
        espera_base_s: base da espera exponencial entre tentativas (1 s, 2 s, 4 s...).

    Um ``httpx.AsyncClient`` é criado por chamada: o pipeline corre tanto no *event loop*
    do Uvicorn como em *threads* do watcher (cada uma com o seu loop), e um cliente
    partilhado entre loops não é seguro. O custo é desprezável face à inferência.
    """

    def __init__(
        self,
        settings: Settings,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        espera_base_s: float = 1.0,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._espera_base_s = max(0.0, espera_base_s)

    @property
    def modelo(self) -> str:
        return self._settings.ollama_model

    @property
    def base_url(self) -> str:
        return self._settings.ollama_base_url

    def _cliente(self, timeout_s: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_s, connect=min(_TIMEOUT_CONEXAO_S, timeout_s)),
            transport=self._transport,
        )

    # ------------------------------------------------------------------ #
    # Extração
    # ------------------------------------------------------------------ #
    async def extrair(self, documento: DocumentoProcessado) -> LaudoExtractionSchema:
        """Envia as páginas ao modelo e devolve o laudo validado no esquema interno.

        Raises:
            ExtratorIndisponivelError: Ollama inacessível ou modelo não instalado (HTTP 503).
            ExtracaoError: timeout, erro do modelo ou JSON irrecuperável (HTTP 502).
        """
        if not documento.imagens:
            raise ExtracaoError("Nenhuma imagem para enviar ao modelo de visão.")

        base: List[Dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT, "images": documento.imagens_base64()},
        ]
        mensagens = base
        tentativas = 1 + self._settings.ollama_max_retries

        async with self._cliente(self._settings.ollama_timeout_s) as cliente:
            for tentativa in range(1, tentativas + 1):
                try:
                    conteudo = await self._chat(cliente, mensagens)
                except _FalhaTransitoria as falha:
                    if tentativa >= tentativas:
                        raise falha.erro from falha
                    espera = self._espera_base_s * 2 ** (tentativa - 1)
                    logger.warning(
                        "Ollama: %s Nova tentativa %d/%d em %.0f s.",
                        falha.erro.mensagem, tentativa + 1, tentativas, espera,
                    )
                    await asyncio.sleep(espera)
                    continue

                try:
                    laudo = VlmLaudo.model_validate(limpar_json(conteudo)).para_extracao()
                except (ValueError, ValidationError) as exc:
                    motivo = exc.errors(include_url=False)[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                    if tentativa >= tentativas:
                        raise ExtracaoError(
                            "O modelo de visão não devolveu um JSON utilizável.",
                            {"motivo": motivo, "resposta_inicio": conteudo[:300], "modelo": self.modelo},
                        ) from exc
                    logger.warning(
                        "Resposta do modelo inválida (%s); pedindo correção (%d/%d).",
                        motivo, tentativa + 1, tentativas,
                    )
                    mensagens = base + [
                        {"role": "assistant", "content": conteudo[:_LIMITE_ECO_RESPOSTA]},
                        {"role": "user", "content": PROMPT_CORRECAO.format(motivo=motivo)},
                    ]
                    continue
                return laudo

        raise ExtracaoError("O modelo de visão não devolveu resposta.")  # pragma: no cover

    async def _chat(self, cliente: httpx.AsyncClient, mensagens: List[Dict[str, Any]]) -> str:
        """Executa um ``POST /api/chat`` e devolve ``message.content``.

        Raises:
            _FalhaTransitoria: ligação recusada, erro de rede ou HTTP 408/429/5xx.
            ExtratorIndisponivelError: modelo não instalado (HTTP 404).
            ExtracaoError: timeout, pedido rejeitado ou resposta truncada.
        """
        payload: Dict[str, Any] = {
            "model": self.modelo,
            "messages": mensagens,
            "stream": False,
            "format": "json",
            "options": {
                "temperature": 0.0,
                "num_ctx": self._settings.ollama_num_ctx,
                "num_predict": self._settings.ollama_num_predict,
            },
        }
        inicio = time.perf_counter()
        try:
            resposta = await cliente.post("/api/chat", json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise _FalhaTransitoria(
                ExtratorIndisponivelError(
                    f"Servidor Ollama inacessível em {self.base_url}. Verifique se está em execução "
                    "('ollama serve') e se OLLAMA_BASE_URL está correto.",
                    {"base_url": self.base_url, "erro": str(exc) or type(exc).__name__},
                )
            ) from exc
        except httpx.TimeoutException as exc:
            raise ExtracaoError(
                f"O modelo {self.modelo} excedeu {self._settings.ollama_timeout_s:.0f} s sem concluir a leitura. "
                "Aumente OLLAMA_TIMEOUT_SECONDS, reduza MAX_IMAGE_DIMENSION ou use um modelo menor/GPU.",
                {"timeout_s": self._settings.ollama_timeout_s, "modelo": self.modelo},
            ) from exc
        except httpx.TransportError as exc:
            raise _FalhaTransitoria(
                ExtracaoError(
                    f"Erro de comunicação com o Ollama: {exc or type(exc).__name__}",
                    {"base_url": self.base_url},
                )
            ) from exc

        duracao = time.perf_counter() - inicio
        if resposta.status_code != 200:
            self._tratar_status(resposta)

        try:
            corpo = resposta.json()
            conteudo = corpo["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise _FalhaTransitoria(
                ExtracaoError("Resposta do Ollama sem o campo 'message.content'.", {"corpo": resposta.text[:300]})
            ) from exc
        if not isinstance(conteudo, str):
            raise _FalhaTransitoria(ExtracaoError("Resposta do Ollama com conteúdo não textual."))

        logger.info(
            "Ollama %s respondeu em %.1f s (tokens de entrada: %s, gerados: %s, fim: %s).",
            self.modelo, duracao, corpo.get("prompt_eval_count"), corpo.get("eval_count"), corpo.get("done_reason"),
        )
        if corpo.get("done_reason") == "length":
            raise ExtracaoError(
                "A resposta do modelo foi truncada pelo limite de tokens. "
                "Aumente OLLAMA_NUM_PREDICT e OLLAMA_NUM_CTX.",
                {"num_predict": self._settings.ollama_num_predict, "num_ctx": self._settings.ollama_num_ctx},
            )
        return conteudo

    def _tratar_status(self, resposta: httpx.Response) -> None:
        """Converte respostas HTTP não-200 do Ollama em erros de domínio (sempre levanta)."""
        status = resposta.status_code
        try:
            detalhe = str(resposta.json().get("error", ""))
        except (ValueError, AttributeError):
            detalhe = resposta.text[:300]
        info = {"http_status_upstream": status, "erro_ollama": detalhe, "modelo": self.modelo}

        if status == 404:
            raise ExtratorIndisponivelError(
                f"O modelo '{self.modelo}' não está instalado no Ollama. Execute: ollama pull {self.modelo}",
                info,
            )
        if status in _CODIGOS_TRANSITORIOS:
            raise _FalhaTransitoria(
                ExtracaoError(f"O Ollama respondeu HTTP {status}: {detalhe or 'erro interno'}", info)
            )
        raise ExtracaoError(f"O Ollama rejeitou o pedido (HTTP {status}): {detalhe}", info)

    # ------------------------------------------------------------------ #
    # Diagnóstico
    # ------------------------------------------------------------------ #
    async def verificar_saude(self, timeout_s: float = 5.0) -> SaudeOllama:
        """Consulta ``GET /api/tags`` e verifica se o modelo configurado foi descarregado.

        Nunca levanta exceção: falhas são reportadas no :class:`SaudeOllama` devolvido.
        """
        inicio = time.perf_counter()
        try:
            async with self._cliente(timeout_s) as cliente:
                resposta = await cliente.get("/api/tags")
            resposta.raise_for_status()
            modelos = resposta.json().get("models") or []
            nomes = tuple(
                str(m.get("name") or m.get("model"))
                for m in modelos
                if isinstance(m, dict) and (m.get("name") or m.get("model"))
            )
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            return SaudeOllama(
                online=False,
                base_url=self.base_url,
                modelo=self.modelo,
                modelo_disponivel=False,
                mensagem=f"Ollama inacessível em {self.base_url}: {exc or type(exc).__name__}",
            )

        latencia = round((time.perf_counter() - inicio) * 1000.0, 1)
        disponivel = any(_mesmo_modelo(nome, self.modelo) for nome in nomes)
        mensagem = (
            f"Ollama ativo e modelo '{self.modelo}' disponível."
            if disponivel
            else f"Ollama ativo, mas o modelo '{self.modelo}' não está instalado. Execute: ollama pull {self.modelo}"
        )
        return SaudeOllama(
            online=True,
            base_url=self.base_url,
            modelo=self.modelo,
            modelo_disponivel=disponivel,
            modelos_instalados=nomes,
            latencia_ms=latencia,
            mensagem=mensagem,
        )
