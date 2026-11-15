from dotenv import load_dotenv

load_dotenv()

from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from services.fluxo_service import executar_geracao
from services.historico_service import (
    ProjetoInvalidoError,
    carregar_projeto,
    listar_projetos,
    registrar_decisao
)
from services.refinamento_service import (
    RefinamentoEmAndamentoError,
    refinar_projeto
)

app = FastAPI()


class PromptRequest(BaseModel):
    prompt: str = Field(min_length=1)


class DecisaoRequest(BaseModel):
    # Sem valor padrão: o campo é obrigatório, e "null" remove a decisão.
    decisao: Literal["aceito", "refinamento"] | None
    versao: int | None = None


class RefinamentoRequest(BaseModel):
    versao: int | None = None
    instrucoes: str | None = Field(default=None, max_length=4000)



@app.post("/gerar")
def gerar_projeto(dados: PromptRequest):
    # As etapas (gerar, salvar, analisar, normalizar, auditar e gravar)
    # estão em services/fluxo_service.py. Aqui ficam apenas a validação
    # da entrada e a tradução dos erros em códigos HTTP.
    try:
        return executar_geracao(dados.prompt)

    except RuntimeError as erro:
        raise HTTPException(
            status_code=502,
            detail=str(erro)
        ) from erro

    except ValueError as erro:
        raise HTTPException(
            status_code=502,
            detail=str(erro)
        ) from erro

    except OSError as erro:
        raise HTTPException(
            status_code=500,
            detail="Não foi possível salvar os arquivos do projeto."
        ) from erro


@app.get("/projetos")
def listar_historico():
    return {"projetos": listar_projetos()}


@app.get("/projetos/{projeto_id}")
def obter_projeto_historico(projeto_id: str, versao: int | None = None):
    try:
        return carregar_projeto(projeto_id, versao)

    except FileNotFoundError as erro:
        raise HTTPException(
            status_code=404,
            detail="Projeto não encontrado."
        ) from erro

    # ProjetoInvalidoError herda de ValueError, por isso vem primeiro.
    except ProjetoInvalidoError as erro:
        raise HTTPException(
            status_code=422,
            detail=str(erro)
        ) from erro

    except ValueError as erro:
        raise HTTPException(
            status_code=400,
            detail="Identificador de projeto inválido."
        ) from erro

    except OSError as erro:
        raise HTTPException(
            status_code=500,
            detail="Não foi possível ler o histórico."
        ) from erro


@app.put("/projetos/{projeto_id}/decisao")
def registrar_decisao_projeto(projeto_id: str, dados: DecisaoRequest):
    try:
        return registrar_decisao(projeto_id, dados.decisao, dados.versao)

    except FileNotFoundError as erro:
        raise HTTPException(
            status_code=404,
            detail="Projeto não encontrado."
        ) from erro

    # ProjetoInvalidoError herda de ValueError, por isso vem primeiro.
    except ProjetoInvalidoError as erro:
        raise HTTPException(
            status_code=422,
            detail=str(erro)
        ) from erro

    except ValueError as erro:
        raise HTTPException(
            status_code=400,
            detail=str(erro)
        ) from erro

    except OSError as erro:
        raise HTTPException(
            status_code=500,
            detail="Não foi possível gravar a decisão."
        ) from erro


@app.post("/projetos/{projeto_id}/refinar")
def refinar_projeto_historico(projeto_id: str, dados: RefinamentoRequest):
    # A ordem dos "except" importa:
    #   FileNotFoundError é um tipo de OSError;
    #   ProjetoInvalidoError é um tipo de ValueError;
    #   RuntimeError (falhas do Claude, da análise e da auditoria)
    #   precisa vir antes do ValueError genérico (identificador inválido).
    try:
        return refinar_projeto(projeto_id, dados.versao, dados.instrucoes)

    except FileNotFoundError as erro:
        raise HTTPException(
            status_code=404,
            detail="Projeto não encontrado."
        ) from erro

    except RefinamentoEmAndamentoError as erro:
        raise HTTPException(
            status_code=409,
            detail=str(erro)
        ) from erro

    except ProjetoInvalidoError as erro:
        raise HTTPException(
            status_code=422,
            detail=str(erro)
        ) from erro

    except RuntimeError as erro:
        raise HTTPException(
            status_code=502,
            detail=str(erro)
        ) from erro

    except ValueError as erro:
        raise HTTPException(
            status_code=400,
            detail="Identificador de projeto inválido."
        ) from erro

    except OSError as erro:
        raise HTTPException(
            status_code=500,
            detail="Não foi possível gravar a nova versão do projeto."
        ) from erro