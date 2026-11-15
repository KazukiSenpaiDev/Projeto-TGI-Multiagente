import threading
from contextlib import contextmanager

from services.fluxo_service import executar_refinamento
from services.historico_service import PADRAO_ID


class RefinamentoEmAndamentoError(Exception):
    """Já existe um refinamento em andamento para este projeto."""


# Projetos com refinamento em andamento. Vale apenas para este processo
# da API: reiniciar a API libera todos os bloqueios.
_trava = threading.Lock()
_em_andamento = set()


@contextmanager
def _reservar_projeto(projeto_id: str):
    """Impede dois refinamentos simultâneos do mesmo projeto."""
    with _trava:
        if projeto_id in _em_andamento:
            raise RefinamentoEmAndamentoError(
                "Já existe um refinamento em andamento para este projeto. "
                "Aguarde a conclusão antes de solicitar outro."
            )

        _em_andamento.add(projeto_id)

    try:
        yield

    finally:
        with _trava:
            _em_andamento.discard(projeto_id)


def refinar_projeto(
    projeto_id: str,
    numero_versao: int = None,
    instrucoes: str = None,
) -> dict:
    """Gera, analisa e audita uma nova versão de um projeto existente.

    As etapas do fluxo estão em services/fluxo_service.py (LangGraph).
    Aqui ficam a validação do identificador e o bloqueio de refinamentos
    simultâneos.

    Levanta:
      ValueError                   - identificador inválido.
      FileNotFoundError            - projeto inexistente.
      ProjetoInvalidoError         - versão inexistente ou sem resultado completo.
      RefinamentoEmAndamentoError  - outro refinamento do projeto em andamento.
      RuntimeError                 - falha do Claude, da análise ou da auditoria.
      OSError                      - falha ao gravar a nova versão.
    """
    if not isinstance(projeto_id, str) or not PADRAO_ID.match(projeto_id):
        raise ValueError("Identificador de projeto inválido.")

    with _reservar_projeto(projeto_id):
        return executar_refinamento(projeto_id, numero_versao, instrucoes)