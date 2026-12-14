"""Projeto: junta a memoria (Obsidian) com a execucao (motor) e a conversa.

A regra que atravessa este modulo: **sem projeto resolvido, nada e encaminhado**.
O fluxo de uma tarefa e' sempre o mesmo:

1. o senhor pede algo na conversa;
2. o Jarvis monta os candidatos de projeto (o que ele disse, o terminal ativo, as
   notas do cofre) e o senhor confirma **na conversa**;
3. o Jarvis entrega o pedido ao agente, com o contexto do projeto;
4. o agente trabalha; se uma acao precisa de aprovacao, o Jarvis abre a janela;
5. o Jarvis fala o resultado e registra a tarefa nas notas do projeto.

O projeto tem as **proprias regras e instrucoes de execucao** (o ``CLAUDE.md``, os
``skills``, o ``settings.json`` do repositorio). O Jarvis nao impinge nada: ele
entrega o pedido e os caminhos, e quem manda e' o projeto.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from jarvis.projetos.cofre import (
    NOTA_CONTEXTO,
    NOTA_DECISOES,
    NOTA_TAREFAS,
    Cofre,
    ProjetoNaoEncontrado,
)
from jarvis.projetos.cofre import (
    Projeto as NotaProjeto,
)
from jarvis.projetos.destino import destino_do_texto
from jarvis.projetos.motor import (
    MARCADOR_FIM,
    Motor,
    MotorIndisponivel,
    ResultadoTarefa,
    SessaoAgente,
)

logger = logging.getLogger(__name__)

# As chaves de permissao (importadas aqui para nao puxar ``jarvis.tools`` no topo:
# ``jarvis.tools`` importa este pacote, e a importacao cruzada viraria ciclo).
CHAVE_TERMINAIS = "terminais"
CHAVE_OBSERVATORIO = "observatorio"
CHAVE_VPS = "vps"

__all__ = [
    "Candidato",
    "Orcamento",
    "ServicoProjetos",
    "fala_do_agente",
]

# Quantos caracteres de contexto vao para o pedido do agente.
MAX_CARACTERES_CONTEXTO = 8_000
MAX_CANDIDATOS = 5

# Frases que o Jarvis diz quando NAO consegue resolver o projeto.
MSG_SEM_PROJETO = (
    "Não sei em qual projeto isso é, senhor. Diga o nome do projeto "
    "(ou o terminal onde a tarefa deve rodar) e eu encaminho."
)
MSG_COFRE_AUSENTE = (
    "Não achei o cofre do Obsidian, senhor. Sem ele eu perco o contexto dos projetos."
)


def _permissoes_salvas() -> Mapping[str, Any]:
    """Permissoes atuais (le o ``preferencias.json`` a cada chamada)."""
    from jarvis.ui import preferencias

    return preferencias.carregar_permissoes()


# O CLI do agente so aceita o NOME EXATO da ferramenta em ``--allowedTools``
# (verificado: "Write", "Bash"; padroes com caminho ou comando nao casam).
_FERRAMENTAS_CONHECIDAS: tuple[str, ...] = (
    "Bash",
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Read",
    "Glob",
    "Grep",
    "WebFetch",
    "WebSearch",
    "Task",
)


def _ferramentas_do_bloqueio(bloqueios: list[dict[str, str]]) -> list[str]:
    """As ferramentas que o senhor liberou ao aprovar (a do bloqueio)."""
    achadas: list[str] = []
    for bloqueio in bloqueios:
        nome = str(bloqueio.get("ferramenta") or "").strip()
        if nome in _FERRAMENTAS_CONHECIDAS and nome not in achadas:
            achadas.append(nome)
    return achadas


@dataclass(frozen=True)
class Candidato:
    """Um projeto possivel para a tarefa."""

    nome: str
    worktree: str = ""
    pasta: str = ""
    motivo: str = ""

    def para_o_senhor(self) -> str:
        """Como o candidato aparece na pergunta ao senhor."""
        onde = self.worktree or self.pasta
        return f"{self.nome}" + (f" ({onde})" if onde else "")


@dataclass
class Orcamento:
    """Orcamento de uma tarefa: o que vai ser feito, onde e com que escopo."""

    projeto: str
    pedido: str
    worktree: str = ""
    pasta: str = ""
    destino: str = "local"
    ambiente: str = ""
    contexto: str = ""
    comandos_permitidos: list[str] = field(default_factory=list)
    ferramentas_liberadas: list[str] = field(default_factory=list)
    model: str = ""
    # Destino lido de Contexto.md; host permite fallback por SSH, ambiente usa Orca remoto.
    host: str = ""
    transporte: str = ""

    @property
    def tem_escopo(self) -> bool:
        """True quando o senhor ja aprovou operacoes especificas."""
        return bool(self.comandos_permitidos)


@dataclass
class Resultado:
    """O que o Jarvis devolve ao senhor: a fala e o que foi registrado."""

    ok: bool
    fala: str
    registrado: bool = False
    bloqueios: list[dict[str, str]] = field(default_factory=list)
    sessao: SessaoAgente | None = None


def fala_do_agente(texto: str) -> str:
    """Limpa a resposta do agente para a fala (sem o marcador de fim)."""
    limpo = re.sub(rf"^\s*{MARCADOR_FIM}\s*$", "", texto or "", flags=re.MULTILINE)
    return "\n".join(linha.rstrip() for linha in limpo.strip().splitlines()).strip()


class ServicoProjetos:
    """O servico que a ferramenta ``delegar_tarefa`` usa."""

    def __init__(
        self,
        cofre: Cofre | None = None,
        motor: Motor | None = None,
        *,
        resolver: object = None,
        permissoes_atuais: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        """Cria o servico.

        Args:
            cofre: acesso ao cofre; None usa o cofre padrao.
            motor: motor do agente; None cria um motor com o Orca instalado.
            resolver: funcao que recebe os candidatos e devolve o nome escolhido
                (injetavel em teste e substituivel pela conversa).
            permissoes_atuais: funcao que devolve as permissoes de AGORA (chamada a
                cada tarefa); None le o ``preferencias.json``.
        """
        self.cofre = cofre or Cofre()
        self.motor = motor or Motor()
        self._resolver = resolver
        self._permissoes = permissoes_atuais or _permissoes_salvas

    # ------------------------------------------------------------------ permissoes
    def _permitido(self, chave: str) -> bool:
        """True quando a permissao esta ligada AGORA (erro = desligado)."""
        from jarvis.tools import permissoes

        try:
            atuais = permissoes.normalizar(self._permissoes())
        except Exception:  # noqa: BLE001 - permissao ilegivel vale como desligada
            logger.warning("nao consegui ler as permissoes; motor bloqueado", exc_info=True)
            return False
        return atuais.get(chave) is True

    def _recusa(self, chave: str) -> str:
        """A frase de recusa para uma permissao desligada."""
        from jarvis.tools import permissoes

        nomes = {
            permissoes.CHAVE_TERMINAIS: "o motor de tarefas (terminal local)",
            permissoes.CHAVE_OBSERVATORIO: "a memória do Obsidian",
            permissoes.CHAVE_VPS: "os hosts remotos (VPS)",
        }
        return permissoes.MSG_BLOQUEIO.format(nome=nomes.get(chave, chave))

    # ------------------------------------------------------------------ projetos
    def projetos(self) -> list[str]:
        """Nomes dos projetos que o cofre conhece."""
        return self.cofre.lista_projetos()

    def registra_pasta(self, projeto: str, pasta: str) -> bool:
        """Acrescenta a pasta de trabalho na nota de contexto do projeto.

        A nota existente nunca e' sobrescrita: a pasta entra como uma entrada nova.
        """
        if not pasta.strip():
            return False
        linhas = ["## Execucao", "", f"- **Pasta:** {pasta.strip()}"]
        return self.cofre.acrescenta(projeto, NOTA_CONTEXTO, "\n".join(linhas))

    def candidatos(self, pedido: str, worktree: str = "") -> list[Candidato]:
        """Monta os candidatos de projeto para uma tarefa.

        A ordem e' a confianca: o que o senhor nomeou no pedido, o terminal/worktree
        ativo, e depois o que o indice do cofre sugere.

        Args:
            pedido: o enunciado da tarefa.
            worktree: worktree/terminal ativo (vazio = nenhum).

        Returns:
            Os candidatos, o mais confiavel primeiro.
        """
        achados: list[Candidato] = []
        vistos: set[str] = set()

        def soma(nome: str, motivo: str, wt: str = "", pasta: str = "") -> None:
            if not nome or nome in vistos or len(achados) >= MAX_CANDIDATOS:
                return
            vistos.add(nome)
            achados.append(Candidato(nome=nome, worktree=wt, pasta=pasta, motivo=motivo))

        texto = (pedido or "").lower()
        for nome in self.projetos():
            if nome.lower() in texto:
                soma(nome, "citado no pedido", wt=worktree)
        if worktree:
            nome_da_pasta = Path(worktree).name
            if nome_da_pasta in self.projetos():
                soma(nome_da_pasta, "terminal ativo", wt=worktree)
            for nome in self.projetos():
                if nome.lower() in worktree.lower():
                    soma(nome, "terminal ativo", wt=worktree)
        for nome in self.projetos():
            soma(nome, "no cofre", wt=worktree)
        return achados

    def resolve(self, pedido: str, worktree: str = "", projeto: str = "") -> Orcamento | None:
        """Resolve o projeto da tarefa.

        Args:
            pedido: o enunciado da tarefa.
            worktree: worktree/terminal ativo.
            projeto: nome do projeto ja escolhido pelo senhor. Vazio = ainda nao
                escolheu (a ferramenta devolve a pergunta com os candidatos).

        Returns:
            O orcamento da tarefa, ou None se o senhor nao escolheu (ou nao ha
            candidato).
        """
        candidatos = self.candidatos(pedido, worktree)
        if not candidatos:
            return None
        escolhido = self._escolhe(candidatos, projeto)
        if not escolhido:
            return None
        return self._orcamento(pedido, escolhido, worktree)

    def _escolhe(self, candidatos: list[Candidato], projeto: str = "") -> Candidato | None:
        """Escolhe o candidato: o projeto confirmado pelo senhor, senao o resolver."""
        if projeto:
            for candidato in candidatos:
                if candidato.nome.lower() == projeto.strip().lower():
                    return candidato
            return None
        resolver = self._resolver
        if resolver is not None:
            nome = str(resolver(candidatos) or "")
            for candidato in candidatos:
                if candidato.nome.lower() == nome.lower():
                    return candidato
            return None
        return candidatos[0]

    def _orcamento(self, pedido: str, escolhido: Candidato, worktree: str) -> Orcamento:
        """Monta o orcamento com o contexto do projeto escolhido."""
        contexto = ""
        try:
            projeto = self.cofre.projeto(escolhido.nome)
        except (ProjetoNaoEncontrado, ValueError):
            projeto = None
        if projeto is not None:
            contexto = self._texto_do_contexto(projeto)
        destino = destino_do_texto(contexto)
        # A pasta do projeto e' o destino padrao: sem ela, o Orca usaria a pasta ativa.
        pasta = destino.pasta or escolhido.pasta
        return Orcamento(
            projeto=escolhido.nome,
            pedido=pedido,
            worktree=escolhido.worktree or pasta or worktree,
            pasta=pasta,
            destino=destino.rotulo() if destino.remoto else (pasta or "local"),
            ambiente=destino.ambiente,
            contexto=contexto,
            host=destino.host,
            transporte=destino.transporte,
        )

    @staticmethod
    def _texto_do_contexto(projeto: NotaProjeto) -> str:
        """O texto de contexto que vai para o agente (notas do projeto)."""
        partes: list[str] = []
        if projeto.contexto.strip():
            partes.append(f"## {NOTA_CONTEXTO}\n\n{projeto.contexto.strip()}")
        if projeto.decisoes.strip():
            partes.append(f"## {NOTA_DECISOES}\n\n{projeto.decisoes.strip()}")
        texto = "\n\n".join(partes)
        return texto[:MAX_CARACTERES_CONTEXTO]

    # ------------------------------------------------------------------ contexto
    def monta_pedido(self, orcamento: Orcamento) -> str:
        """Monta o texto que vai para o agente.

        O pedido carrega: a tarefa, o contexto que so o Jarvis tem (o que o senhor
        disse nesta conversa e o que ja foi tentado) e os **caminhos** do projeto -
        o agente le o resto por conta propria (ele ja le o ``CLAUDE.md`` do
        repositorio sozinho).
        """
        partes = [orcamento.pedido.strip()]
        if orcamento.contexto.strip():
            partes.append(
                "## Contexto do projeto (memoria do Jarvis)\n\n" + orcamento.contexto.strip()
            )
        caminhos = self._caminhos(orcamento)
        if caminhos:
            partes.append("## Onde olhar\n\n" + caminhos)
        partes.append(
            f"Ao terminar, responda com o resumo do que voce fez e a linha {MARCADOR_FIM}."
        )
        return "\n\n".join(partes)

    def _caminhos(self, orcamento: Orcamento) -> str:
        """Os caminhos que o agente deve consultar (notas do projeto, worktree)."""
        linhas: list[str] = []
        pasta = self.cofre.pasta_projetos / orcamento.projeto
        if self.cofre.existe:
            linhas.append(f"- Notas do projeto: {pasta}")
            for arquivo in (NOTA_CONTEXTO, NOTA_DECISOES, NOTA_TAREFAS):
                if (pasta / arquivo).is_file():
                    linhas.append(f"  - {pasta / arquivo}")
        if orcamento.worktree:
            linhas.append(f"- Pasta de trabalho: {orcamento.worktree}")
        if orcamento.ambiente:
            linhas.append(f"- Ambiente Orca: {orcamento.ambiente}")
        if orcamento.host:
            linhas.append(f"- Host SSH: {orcamento.host}")
        return "\n".join(linhas)

    # ------------------------------------------------------------------ execucao
    def executa(
        self,
        orcamento: Orcamento,
        *,
        confirm: object = None,
        ao_terminar: object = None,
        agora: datetime | None = None,
        _rodada: int = 0,
    ) -> Resultado:
        """Executa a tarefa no destino do orcamento.

        Args:
            orcamento: o que vai ser feito.
            confirm: funcao (titulo, mensagem) -> bool para a confirmacao de acao
                persistente; None usa a janela do Windows.
            ao_terminar: callback opcional do andamento.
            agora: momento do registro (injetavel em teste).
            _rodada: contador interno (a confirmacao so pode refazer a tarefa uma vez).

        Returns:
            O resultado, com a fala para o senhor.
        """
        pedido = self.monta_pedido(orcamento)
        # Remoto = o projeto declarou um host (Orca ou SSH). O ``destino`` e' um rotulo
        # do lugar e pode ser uma pasta local: nao decide nada.
        remoto = bool(orcamento.ambiente or orcamento.host)
        if remoto:
            if not self._permitido(CHAVE_VPS):
                return Resultado(ok=False, fala=self._recusa(CHAVE_VPS))
        elif not self._permitido(CHAVE_TERMINAIS):
            return Resultado(ok=False, fala=self._recusa(CHAVE_TERMINAIS))
        if not self._permitido(CHAVE_OBSERVATORIO):
            return Resultado(ok=False, fala=self._recusa(CHAVE_OBSERVATORIO))
        # O Orca e' o caminho padrao: e' ele que abre o terminal onde o senhor ve o
        # trabalho acontecendo. A chamada avulsa e' a reserva, para quando o Orca
        # nao esta de pe (a tarefa segue rodando, so nao ha terminal para olhar).
        # Num host remoto, o transporte vem da nota do projeto: Orca ou SSH.
        usar_orca = bool(orcamento.ambiente) and orcamento.transporte != "ssh"
        if remoto and not usar_orca and not orcamento.host:
            return Resultado(
                ok=False,
                fala=(
                    "O projeto declarou um destino remoto sem ambiente Orca nem host SSH, "
                    "senhor. Corrija a Contexto.md antes de encaminhar."
                ),
            )
        if not remoto and not usar_orca:
            usar_orca = self.motor.orca_disponivel()
        try:
            if usar_orca:
                resultado = self._executa_no_orca(orcamento, pedido, ao_terminar)
            elif remoto and orcamento.host:
                resultado = self._executa_ssh(orcamento, pedido)
            else:
                logger.info("Orca indisponivel: rodando a tarefa sem terminal no Orca")
                resultado = self._executa_local(orcamento, pedido)
        except MotorIndisponivel as erro:
            logger.warning("o motor falhou: %s", erro)
            if not usar_orca:
                return Resultado(ok=False, fala=str(erro))
            # O Orca remoto nao respondeu: nao troca o host declarado pelo projeto.
            try:
                if remoto:
                    return Resultado(ok=False, fala=str(erro))
                resultado = self._executa_local(orcamento, pedido)
            except MotorIndisponivel as erro2:
                return Resultado(ok=False, fala=str(erro2))

        if resultado.bloqueios:
            return self._trata_bloqueio(orcamento, resultado, confirm, _rodada)

        fala = fala_do_agente(resultado.texto)
        registro = self._registra(orcamento, resultado, agora)
        return Resultado(
            ok=resultado.ok,
            fala=fala or "Pronto, senhor.",
            registrado=registro,
            sessao=resultado.sessao,
        )

    def _executa_no_orca(
        self, orcamento: Orcamento, pedido: str, ao_terminar: object
    ) -> ResultadoTarefa:
        """Roda a tarefa num terminal novo do Orca (o senhor ve o trabalho acontecendo).

        O terminal abre **com o agente ja rodando** (``orca agent launch --surface
        terminal``) e o pedido e' entregue dentro dele.
        """
        sessao = self.motor.lanca(
            pedido,
            worktree=orcamento.worktree or orcamento.pasta,
            ambiente=orcamento.ambiente,
            modelo=orcamento.model,
            comandos_permitidos=orcamento.comandos_permitidos or None,
        )
        return self.motor.acompanha(sessao, ao_terminar=ao_terminar)

    def _executa_ssh(self, orcamento: Orcamento, pedido: str) -> ResultadoTarefa:
        """Roda a tarefa por SSH direto (quando o projeto declara so um host)."""
        return self.motor.roda_ssh(
            pedido,
            host=orcamento.host,
            pasta=orcamento.worktree or orcamento.pasta or "$HOME",
            modelo=orcamento.model,
            comandos_permitidos=orcamento.comandos_permitidos or None,
            ferramentas_permitidas=orcamento.ferramentas_liberadas or None,
        )

    def _executa_local(self, orcamento: Orcamento, pedido: str) -> ResultadoTarefa:
        """Roda a tarefa numa chamada avulsa (reserva, sem terminal no Orca)."""
        pasta = orcamento.worktree or orcamento.pasta or str(self.cofre.base)
        return self.motor.roda_direto(
            pedido,
            pasta=pasta,
            modelo=orcamento.model,
            comandos_permitidos=orcamento.comandos_permitidos or None,
            ferramentas_permitidas=orcamento.ferramentas_liberadas or None,
        )

    def _trata_bloqueio(
        self, orcamento: Orcamento, resultado: ResultadoTarefa, confirm: object, rodada: int
    ) -> Resultado:
        """Acao bloqueada: mostra a janela de confirmacao e refaz se o senhor disser sim."""
        if rodada >= 1:
            # Ja-refeito uma vez e o agente bloqueou de novo: nao insisto.
            logger.info("o agente bloqueou de novo apos a aprovacao; parando aqui")
            return Resultado(
                ok=False,
                fala=(
                    "O agente foi aprovado, mas travou de novo numa operação que precisa "
                    "de confirmação, senhor. Ficou registrado o ponto em que parou."
                ),
                bloqueios=resultado.bloqueios,
            )
        comando = "\n".join(b["comando"] for b in resultado.bloqueios if b.get("comando"))
        ferramentas = _ferramentas_do_bloqueio(resultado.bloqueios)
        mensagem = (
            f"O agente quer rodar esta operação no {orcamento.destino}:\n\n"
            f"{comando}\n\n"
            "Confirme na janela para eu deixar o agente seguir."
        )
        if ferramentas:
            mensagem += (
                f"\n\n(O agente vai poder usar a ferramenta {', '.join(ferramentas)} "
                "nesta tarefa. A operação aprovada é a única que peço que ele faça.)"
            )
        if confirm is None:
            from jarvis.os_integration import windows

            autorizado = windows.confirm_dialog("Jarvis - confirmacao de acao", mensagem)
        else:
            autorizado = bool(confirm("Jarvis - confirmacao de acao", mensagem))  # type: ignore[operator]
        if not autorizado:
            return Resultado(
                ok=False,
                fala=(
                    "Não autorizei a operação, senhor. O agente ficou parado no passo que "
                    "precisava da sua confirmação."
                ),
                bloqueios=resultado.bloqueios,
            )
        orcamento.comandos_permitidos = [
            b["comando"] for b in resultado.bloqueios if b.get("comando")
        ]
        orcamento.ferramentas_liberadas = _ferramentas_do_bloqueio(resultado.bloqueios)
        logger.info(
            "aprovado: %s | ferramentas liberadas: %s",
            "; ".join(orcamento.comandos_permitidos),
            ", ".join(orcamento.ferramentas_liberadas),
        )
        return self.executa(
            orcamento, confirm=None, ao_terminar=None, agora=None, _rodada=rodada + 1
        )

    # ------------------------------------------------------------------ registro
    def _registra(
        self, orcamento: Orcamento, resultado: ResultadoTarefa, agora: datetime | None
    ) -> bool:
        """Grava o registro da tarefa nas notas do projeto."""
        if not self.cofre.existe:
            logger.info("cofre ausente: nada registrado")
            return False
        comandos = "; ".join(resultado.comandos)
        ok = self.cofre.registra_tarefa(
            orcamento.projeto,
            pedido=orcamento.pedido,
            resultado=fala_do_agente(resultado.texto),
            destino=orcamento.destino,
            comandos=comandos,
            agente=resultado.sessao.orca_session_id if resultado.sessao else "",
            agora=agora,
        )
        if ok:
            self.cofre.atualiza_indice()
        return ok
