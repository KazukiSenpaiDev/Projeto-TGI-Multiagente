"""Fluxo de geração e refinamento orquestrado com LangGraph.

Cada etapa é um nó que chama uma função já existente dos outros
serviços. O estado compartilhado guarda apenas tipos simples (texto,
número, lista e dicionário). As exceções não são traduzidas aqui: elas
chegam intactas a quem chamou o grafo, que as converte em códigos HTTP.
"""
import logging
from contextlib import contextmanager
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from services.analysis_service import analisar_projeto
from services.claude_service import gerar_codigo, refinar_codigo
from services.historico_service import ProjetoInvalidoError, carregar_projeto
from services.normalization_service import normalizar_resultados_projeto
from services.openai_service import auditar_projeto
from services.project_storage import (
    PASTA_PROJETOS,
    _montar_resultados_para_historico,
    _remover_caminhos_locais,
    gravar_resultado,
    obter_pasta_arquivos,
    salvar_nova_versao,
    salvar_projeto,
)


logger = logging.getLogger(__name__)


class EstadoFluxo(TypedDict):
    """Ficha compartilhada entre as etapas de uma execução."""

    modo: str                           # "gerar" ou "refinar"
    prompt: str | None
    projeto_id: str | None
    numero_versao_origem: int | None    # refinamento; vazio = versão padrão
    instrucoes: str | None
    numero_origem: int | None
    arquivos_origem: list | None
    diagnostico_origem: dict | None
    projeto_gerado: dict | None
    numero_versao: int | None
    resultados_brutos: object
    resultados_analise: dict | None
    diagnostico: dict | None
    historico_salvo: bool | None
    projeto_carregado: dict | None      # refinamento, relido do histórico
    resposta: dict | None


def _pasta_projeto(estado):
    return PASTA_PROJETOS / estado["projeto_id"]


@contextmanager
def _falha_depois_de_salvar(numero_versao):
    """Trata falhas de análise e auditoria, depois que a versão já foi salva.

    A versão permanece no disco como incompleta e a anterior continua
    utilizável. Vale para a geração e para o refinamento.
    """
    try:
        yield

    except (RuntimeError, ValueError) as erro:
        logger.exception("Falha na análise ou na auditoria.")

        raise RuntimeError(
            f"A versão {numero_versao} foi gerada e salva, mas a análise "
            f"ou a auditoria não foi concluída: {erro}"
        ) from erro

    except OSError as erro:
        logger.exception("Falha na análise ou na auditoria.")

        raise RuntimeError(
            f"A versão {numero_versao} foi gerada e salva, mas a análise "
            "ou a auditoria não foi concluída."
        ) from erro


# ------------------------------------------------------------
# Nós: geração
# ------------------------------------------------------------

def _no_gerar(estado):
    return {"projeto_gerado": gerar_codigo(estado["prompt"])}


def _no_salvar_projeto(estado):
    pasta = salvar_projeto(estado["projeto_gerado"], estado["prompt"])

    return {"projeto_id": pasta.name, "numero_versao": 1}


# ------------------------------------------------------------
# Nós: refinamento
# ------------------------------------------------------------

def _no_preparar_refinamento(estado):
    origem = carregar_projeto(
        estado["projeto_id"],
        estado["numero_versao_origem"],
    )

    if origem.get("estado") != "completa" or not isinstance(
        origem.get("diagnostico"), dict
    ):
        raise ProjetoInvalidoError(
            "A versão escolhida não possui resultado completo: "
            "não é possível refiná-la."
        )

    return {
        "prompt": origem["Prompt_recebido"],
        "numero_origem": origem["numero_versao"],
        "arquivos_origem": origem["codigo_gerado"]["arquivos"],
        "diagnostico_origem": origem["diagnostico"],
    }


def _no_refinar(estado):
    try:
        novo_projeto = refinar_codigo(
            estado["prompt"],
            estado["arquivos_origem"],
            estado["diagnostico_origem"],
            estado["instrucoes"],
        )

    except ValueError as erro:
        raise RuntimeError(str(erro)) from erro

    return {"projeto_gerado": novo_projeto}


def _no_salvar_nova_versao(estado):
    try:
        numero = salvar_nova_versao(
            _pasta_projeto(estado),
            estado["projeto_gerado"],
            estado["numero_origem"],
            estado["instrucoes"],
        )

    except ValueError as erro:
        raise RuntimeError(
            f"O Claude retornou arquivos que não puderam ser salvos: {erro}"
        ) from erro

    return {"numero_versao": numero}


# ------------------------------------------------------------
# Nós: trecho comum
# ------------------------------------------------------------

def _no_analisar(estado):
    with _falha_depois_de_salvar(estado["numero_versao"]):
        pasta_arquivos = obter_pasta_arquivos(
            _pasta_projeto(estado),
            estado["numero_versao"],
        )

        return {"resultados_brutos": analisar_projeto(str(pasta_arquivos))}


def _no_normalizar(estado):
    with _falha_depois_de_salvar(estado["numero_versao"]):
        return {
            "resultados_analise": normalizar_resultados_projeto(
                estado["resultados_brutos"]
            )
        }


def _no_auditar(estado):
    with _falha_depois_de_salvar(estado["numero_versao"]):
        return {
            "diagnostico": auditar_projeto(
                estado["projeto_gerado"],
                estado["resultados_analise"],
            )
        }


def _no_gravar(estado):
    """Grava o resultado. Uma falha aqui não descarta a auditoria já paga."""
    try:
        gravar_resultado(
            _pasta_projeto(estado),
            estado["resultados_analise"],
            estado["diagnostico"],
            estado["numero_versao"],
        )

        projeto_carregado = None

        if estado["modo"] == "refinar":
            projeto_carregado = carregar_projeto(
                estado["projeto_id"],
                estado["numero_versao"],
            )

    except (OSError, TypeError, ValueError):
        logger.exception("Não foi possível gravar o resultado no histórico.")

        return {"historico_salvo": False, "projeto_carregado": None}

    return {"historico_salvo": True, "projeto_carregado": projeto_carregado}


# ------------------------------------------------------------
# Nós: resposta
# ------------------------------------------------------------

def _no_resposta_geracao(estado):
    return {
        "resposta": {
            "message": "Projeto gerado e salvo com sucesso!",
            "Prompt_recebido": estado["prompt"],
            "codigo_gerado": estado["projeto_gerado"],
            "projeto_id": estado["projeto_id"],
            "numero_versao": estado["numero_versao"],
            "resultados_analise": estado["resultados_analise"],
            "diagnostico": estado["diagnostico"],
            "historico_salvo": estado["historico_salvo"],
        }
    }


def _no_resposta_refinamento(estado):
    resposta = dict(estado["projeto_carregado"])
    resposta["message"] = "Nova versão gerada e salva com sucesso!"

    return {"resposta": resposta}


def _no_resposta_sem_historico(estado):
    instrucoes = estado["instrucoes"]

    instrucoes_limpas = (
        instrucoes.strip()
        if isinstance(instrucoes, str) and instrucoes.strip()
        else None
    )

    return {
        "resposta": {
            "message": (
                "Nova versão gerada e auditada, mas o resultado "
                "não foi gravado no histórico."
            ),
            "Prompt_recebido": estado["prompt"],
            "codigo_gerado": estado["projeto_gerado"],
            "resultados_analise": _remover_caminhos_locais(
                _montar_resultados_para_historico(
                    estado["resultados_analise"]
                )
            ),
            "diagnostico": estado["diagnostico"],
            "decisao": None,
            "decisao_data_hora": None,
            "projeto_id": estado["projeto_id"],
            "numero_versao": estado["numero_versao"],
            "versao_origem": estado["numero_origem"],
            "instrucoes": instrucoes_limpas,
            "estado": "completa",
            "aviso": (
                "O resultado desta versão não pôde ser gravado no "
                "histórico. Os arquivos foram salvos, mas esta tela não "
                "poderá ser reaberta."
            ),
            "historico_salvo": False,
        }
    }


# ------------------------------------------------------------
# Montagem do grafo
# ------------------------------------------------------------

def _rota_entrada(estado):
    return estado["modo"]


def _rota_resposta(estado):
    if estado["modo"] == "gerar":
        return "resposta_geracao"

    if estado["historico_salvo"]:
        return "resposta_refinamento"

    return "resposta_sem_historico"


def _montar_grafo():
    grafo = StateGraph(EstadoFluxo)

    grafo.add_node("gerar", _no_gerar)
    grafo.add_node("salvar_projeto", _no_salvar_projeto)
    grafo.add_node("preparar_refinamento", _no_preparar_refinamento)
    grafo.add_node("refinar", _no_refinar)
    grafo.add_node("salvar_nova_versao", _no_salvar_nova_versao)
    grafo.add_node("analisar", _no_analisar)
    grafo.add_node("normalizar", _no_normalizar)
    grafo.add_node("auditar", _no_auditar)
    grafo.add_node("gravar", _no_gravar)
    grafo.add_node("resposta_geracao", _no_resposta_geracao)
    grafo.add_node("resposta_refinamento", _no_resposta_refinamento)
    grafo.add_node("resposta_sem_historico", _no_resposta_sem_historico)

    grafo.add_conditional_edges(
        START,
        _rota_entrada,
        {"gerar": "gerar", "refinar": "preparar_refinamento"},
    )

    grafo.add_edge("gerar", "salvar_projeto")
    grafo.add_edge("salvar_projeto", "analisar")

    grafo.add_edge("preparar_refinamento", "refinar")
    grafo.add_edge("refinar", "salvar_nova_versao")
    grafo.add_edge("salvar_nova_versao", "analisar")

    grafo.add_edge("analisar", "normalizar")
    grafo.add_edge("normalizar", "auditar")
    grafo.add_edge("auditar", "gravar")

    grafo.add_conditional_edges(
        "gravar",
        _rota_resposta,
        {
            "resposta_geracao": "resposta_geracao",
            "resposta_refinamento": "resposta_refinamento",
            "resposta_sem_historico": "resposta_sem_historico",
        },
    )

    grafo.add_edge("resposta_geracao", END)
    grafo.add_edge("resposta_refinamento", END)
    grafo.add_edge("resposta_sem_historico", END)

    return grafo.compile()


_GRAFO = _montar_grafo()


def _estado_inicial(**campos) -> dict:
    estado = {nome: None for nome in EstadoFluxo.__annotations__}
    estado.update(campos)

    return estado


def executar_geracao(prompt: str) -> dict:
    """Executa o fluxo de geração e devolve a resposta da rota /gerar."""
    estado = _GRAFO.invoke(_estado_inicial(modo="gerar", prompt=prompt))

    return estado["resposta"]


def executar_refinamento(
    projeto_id: str,
    numero_versao: int = None,
    instrucoes: str = None,
) -> dict:
    """Executa o fluxo de refinamento e devolve a resposta da rota /refinar."""
    estado = _GRAFO.invoke(
        _estado_inicial(
            modo="refinar",
            projeto_id=projeto_id,
            numero_versao_origem=numero_versao,
            instrucoes=instrucoes,
        )
    )

    return estado["resposta"]