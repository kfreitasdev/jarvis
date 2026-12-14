"""Ferramenta de delegacao: entrega uma tarefa ao agente do projeto.

Esta e' a UNICA ponte entre a conversa e o motor de tarefas. A lista fechada de
ferramentas do Claude Opus 5.5 continua sem terminal (ver ``docs/SEGURANCA.md``): quem
executa codigo e' o agente, num terminal novo do Orca, e nao a IA da conversa.

A regra dura: **sem projeto confirmado, nada e encaminhado**. A ferramenta
devolve a lista de candidatos para o Jarvis perguntar na conversa; so na segunda
chamada (com o projeto ja escolhido) a tarefa segue.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, ClassVar

from jarvis.projetos.projeto import MSG_COFRE_AUSENTE, ServicoProjetos

if TYPE_CHECKING:
    from jarvis.config import Settings

logger = logging.getLogger(__name__)

# A ferramenta e' longa: o resultado volta inteiro para a IA, que fala ao senhor.
MAX_RESULT_CHARS = 20_000


class ProjetoTools:
    """Acoes de projeto expostas a IA (delegar uma tarefa a um agente)."""

    TOOL_NAMES: ClassVar[tuple[str, ...]] = ("delegar_tarefa", "registrar_projeto")

    def __init__(self, settings: Settings, servico: ServicoProjetos | None = None) -> None:
        """Cria as ferramentas de projeto.

        Args:
            settings: configuracoes do Jarvis (tempo limite do motor).
            servico: servico de projetos; None cria um com o cofre e o motor padrao.
        """
        self._settings = settings
        self._servico = servico or ServicoProjetos()
        self._pendente: dict[str, Any] | None = None

    def delegar_tarefa(self, pedido: str, projeto: str = "") -> str:
        """Entrega uma tarefa a um agente que trabalha no projeto.

        Use quando a tarefa exigir raciocinio longo, encadeamento de ferramentas,
        trabalho em terminal ou o contexto de um projeto em andamento. Para acoes
        simples do seu computador, use as outras ferramentas.

        Args:
            pedido: o que precisa ser feito, com todo o contexto que voce tem.
            projeto: o nome do projeto. Se faltar, a ferramenta devolve os
                candidatos e voce pergunta ao senhor antes de tentar de novo.
        """
        pedido = (pedido or "").strip()
        if not pedido:
            return "Não recebi o pedido da tarefa, senhor."
        if not self._servico.cofre.existe:
            return MSG_COFRE_AUSENTE
        if not projeto:
            return self._pergunta_projeto(pedido)
        orcamento = self._servico.resolve(pedido, projeto=projeto)
        if orcamento is None:
            return self._pergunta_projeto(pedido)
        resultado = self._servico.executa(orcamento)
        if not resultado.ok:
            return resultado.fala
        partes = [resultado.fala]
        if resultado.registrado:
            partes.append(f"(Registrei a tarefa nas notas do projeto {orcamento.projeto}.)")
        return "\n\n".join(partes)

    def registrar_projeto(self, nome: str, contexto: str = "", pasta: str = "") -> str:
        """Registra um projeto na memoria do Obsidian (a pasta do projeto).

        Use quando o senhor pedir para criar ou cadastrar um projeto novo, ou
        quando o trabalho acontece numa pasta que ainda nao tem projeto. A pasta
        e' onde o agente vai trabalhar; sem ela, o projeto fica sem destino.

        Args:
            nome: o nome do projeto (o nome da pasta no cofre).
            contexto: o que o projeto e (aparece na nota de contexto).
            pasta: a pasta onde o trabalho acontece.
        """
        nome = (nome or "").strip()
        if not nome:
            return "Não recebi o nome do projeto, senhor."
        if not self._servico.cofre.existe:
            return MSG_COFRE_AUSENTE
        try:
            projeto = self._servico.cofre.cria_projeto(nome, contexto=contexto)
        except ValueError as erro:
            return f"Senhor, não consegui criar o projeto: {erro}"
        partes = [f"Projeto {projeto.nome} registrado no Obsidian."]
        if pasta:
            self._servico.registra_pasta(projeto.nome, pasta)
            partes.append(f"Pasta de trabalho: {pasta}")
        partes.append(f"Contexto: {self._servico.cofre.pasta_projetos / projeto.nome}")
        return " ".join(partes)

    def _pergunta_projeto(self, pedido: str) -> str:
        """Monta a pergunta de projeto (a IA leva ao senhor, na conversa)."""
        candidatos = self._servico.candidatos(pedido)
        if not candidatos:
            return (
                "Não tenho nenhum projeto registrado no Obsidian, senhor. "
                "Diga qual projeto é, ou em qual terminal a tarefa deve rodar."
            )
        linhas = [f"Para qual projeto, senhor? {len(candidatos)} opção(ões):"]
        for candidato in candidatos:
            linhas.append(f"- {candidato.para_o_senhor()}")
        linhas.append(
            "Confirme o projeto e eu encaminho a tarefa. Sem a confirmação eu não executo."
        )
        return "\n".join(linhas)
