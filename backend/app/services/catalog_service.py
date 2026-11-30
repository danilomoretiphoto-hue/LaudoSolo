"""Catálogo extensível de princípios ativos e produtos comerciais equivalentes.

A prescrição agronómica é sempre expressa em *princípio ativo*; este serviço faz a
ponte para produtos registados no mercado brasileiro. Para estender o catálogo basta
chamar :meth:`CatalogService.registrar` com um novo :class:`PrincipioAtivo`.
"""

from __future__ import annotations

import threading
import unicodedata
from typing import Dict, List, Optional

from app.exceptions import LaudoSoloError
from app.schemas.api_response_schema import PrincipioAtivo, ProdutoComercial

CALCARIO_DOLOMITICO = "calcario_dolomitico"
CALCARIO_CALCITICO = "calcario_calcitico"
GESSO_AGRICOLA = "gesso_agricola"
SUPERFOSFATO_SIMPLES = "superfosfato_simples"
SUPERFOSFATO_TRIPLO = "superfosfato_triplo"
CLORETO_POTASSIO = "cloreto_de_potassio"
SULFATO_POTASSIO = "sulfato_de_potassio"


class CatalogoError(LaudoSoloError):
    codigo = "CATALOGO_INVALIDO"
    http_status = 500
    arquivar_em_erros = False


def _normalizar_busca(texto: str) -> str:
    sem_acentos = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return sem_acentos.lower().strip()


def _catalogo_padrao() -> List[PrincipioAtivo]:
    return [
        PrincipioAtivo(
            id=CALCARIO_DOLOMITICO,
            nome="Calcário Dolomítico",
            nome_quimico="Carbonato de Cálcio e Magnésio",
            formula="CaCO₃·MgCO₃",
            categoria="Corretivo de acidez",
            especificacao_tecnica="PRNT ≥ 85% e MgO > 12%",
            teores={"PRNT": "≥ 85%", "MgO": "> 12%"},
            indicacao="Corrige a acidez e fornece Mg; indicado quando o Mg do solo é baixo ou a relação Ca/Mg é alta.",
            produtos=[
                ProdutoComercial(nome="Calcário Calcifértil", fabricante="Votorantim"),
                ProdutoComercial(nome="Supercal Dolomítico", fabricante="Caltec"),
                ProdutoComercial(nome="Calcário Itaú Dolomítico", fabricante="Itaú"),
            ],
        ),
        PrincipioAtivo(
            id=CALCARIO_CALCITICO,
            nome="Calcário Calcítico",
            nome_quimico="Carbonato de Cálcio",
            formula="CaCO₃",
            categoria="Corretivo de acidez",
            especificacao_tecnica="PRNT ≥ 85% e MgO < 5%",
            teores={"PRNT": "≥ 85%", "MgO": "< 5%"},
            indicacao="Adequado quando o Mg já está elevado e a relação Ca/Mg é baixa.",
            produtos=[
                ProdutoComercial(nome="Calcítico Votoran", fabricante="Votorantim"),
                ProdutoComercial(nome="Calcário Calcítico Facirolli", fabricante="Facirolli"),
            ],
        ),
        PrincipioAtivo(
            id=GESSO_AGRICOLA,
            nome="Gesso Agrícola / Fosfogesso",
            nome_quimico="Sulfato de Cálcio Di-hidratado",
            formula="CaSO₄·2H₂O",
            categoria="Condicionador de subsuperfície",
            especificacao_tecnica="16–18% S e 20–22% Ca",
            teores={"S": "16–18%", "Ca": "20–22%"},
            indicacao="Aprofunda o sistema radicular: fornece Ca e S em profundidade e reduz o Al³⁺ tóxico.",
            produtos=[
                ProdutoComercial(nome="Fosfogesso Mosaic", fabricante="Mosaic"),
                ProdutoComercial(nome="YaraGesso", fabricante="Yara"),
                ProdutoComercial(nome="Gesso Agrícola Petrobras", fabricante="Petrobras"),
            ],
        ),
        PrincipioAtivo(
            id=SUPERFOSFATO_SIMPLES,
            nome="Superfosfato Simples (SSP)",
            nome_quimico="Fosfato monocálcico + sulfato de cálcio",
            formula="Ca(H₂PO₄)₂·H₂O + CaSO₄",
            categoria="Fertilizante fosfatado",
            especificacao_tecnica="18–20% P₂O₅, 16% Ca e 8–10% S",
            teores={"P₂O₅": "18–20%", "Ca": "16%", "S": "8–10%"},
            indicacao="Prioritário em solos arenosos com carência de enxofre.",
            nutriente_referencia="P₂O₅",
            teor_referencia_percent=19.0,
            produtos=[
                ProdutoComercial(nome="Superfosfato Simples Gr", fabricante="Mosaic"),
                ProdutoComercial(nome="Cibra SSP", fabricante="Cibra"),
                ProdutoComercial(nome="SSP Fertilizantes", fabricante="EuroChem"),
            ],
        ),
        PrincipioAtivo(
            id=SUPERFOSFATO_TRIPLO,
            nome="Superfosfato Triplo (TSP)",
            nome_quimico="Fosfato monocálcico",
            formula="Ca(H₂PO₄)₂·H₂O",
            categoria="Fertilizante fosfatado",
            especificacao_tecnica="41–46% P₂O₅ e 10–12% Ca (sem aporte de S)",
            teores={"P₂O₅": "41–46%", "Ca": "10–12%"},
            indicacao="Fósforo concentrado, sem aporte de enxofre; reduz o custo de frete por kg de P₂O₅.",
            nutriente_referencia="P₂O₅",
            teor_referencia_percent=43.5,
            produtos=[
                ProdutoComercial(nome="TSP Granulado", fabricante="Mosaic"),
                ProdutoComercial(nome="YaraBela TSP", fabricante="Yara"),
            ],
        ),
        PrincipioAtivo(
            id=CLORETO_POTASSIO,
            nome="Cloreto de Potássio (KCl)",
            nome_quimico="Cloreto de Potássio",
            formula="KCl",
            categoria="Fertilizante potássico",
            especificacao_tecnica="60% K₂O",
            teores={"K₂O": "60%"},
            indicacao="Fonte potássica padrão e de menor custo; atenção a culturas sensíveis ao cloro.",
            nutriente_referencia="K₂O",
            teor_referencia_percent=60.0,
            produtos=[
                ProdutoComercial(nome="KCl 60% Mosaic", fabricante="Mosaic"),
                ProdutoComercial(nome="YaraTera KCl", fabricante="Yara"),
                ProdutoComercial(nome="Cloreto de Potássio Cibra", fabricante="Cibra"),
            ],
        ),
        PrincipioAtivo(
            id=SULFATO_POTASSIO,
            nome="Sulfato de Potássio (SOP)",
            nome_quimico="Sulfato de Potássio",
            formula="K₂SO₄",
            categoria="Fertilizante potássico",
            especificacao_tecnica="50% K₂O e 17% S (isento de cloro)",
            teores={"K₂O": "50%", "S": "17%"},
            indicacao="Isento de cloro para culturas sensíveis à salinidade; fornece S simultaneamente.",
            nutriente_referencia="K₂O",
            teor_referencia_percent=50.0,
            produtos=[
                ProdutoComercial(nome="YaraLiva SOP", fabricante="Yara"),
                ProdutoComercial(nome="SoluPotasse", fabricante="Tessenderlo Kerley"),
            ],
        ),
    ]


class CatalogService:
    """Repositório em memória de princípios ativos indexado por identificador."""

    def __init__(self, principios: Optional[List[PrincipioAtivo]] = None) -> None:
        self._lock = threading.RLock()
        self._itens: Dict[str, PrincipioAtivo] = {}
        for principio in principios if principios is not None else _catalogo_padrao():
            self.registrar(principio)

    def registrar(self, principio: PrincipioAtivo, substituir: bool = False) -> None:
        """Adiciona (ou substitui) um princípio ativo no catálogo."""
        with self._lock:
            if principio.id in self._itens and not substituir:
                raise CatalogoError(f"Princípio ativo já registado: {principio.id}")
            self._itens[principio.id] = principio

    def obter(self, principio_id: str) -> PrincipioAtivo:
        with self._lock:
            try:
                return self._itens[principio_id]
            except KeyError as exc:
                raise CatalogoError(f"Princípio ativo desconhecido: {principio_id}") from exc

    def listar(self) -> List[PrincipioAtivo]:
        with self._lock:
            return list(self._itens.values())

    def equivalentes(self, principio_id: str) -> List[ProdutoComercial]:
        """Produtos comerciais equivalentes a um princípio ativo."""
        return list(self.obter(principio_id).produtos)

    def buscar(self, termo: str) -> List[PrincipioAtivo]:
        """Busca textual (sem acentos) por nome, fórmula, categoria ou produto."""
        alvo = _normalizar_busca(termo)
        if not alvo:
            return []
        encontrados: List[PrincipioAtivo] = []
        with self._lock:
            for principio in self._itens.values():
                campos = [principio.nome, principio.nome_quimico, principio.formula or "", principio.categoria]
                campos += [p.nome for p in principio.produtos]
                if any(alvo in _normalizar_busca(campo) for campo in campos):
                    encontrados.append(principio)
        return encontrados
