"""Hierarquia de exceções de domínio, mapeadas para respostas JSON estruturadas."""

from __future__ import annotations

from typing import Any, Dict, Optional


class LaudoSoloError(Exception):
    """Erro base da aplicação. Cada subclasse define código e status HTTP."""

    codigo: str = "ERRO_INTERNO"
    http_status: int = 500
    # Se True, o ficheiro de origem é arquivado em storage/erros/ com log.
    arquivar_em_erros: bool = True

    def __init__(self, mensagem: str, detalhes: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(mensagem)
        self.mensagem: str = mensagem
        self.detalhes: Dict[str, Any] = detalhes or {}


# Alias para retrocompatibilidade
AgroSoilError = LaudoSoloError


class ArquivoInvalidoError(LaudoSoloError):
    codigo = "ARQUIVO_INVALIDO"
    http_status = 415


class ArquivoCorrompidoError(LaudoSoloError):
    codigo = "ARQUIVO_CORROMPIDO"
    http_status = 422


class ArquivoGrandeDemaisError(LaudoSoloError):
    codigo = "ARQUIVO_MUITO_GRANDE"
    http_status = 413
    arquivar_em_erros = False


class ParametrosInvalidosError(LaudoSoloError):
    codigo = "PARAMETROS_INVALIDOS"
    http_status = 422
    arquivar_em_erros = False


class ConfiguracaoError(LaudoSoloError):
    codigo = "CONFIGURACAO_AUSENTE"
    http_status = 503
    arquivar_em_erros = False


class ExtracaoError(LaudoSoloError):
    codigo = "FALHA_NA_EXTRACAO"
    http_status = 502


class ExtratorIndisponivelError(LaudoSoloError):
    """Servidor Ollama inacessível ou modelo de visão não instalado."""

    codigo = "EXTRATOR_INDISPONIVEL"
    http_status = 503
    arquivar_em_erros = False


class DocumentoIgnoradoError(LaudoSoloError):
    codigo = "DOCUMENTO_NAO_AGRONOMICO"
    http_status = 422
    arquivar_em_erros = False


class LaudoNaoEncontradoError(LaudoSoloError):
    codigo = "LAUDO_NAO_ENCONTRADO"
    http_status = 404
    arquivar_em_erros = False


class ErroInternoError(LaudoSoloError):
    codigo = "ERRO_INTERNO"
    http_status = 500
