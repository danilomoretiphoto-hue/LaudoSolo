"""Integração com Google GenAI (Gemini Vision) para extração estruturada de laudos."""

from __future__ import annotations

import logging
import time
from typing import Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError

from app.config import Settings
from app.exceptions import ConfiguracaoError, ExtracaoError
from app.schemas.extraction_schema import LaudoExtractionSchema

logger = logging.getLogger(__name__)

_CODIGOS_TRANSITORIOS = {408, 429, 500, 502, 503, 504}

SYSTEM_INSTRUCTION = """\
Você é um engenheiro agrônomo sênior e um leitor OCR especialista em laudos brasileiros de análise de solo.
Sua tarefa é CLASSIFICAR o documento e EXTRAIR os dados exatamente como impressos, sem inventar valores.

REGRAS DE CLASSIFICAÇÃO (classificacao_documento):
- laudo_analitico_solo: documento de laboratório agrícola (ex.: Coopercitrus, TechSolo, Plante Certo, Nativa, IAC, Embrapa)
  com metadados da propriedade e tabela de nutrientes (química de rotina, micronutrientes ou granulometria), em amostra
  individual ou em matriz multitalhão (linhas = talhões; colunas = P, K, Ca, Mg, pH, H+Al, V%, etc.).
- certificado_institucional: certificados de qualidade/proficiência SEM amostras de campo
  (ex.: "Certificado de Excelência PAQLF / Embrapa Solos").
- ensaio_geoquimico: ensaios geoquímicos ou mineiros (ex.: digestão com água régia, ICP-OES, mineralogia para CPRM).
- outro_nao_agronomico: qualquer outro documento.
Se NÃO for laudo_analitico_solo, devolva "amostras" como lista vazia.

REGRAS DE EXTRAÇÃO:
1. Gere UMA entrada em "amostras" por talhão E por camada de profundidade (ex.: talhão 104 em 0-20 e 20-40 cm = 2 entradas).
2. Copie os números exatamente como impressos. NÃO converta unidades e NÃO recalcule SB, CTC, V% ou m%.
3. Use ponto decimal em JSON (1,5 → 1.5). Valores ausentes, ilegíveis ou "-" devem ser null. Em "<0,5" use 0.5.
4. "unidades": identifique a unidade pelo cabeçalho de CADA coluna. cmolc/dm3 equivale a meq/100cm3 e a cmol(+)/dm3;
   mmolc/dm3 equivale a meq/L e a mmol(+)/dm3. K em "mg/dm3" ou "ppm" deve ser mg/dm3 (ppm). Se a unidade
   realmente não estiver indicada, use "desconhecida" (não adivinhe).
5. M.O.: se vier em "g/dm3" ou "g/kg" use essas unidades; "dag/kg" e "%" são unidades distintas.
6. "metodo_fosforo": resina (resina trocadora de íons, padrão IAC/SP), mehlich1 (Mehlich-1, "duplo ácido", Cerrado/Embrapa),
   bray_olsen (Bray-1 ou Olsen). Se o método não for declarado, use "desconhecido". NUNCA presuma.
7. Profundidade: preencha "profundidade_rotulo" como impresso e os campos numéricos inicial/final em cm quando possível.
8. pH: separe pH em CaCl2 (ph_cacl2) de pH em água (ph_agua). S = enxofre (S-SO4) é micronutriente, não é soma de bases:
   a soma de bases (SB, "S" em tabelas de complexo de troca ou "SB") vai em soma_bases.
9. Se não houver identificação de talhão, use o código da amostra ou "Amostra 1", "Amostra 2", ...
10. Em "observacoes_leitura" registre problemas (campos ilegíveis, foto cortada, rotação, reflexo).
Responda apenas com o JSON do esquema solicitado.
"""

USER_PROMPT = (
    "Classifique este documento e extraia todos os talhões, camadas, metadados, unidades "
    "e o método de extração do fósforo conforme as regras do sistema."
)


class ExtractionService:
    """Chama o Gemini com saída estruturada (``response_schema=LaudoExtractionSchema``)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Optional[genai.Client] = None

    @property
    def configurado(self) -> bool:
        return bool(self._settings.gemini_api_key)

    def _obter_cliente(self) -> genai.Client:
        if not self.configurado:
            raise ConfiguracaoError(
                "Chave da API Gemini ausente. Defina GEMINI_API_KEY no ambiente ou no ficheiro .env."
            )
        if self._client is None:
            self._client = genai.Client(
                api_key=self._settings.gemini_api_key,
                http_options=types.HttpOptions(timeout=self._settings.gemini_timeout_s * 1000),
            )
        return self._client

    def extrair(self, dados: bytes, mime_type: str) -> LaudoExtractionSchema:
        """Extrai e valida um laudo a partir de bytes de imagem ou PDF."""
        cliente = self._obter_cliente()
        conteudo = [types.Part.from_bytes(data=dados, mime_type=mime_type), USER_PROMPT]
        configuracao = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=LaudoExtractionSchema,
            temperature=0.0,
        )

        resposta = None
        maximo = self._settings.llm_max_retries
        for tentativa in range(1, maximo + 1):
            try:
                resposta = cliente.models.generate_content(
                    model=self._settings.gemini_model,
                    contents=conteudo,
                    config=configuracao,
                )
                break
            except genai_errors.APIError as exc:
                codigo = getattr(exc, "code", None)
                if codigo in _CODIGOS_TRANSITORIOS and tentativa < maximo:
                    espera = 2.0**tentativa
                    logger.warning(
                        "Gemini indisponível (HTTP %s); nova tentativa %d/%d em %.0fs.",
                        codigo, tentativa, maximo, espera,
                    )
                    time.sleep(espera)
                    continue
                raise ExtracaoError(
                    f"Falha na API Gemini (HTTP {codigo}): {getattr(exc, 'message', None) or exc}",
                    {"http_status_upstream": codigo},
                ) from exc
            except Exception as exc:  # noqa: BLE001 — rede/timeout/SDK
                if tentativa < maximo:
                    espera = 2.0**tentativa
                    logger.warning("Erro ao chamar Gemini (%s); nova tentativa em %.0fs.", exc, espera)
                    time.sleep(espera)
                    continue
                raise ExtracaoError(f"Erro ao comunicar com o Gemini: {exc}") from exc

        if resposta is None:
            raise ExtracaoError("O Gemini não devolveu resposta.")
        return self._interpretar_resposta(resposta)

    @staticmethod
    def _interpretar_resposta(resposta: types.GenerateContentResponse) -> LaudoExtractionSchema:
        analisado = getattr(resposta, "parsed", None)
        if isinstance(analisado, LaudoExtractionSchema):
            return analisado

        try:
            texto = resposta.text
        except Exception as exc:  # noqa: BLE001 — resposta bloqueada/sem candidatos
            raise ExtracaoError(f"Resposta do Gemini sem conteúdo utilizável: {exc}") from exc
        if not texto or not texto.strip():
            feedback = getattr(resposta, "prompt_feedback", None)
            raise ExtracaoError(
                "O Gemini devolveu uma resposta vazia.",
                {"prompt_feedback": str(feedback) if feedback else None},
            )
        try:
            return LaudoExtractionSchema.model_validate_json(texto)
        except ValidationError as exc:
            raise ExtracaoError(
                "O JSON devolvido pelo Gemini não respeita o esquema esperado.",
                {"erros": exc.errors(include_url=False)[:5]},
            ) from exc
