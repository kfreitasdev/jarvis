"""Motor do Jarvis: lanca o agente (Claude Opus 5.5) e acompanha ate o fim.

O motor nao conversa com agente que ja esta em execucao: cada tarefa ganha uma
execucao NOVA do agente, criada pelo Jarvis, com o pedido do senhor.

Duas formas de rodar, conforme o que a tarefa pede:

- **Terminal no Orca** (``orca agent launch``): o senhor ve o trabalho acontecendo
  no Orca, com os terminais e os paineis dele. E' o caminho padrao.
- **Chamada avulsa** (``Claude Opus 5.5 -p --output-format json``): o agente roda sem
  janela e devolve JSON com o resultado. E' o caminho do terminal novo que o Jarvis
  abre quando o Orca nao esta disponivel.

Sobre permissao: o agente roda em modo ``default``, que **bloqueia** o comando que
exige aprovacao e registra o motivo em ``permission_denials``. O Jarvis le o
bloqueio, mostra a janela de confirmacao e, se o senhor disser "Sim", roda de novo
com o escopo aprovado.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "AGENTE_CLAUDE",
    "Motor",
    "MotorIndisponivel",
    "ResultadoTarefa",
    "SessaoAgente",
    "binario_claude",
]

# O id do agente no Orca (``orca agent installed``): o nome no menu e' "Claude Opus 5.5", mas
# o id que o ``--agent`` aceita e' "Claude Opus 5.5".
AGENTE_CLAUDE = "claude"

MODELO_PADRAO = "claude-sonnet-5-5"
MARCADOR_FIM = "FIM_TAREFA"
TEMPO_PADRAO_S = 900.0  # 15 minutos: tarefa longa, com o senhor vendo o terminal no Orca
INTERVALO_LEITURA_S = 5.0
TEMPO_PROCESSO_S = 60.0
TEMPO_COMANDO_S = 3600.0  # 1 h: um comando longo pode demorar

# O shim do npm engole argumentos; o executavel nao. O Orca injeta --plugin-dir no
# comando, entao caminho com espaco entre aspas quebra no PowerShell: por isso o
# caminho vem com o prefixo "&" (o operador de chamada).
# O executavel real fica dentro do pacote instalado do npm; o caminho depende de
# onde o npm foi instalado, entao ele e' procurado (e o do usuario serve de reserva).
NOME_PACOTE_CLAUDE = "@anthropic-ai/claude-code"

REMOTE_CLAUDE_SHELL = (
    "$HOME/.nvm/versions/node/v22.22.3/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
)

ERRO_ORCA = (
    "Não consegui falar com o Orca, senhor. Ele está aberto? "
    "O motor de tarefas precisa dele para abrir o terminal do agente."
)


def _arg_powershell(parte: str) -> str:
    """Cita um argumento para a linha de comando do PowerShell.

    O texto do pedido pode ter aspas (``Rode o comando "echo x"``). No PowerShell,
    uma aspa dupla dentro de um argumento entre aspas fecha o argumento: o texto
    chega cortado no agente. A aspa dupla por dentro e' ``""``.
    """
    if not any(caractere in parte for caractere in ' \t"'):
        return parte
    dentro = parte.replace('"', '""')
    return f'"{dentro}"'


def seletor_orca(worktree: str) -> str:
    """Seletor de worktree para a CLI do Orca.

    O Orca aceita ``path:<pasta>``, ``id:<id>::<pasta>``, ``active`` e afins. Uma
    pasta comum (``C:/repos/x`` ou ``/home/claude/x``) precisa do prefixo ``path:``,
    senao o Orca recusa o pedido.
    """
    texto = (worktree or "").strip()
    if not texto:
        return "active"
    if texto.startswith(("path:", "id:", "name:", "branch:", "issue:", "folder:", "identity:")):
        return texto
    if texto in ("active", "current"):
        return texto
    return f"path:{texto}"


class MotorIndisponivel(RuntimeError):
    """O Orca (ou o agente) nao respondeu."""


@dataclass
class SessaoAgente:
    """Uma execucao do agente criada pelo Jarvis para uma tarefa."""

    orca_session_id: str = ""
    handle: str = ""
    worktree: str = ""
    destino: str = "local"
    ambiente: str = ""
    modelo: str = MODELO_PADRAO
    resultado: str = ""
    estado: str = "working"
    bloqueios: list[dict[str, str]] = field(default_factory=list)
    comandos: list[str] = field(default_factory=list)
    aprovada: bool = False
    modo: str = "orca"  # "orca" (sessao de agente), "terminal" ou "direto"
    # Janela do agente no Orca (paneKey): identifica a sessao recem-criada.
    pane_key: str = ""
    # Onde o agente deixa o JSON do resultado (modo terminal local).
    arquivo_resultado: Path | None = None
    # Em host remoto, o arquivo existe no shell remoto e e lido por ``cat`` via Orca.
    arquivo_resultado_remoto: str = ""
    # Marcador impresso pelo shell remoto quando o agente termina: ate ele aparecer,
    # o arquivo pode ainda estar sendo escrito.
    marcador_remoto: str = ""
    arquivo_remoto_enviado: bool = False

    @property
    def terminou(self) -> bool:
        """True quando o agente acabou."""
        return self.estado == "done"


@dataclass
class ResultadoTarefa:
    """O que o Jarvis devolve ao senhor depois da tarefa."""

    ok: bool
    texto: str
    sessao: SessaoAgente | None = None
    comandos: list[str] = field(default_factory=list)
    bloqueios: list[dict[str, str]] = field(default_factory=list)
    # Ferramentas que o senhor liberou nesta tarefa (ex.: "Write"). O CLI do agente so
    # libera por FERRAMENTA: nao existe aprovar "so este comando".
    ferramentas_liberadas: list[str] = field(default_factory=list)


def _descreve_bloqueio(item: dict[str, object]) -> str:
    """Descreve a operacao bloqueada, para a janela de confirmacao.

    O agente bloqueia acoes diferentes (comando de shell, escrita de arquivo, leitura
    fora da pasta). A janela precisa mostrar **o que** vai acontecer, entao cada
    ferramenta tem o seu campo proprio.
    """
    entrada = item.get("tool_input")
    dados: dict[str, object] = entrada if isinstance(entrada, dict) else {}
    ferramenta = str(item.get("tool_name") or "")
    if ferramenta == "Write":
        return f"escrever o arquivo {dados.get('file_path') or '(caminho desconhecido)'}"
    if ferramenta == "Edit":
        return f"editar o arquivo {dados.get('file_path') or '(caminho desconhecido)'}"
    comando = str(dados.get("command") or "")
    if comando:
        return comando
    descricao = str(dados.get("description") or "")
    return descricao or ferramenta or "uma operação"


def binario_claude(ambiente: str = "") -> str | None:
    """Caminho do executavel do agente, ou None se nao achar.

    ``ambiente`` indica um host remoto do Orca. Nesse caso o caminho vem do layout
    Linux verificado no host; nao tentamos testar esse caminho no computador local.
    """
    if ambiente:
        return REMOTE_CLAUDE_SHELL
    executavel = "claude.exe" if os.name == "nt" else "Claude Opus 5.5"
    candidatos: list[Path] = []
    npm = shutil.which("npm")
    if npm:
        raiz = Path(npm).resolve().parent.parent / "node_modules" / NOME_PACOTE_CLAUDE
        candidatos.append(raiz / "bin" / executavel)
    for prefixo in (os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")):
        if prefixo:
            candidatos.append(
                Path(prefixo)
                / "Roaming"
                / "npm"
                / "node_modules"
                / NOME_PACOTE_CLAUDE
                / "bin"
                / executavel
            )
            candidatos.append(
                Path(prefixo) / "npm" / "node_modules" / NOME_PACOTE_CLAUDE / "bin" / executavel
            )
    for caminho in candidatos:
        if caminho.is_file():
            return str(caminho)
    return shutil.which(executavel)


def _orca_executavel() -> str:
    """Caminho do executavel do Orca (ou so "orca", se estiver no PATH)."""
    achado = shutil.which("orca")
    if achado:
        return achado
    if os.name == "nt":
        for prefixo in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("APPDATA", "")):
            if prefixo:
                candidato = Path(prefixo) / "Programs" / "orca" / "resources" / "bin" / "orca.exe"
                if candidato.is_file():
                    return str(candidato)
    return "orca"


class Motor:
    """Lanca o agente e acompanha ate o fim."""

    def __init__(
        self,
        *,
        orca: str | None = None,
        modelo: str = MODELO_PADRAO,
        tempo_maximo_s: float = TEMPO_PADRAO_S,
        agente: str = AGENTE_CLAUDE,
    ) -> None:
        """Cria o motor.

        Args:
            orca: caminho do executavel do Orca; None usa o instalado (ou o PATH).
            modelo: id do modelo do agente.
            tempo_maximo_s: prazo maximo de uma tarefa, em segundos.
            agente: id do agente no Orca.
        """
        self._orca = orca or _orca_executavel()
        self._ssh = "ssh"
        self.modelo = modelo
        self.tempo_maximo_s = tempo_maximo_s
        self._agente = agente

    # ------------------------------------------------------------------ orca
    def _roda(
        self, argumentos: list[str], *, ambiente: str = "", timeout: float = TEMPO_PROCESSO_S
    ) -> dict[str, object]:
        """Roda a CLI do Orca e devolve o JSON.

        Raises:
            MotorIndisponivel: a CLI falhou, demorou ou devolveu algo que nao e JSON.
        """
        comando = [self._orca]
        if ambiente:
            comando += ["--environment", ambiente]
        comando += argumentos
        try:
            resultado = subprocess.run(
                comando,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as erro:
            logger.error("a CLI do Orca falhou: %s", erro)
            raise MotorIndisponivel(ERRO_ORCA) from erro
        saida = (resultado.stdout or "").strip()
        if not saida:
            logger.error("o Orca nao devolveu nada (codigo %s)", resultado.returncode)
            raise MotorIndisponivel(ERRO_ORCA)
        try:
            dados = json.loads(saida)
        except ValueError as erro:
            logger.error("a saida do Orca nao e JSON: %r", saida[:200])
            raise MotorIndisponivel(ERRO_ORCA) from erro
        if isinstance(dados, dict) and dados.get("ok") is False:
            erro = dados.get("error") or {}
            mensagem = str(erro.get("message") or "o Orca recusou o pedido")
            logger.warning("o Orca recusou: %s", mensagem)
            raise MotorIndisponivel(mensagem)
        return dados if isinstance(dados, dict) else {}

    def orca_disponivel(self) -> bool:
        """True quando a CLI do Orca responde."""
        try:
            self._roda(["status", "--json"])
        except MotorIndisponivel:
            return False
        return True

    # ------------------------------------------------------------------ lancamento
    def lanca(
        self,
        pedido: str,
        *,
        worktree: str,
        ambiente: str = "",
        modelo: str = "",
        comandos_permitidos: list[str] | None = None,
    ) -> SessaoAgente:
        """Abre o agente (Claude Opus 5.5) num terminal NOVO do Orca e entrega o pedido.

        O terminal ja abre **com o agente rodando** (``--surface terminal``): o senhor ve
        o Claude Opus 5.5 na tela, nao um shell com um comando avulso. O pedido vai
        entregue ao agente, e a resposta se le pela sessao do Orca.

        Args:
            pedido: o enunciado da tarefa (ja com o contexto do projeto).
            worktree: pasta onde o agente trabalha (seletor do Orca).
            ambiente: ambiente remoto do Orca (vazio = esta maquina).
            modelo: id do modelo; vazio usa o padrao.
            comandos_permitidos: quando nao esta vazio, o pedido e' reescrito para
                deixar claro o que o senhor ja aprovou.

        Returns:
            A sessao do agente recem-criada.

        Raises:
            MotorIndisponivel: o Orca nao aceitou o lancamento.
        """
        modelo_final = modelo or self.modelo
        prompt = pedido
        if comandos_permitidos:
            prompt = self._pedido_com_escopo(pedido, comandos_permitidos)
        argumentos = [
            "agent",
            "launch",
            "--agent",
            self._agente,
            "--worktree",
            seletor_orca(worktree),
            "--surface",
            "terminal",
            "--prompt",
            prompt,
            "--model",
            modelo_final,
            "--json",
        ]
        dados = self._roda(argumentos, ambiente=ambiente)
        resultado = dados.get("result") or {}
        desfecho = resultado.get("outcome") or {}
        handle = str(desfecho.get("handle") or "")
        pane_key = str(desfecho.get("paneKey") or "")
        sessao_id = str(desfecho.get("orcaSessionId") or "")
        if not sessao_id and pane_key:
            # O agente terminal so ganha id quando reporta ao Orca: pode levar alguns
            # segundos. A sessao e' procurada no acompanhamento, pelo paneKey.
            sessao_id = self._procura_sessao(
                worktree=worktree, ambiente=ambiente, pane_key=pane_key
            )
        logger.info(
            "agente lancado: sessao=%s handle=%s destino=%s", sessao_id, handle, ambiente or "local"
        )
        return SessaoAgente(
            orca_session_id=sessao_id,
            handle=handle,
            worktree=worktree,
            destino=ambiente or "local",
            ambiente=ambiente,
            modelo=modelo_final,
            modo="orca",
            pane_key=pane_key,
        )

    @staticmethod
    def _pedido_com_escopo(pedido: str, comandos: list[str]) -> str:
        """Junta o pedido original com a operacao que o senhor ja aprovou.

        O CLI do agente libera a FERRAMENTA inteira, nao o comando. O limite real,
        portanto, e' este texto: o agente recebe a instrucao de executar apenas a
        operacao aprovada.
        """
        lista = "\n".join(f"- {comando}" for comando in comandos)
        return (
            f"{pedido}\n\n"
            "O senhor ja aprovou a operacao abaixo. Execute APENAS ela, sem nenhum "
            "outro comando, e pare depois dela:\n"
            f"{lista}\n\n"
            "Nao faca mais nada alem disso. Ao terminar, responda com o resumo e "
            f"a linha {MARCADOR_FIM}."
        )

    def _procura_sessao(self, *, worktree: str, ambiente: str, pane_key: str = "") -> str:
        """Acha a sessao do agente recem-criado.

        O agente terminal so ganha ``orcaSessionId`` quando reporta ao Orca. A janela
        (``paneKey``) diz qual agente e' o nosso: sem esse casamento, a leitura poderia
        trazer a resposta de outro agente (o ultimo da lista).
        """
        dados = self._roda(
            ["agent", "list", "--worktree", seletor_orca(worktree), "--json"],
            ambiente=ambiente,
        )
        resultado = dados.get("result") or {}
        agentes = resultado.get("agents") or []
        if pane_key:
            for agente in agentes:
                if isinstance(agente, dict) and agente.get("paneKey") == pane_key:
                    achado = str(agente.get("orcaSessionId") or "")
                    if achado:
                        return achado
            # O agente ainda nao reportou: nao vale adivinhar (seria a sessao de outro).
            return ""
        candidatos = [
            str(agente.get("orcaSessionId") or "")
            for agente in agentes
            if isinstance(agente, dict) and agente.get("orcaSessionId")
        ]
        return candidatos[-1] if candidatos else ""

    def lanca_no_terminal(
        self,
        pedido: str,
        *,
        worktree: str,
        ambiente: str = "",
        modelo: str = "",
        comandos_permitidos: list[str] | None = None,
        ferramentas_permitidas: list[str] | None = None,
    ) -> SessaoAgente:
        """Abre um terminal NOVO no Orca rodando o agente, e entrega o pedido.

        Diferente de ``agent launch`` (que abre a TUI do agente), aqui o agente roda
        em modo avulso dentro do terminal: o senhor ve o trabalho na tela do Orca e o
        resultado vem como JSON, que o Jarvis sabe ler.

        Args:
            pedido: o enunciado da tarefa.
            worktree: pasta onde o agente trabalha (seletor do Orca).
            ambiente: ambiente remoto do Orca (vazio = esta maquina).
            modelo: id do modelo; vazio usa o padrao.
            comandos_permitidos: quando nao esta vazio, o pedido deixa claro o que o
                senhor ja aprovou.
            ferramentas_permitidas: ferramentas liberadas nesta rodada.

        Returns:
            A sessao do agente recem-criada.

        Raises:
            MotorIndisponivel: o Orca nao aceitou a criacao do terminal.
        """
        executavel = binario_claude(ambiente)
        if executavel is None:
            raise MotorIndisponivel("Não achei o Claude Opus 5.5 neste computador, senhor.")
        modelo_final = modelo or self.modelo
        if comandos_permitidos:
            pedido = self._pedido_com_escopo(pedido, comandos_permitidos)
        comando = [
            executavel,
            "-p",
            pedido,
            "--output-format",
            "json",
            "--permission-mode",
            "default",
            "--permission-prompts",
            "none",
            "--model",
            modelo_final,
        ]
        if ferramentas_permitidas:
            comando += ["--allowedTools", ",".join(ferramentas_permitidas)]
        # O Orca recusa um seletor vazio: sem worktree, ele usa o da sessão ativa.
        if not worktree:
            worktree = "active"
        worktree = seletor_orca(worktree)
        # O terminal remoto e Unix; o local usa PowerShell para manter o comportamento
        # existente. O arquivo remoto e lido por uma segunda chamada no mesmo ambiente.
        remoto = bool(ambiente)
        destino = self._arquivo_resultado()
        destino_remoto = ""
        if remoto:
            # No host remoto o arquivo vive no shell remoto: o nome tem que ser unico
            # por tarefa, para duas delegacoes nao brigarem pelo mesmo arquivo.
            destino_remoto = f"/tmp/jarvis-agente-{uuid.uuid4().hex}.json"
        else:
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.unlink(missing_ok=True)
        # O "&" e' o operador de chamada do PowerShell: sem ele, o caminho entre aspas
        # quebra quando o Orca injeta o --plugin-dir. No Linux, ``~`` precisa ficar
        # sem aspas para expandir no shell remoto.
        if remoto:
            # ``$HOME`` expande no shell remoto; nao use shlex.quote no executavel.
            linha = executavel + " " + " ".join(shlex.quote(parte) for parte in comando[1:])
        else:
            # No PowerShell, um argumento com aspas precisa de aspas DUPLAS por dentro
            # (o & e' o operador de chamada, e o --plugin-dir do Orca injeta aspas).
            linha = "& " + " ".join(_arg_powershell(parte) for parte in comando)
        if remoto:
            # Terminal Unix: ``Out-File`` nao existe no Linux. O marcador evita ler o
            # arquivo enquanto o processo ainda o grava.
            linha += f" > {shlex.quote(destino_remoto)} 2>/dev/null; echo JARVIS_FIM"
        else:
            caminho = str(destino).replace("\\", "\\\\")
            linha += f' | Out-File -FilePath "{caminho}" -Encoding utf8'
        dados = self._roda(
            [
                "terminal",
                "create",
                "--worktree",
                worktree,
                "--title",
                "jarvis-tarefa",
                "--command",
                linha,
                "--json",
            ],
            ambiente=ambiente,
        )
        terminal = (dados.get("result") or {}).get("terminal") or {}
        handle = str(terminal.get("handle") or "")
        if not handle:
            raise MotorIndisponivel("o Orca não devolveu o terminal do agente")
        logger.info("terminal do agente criado: %s (pasta %s)", handle, worktree)
        return SessaoAgente(
            handle=handle,
            worktree=worktree,
            destino=ambiente or "local",
            ambiente=ambiente,
            modelo=modelo_final,
            modo="terminal",
            arquivo_resultado=destino if not remoto else None,
            arquivo_resultado_remoto=destino_remoto,
            marcador_remoto="JARVIS_FIM" if remoto else "",
        )

    @staticmethod
    def _arquivo_resultado() -> Path:
        """O arquivo temporario onde o agente deixa o JSON do resultado."""
        return Path(tempfile.gettempdir()) / "jarvis-agente-resultado.json"

    def le_terminal(self, sessao: SessaoAgente) -> tuple[str, str] | None:
        """Le a saida do terminal do agente e remonta o JSON do resultado.

        O terminal quebra a linha do JSON em varias linhas; aqui o codigo junta tudo e
        procura o objeto que comeca em ``{"duration_api_ms"``.

        Returns:
            ``(texto, estado)`` ou None se ainda nao ha resultado.
        """
        js = self._json_do_terminal(sessao)
        if js is None:
            return None
        sessao.estado = "done"
        return (str(js.get("result") or "").strip(), "done")

    def _json_do_terminal(self, sessao: SessaoAgente) -> dict[str, object] | None:
        """Le o JSON do agente (arquivo local ou arquivo remoto via Orca)."""
        arquivo = sessao.arquivo_resultado
        if arquivo is not None:
            js = self._json_do_arquivo(arquivo)
            if js is not None:
                return js
        if not sessao.handle:
            return None
        try:
            dados = self._roda(
                ["terminal", "read", "--terminal", sessao.handle, "--limit", "1000", "--json"],
                ambiente=sessao.ambiente,
            )
        except MotorIndisponivel:
            return None
        terminal = (dados.get("result") or {}).get("terminal") or {}
        linhas = terminal.get("tail") or []
        texto = "\n".join(str(linha) for linha in linhas)
        if sessao.marcador_remoto and sessao.marcador_remoto not in texto:
            return None
        if sessao.arquivo_resultado_remoto and not sessao.arquivo_remoto_enviado:
            try:
                self._roda(
                    [
                        "terminal",
                        "send",
                        "--terminal",
                        sessao.handle,
                        "--text",
                        f"cat {shlex.quote(sessao.arquivo_resultado_remoto)}",
                        "--enter",
                        "--json",
                    ],
                    ambiente=sessao.ambiente,
                )
                sessao.arquivo_remoto_enviado = True
                dados = self._roda(
                    [
                        "terminal",
                        "read",
                        "--terminal",
                        sessao.handle,
                        "--limit",
                        "1000",
                        "--json",
                    ],
                    ambiente=sessao.ambiente,
                )
                terminal = (dados.get("result") or {}).get("terminal") or {}
                linhas = terminal.get("tail") or []
                texto = "\n".join(str(linha) for linha in linhas)
            except MotorIndisponivel:
                return None
        # A saida de ``cat`` pode vir precedida pelo prompt e por eco do comando.
        # Procura o inicio do JSON, sem depender de uma chave especifica.
        inicio = texto.find("{")
        if inicio < 0:
            return None
        pedaco = texto[inicio:]
        # O terminal pode ter quebrado o JSON no meio: tenta fechar o objeto.
        for fim in range(len(pedaco), 0, -1):
            if pedaco[fim - 1] != "}":
                continue
            try:
                js = json.loads(pedaco[:fim])
            except ValueError:
                continue
            if isinstance(js, dict) and "result" in js:
                return js
        return None

    @staticmethod
    def _json_do_arquivo(arquivo: Path) -> dict[str, object] | None:
        """Le o JSON do agente do arquivo (quando ele ja terminou de escrever)."""
        try:
            if not arquivo.is_file() or arquivo.stat().st_size < 10:
                return None
            dados = json.loads(arquivo.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        return dados if isinstance(dados, dict) and "result" in dados else None

    def _bloqueios_do_terminal(self, sessao: SessaoAgente) -> list[dict[str, str]]:
        """Os bloqueios de permissao da rodada do agente (lidos do JSON do terminal)."""
        js = self._json_do_terminal(sessao)
        if js is None:
            return []
        return self._resultado_do_json(js).bloqueios

    # ------------------------------------------------------------------ acompanhamento
    def acompanha(
        self,
        sessao: SessaoAgente,
        *,
        ao_terminar: object = None,
    ) -> ResultadoTarefa:
        """Espera o agente terminar e devolve o resultado.

        Args:
            sessao: a sessao em andamento.
            ao_terminar: callback opcional (recebe a sessao) chamado a cada rodada
                de leitura; serve para a interface mostrar o que esta acontecendo.

        Returns:
            O resultado da tarefa.
        """
        prazo = time.monotonic() + self.tempo_maximo_s
        while time.monotonic() < prazo:
            leitura = self.le(sessao)
            if leitura is None:
                time.sleep(INTERVALO_LEITURA_S)
                continue
            texto, estado = leitura
            sessao.estado = estado
            if texto:
                sessao.resultado = texto
            if ao_terminar is not None:
                try:
                    ao_terminar(sessao)  # type: ignore[operator]
                except Exception:  # noqa: BLE001 - a interface nunca derruba o motor
                    logger.debug("o aviso de andamento falhou", exc_info=True)
            if estado == "done":
                bloqueios = self._bloqueios_do_terminal(sessao)
                sessao.bloqueios = bloqueios
                return ResultadoTarefa(
                    ok=not bloqueios,
                    texto=sessao.resultado,
                    sessao=sessao,
                    comandos=[b["comando"] for b in bloqueios if b.get("comando")],
                    bloqueios=bloqueios,
                )
            time.sleep(INTERVALO_LEITURA_S)
        logger.warning("a tarefa passou do prazo (%.0f s)", self.tempo_maximo_s)
        return ResultadoTarefa(
            ok=False,
            texto=(
                "A tarefa passou do tempo que eu esperava, senhor. O agente continua "
                "trabalhando no terminal do Orca; posso acompanhar ou deixar por aí."
            ),
            sessao=sessao,
        )

    def le(self, sessao: SessaoAgente) -> tuple[str, str] | None:
        """Le a conversa do agente.

        Returns:
            ``(texto, estado)`` ou None se a leitura falhou (a sessao dormiu).
        """
        if sessao.modo == "terminal":
            return self.le_terminal(sessao)
        if not sessao.orca_session_id:
            # O agente terminal so ganha id quando reporta: tenta achar pela janela.
            sessao.orca_session_id = self._procura_sessao(
                worktree=sessao.worktree, ambiente=sessao.ambiente, pane_key=sessao.pane_key
            )
            if not sessao.orca_session_id:
                return None
        try:
            dados = self._roda(
                ["agent", "read", sessao.orca_session_id, "--limit", "40", "--json"],
                ambiente=sessao.ambiente,
            )
        except MotorIndisponivel:
            return None
        resultado = dados.get("result") or {}
        estado = str(resultado.get("state") or "working")
        entradas = resultado.get("entries") or []
        partes: list[str] = []
        for entrada in entradas:
            if not isinstance(entrada, dict):
                continue
            if entrada.get("role") != "assistant":
                continue
            texto = str(entrada.get("text") or "").strip()
            if texto:
                partes.append(texto)
        return ("\n\n".join(partes).strip(), estado)

    def fecha(self, sessao: SessaoAgente) -> bool:
        """Fecha o terminal do agente (o trabalho ja terminou ou foi cancelado)."""
        if not sessao.handle:
            return False
        try:
            self._roda(
                ["terminal", "close", "--terminal", sessao.handle, "--json"],
                ambiente=sessao.ambiente,
            )
        except MotorIndisponivel:
            logger.warning("nao consegui fechar o terminal %s", sessao.handle)
            return False
        logger.info("terminal do agente fechado: %s", sessao.handle)
        return True

    def roda_ssh(
        self,
        pedido: str,
        *,
        host: str,
        pasta: str,
        modelo: str = "",
        timeout: float = TEMPO_COMANDO_S,
        comandos_permitidos: list[str] | None = None,
        ferramentas_permitidas: list[str] | None = None,
    ) -> ResultadoTarefa:
        """Roda o agente por SSH direto e devolve o JSON, sem abrir terminal no Orca.

        A tarefa e o prompt vao como argumentos de ``ssh``. O shell remoto recebe um
        comando criado pelo agente, nunca texto concatenado pelo Jarvis alem desses
        argumentos citados por ``shlex``.
        """
        executavel = REMOTE_CLAUDE_SHELL
        modelo_final = modelo or self.modelo
        if comandos_permitidos:
            pedido = self._pedido_com_escopo(pedido, comandos_permitidos)
        comando = [
            executavel,
            "-p",
            pedido,
            "--output-format",
            "json",
            "--permission-mode",
            "default",
            "--permission-prompts",
            "none",
            "--model",
            modelo_final,
        ]
        if ferramentas_permitidas:
            comando += ["--allowedTools", ",".join(ferramentas_permitidas)]
        remoto = "cd " + ("$HOME" if pasta == "$HOME" else shlex.quote(pasta)) + " && "
        remoto += comando[0] + " "
        remoto += " ".join(shlex.quote(parte) for parte in comando[1:])
        try:
            concluido = subprocess.run(
                [self._ssh, host, remoto],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            raise MotorIndisponivel(
                "O agente remoto passou do tempo que eu esperava, senhor."
            ) from None
        except OSError as erro:
            raise MotorIndisponivel(f"Não consegui abrir SSH para {host}: {erro}") from erro
        dados = self._json_da_saida(concluido.stdout)
        if dados is None:
            erro = (concluido.stderr or "").strip()
            detalhe = f" ({erro[:160]})" if erro else ""
            raise MotorIndisponivel(f"O agente remoto não devolveu uma resposta{detalhe}.")
        resultado = self._resultado_do_json(dados)
        resultado.sessao = SessaoAgente(destino=host, ambiente=host, modo="direto")
        return resultado

    def roda_direto(
        self,
        pedido: str,
        *,
        pasta: str,
        modelo: str = "",
        timeout: float = TEMPO_COMANDO_S,
        comandos_permitidos: list[str] | None = None,
        ferramentas_permitidas: list[str] | None = None,
    ) -> ResultadoTarefa:
        """Roda o agente numa chamada avulsa (sem terminal no Orca).

        O agente sai em modo nao interativo (``-p``), o que pulou o dialogo de
        confianca de pasta, e devolve JSON com o resultado e os bloqueios.

        Args:
            pedido: o enunciado da tarefa.
            pasta: pasta de trabalho (o agente roda nela).
            modelo: id do modelo; vazio usa o padrao.
            timeout: tempo maximo do comando, em segundos.
            comandos_permitidos: quando nao esta vazio, o pedido deixa claro o que o
                senhor ja aprovou.
            ferramentas_permitidas: ferramentas liberadas nesta rodada (o CLI so
                aceita o nome exato da ferramenta).

        Returns:
            O resultado da tarefa (com os bloqueios, se houve).
        """
        executavel = binario_claude()
        if executavel is None:
            raise MotorIndisponivel("Não achei o Claude Opus 5.5 neste computador, senhor.")
        modelo_final = modelo or self.modelo
        if comandos_permitidos:
            pedido = self._pedido_com_escopo(pedido, comandos_permitidos)
        comando = [
            executavel,
            "-p",
            pedido,
            "--output-format",
            "json",
            "--permission-mode",
            "default",
            "--permission-prompts",
            "none",
            "--model",
            modelo_final,
        ]
        if ferramentas_permitidas:
            # O CLI aceita o nome exato da ferramenta ("Write", "Bash"); padroes com
            # caminho ou comando nao sao interpretados (verificado no binario).
            comando += ["--allowedTools", ",".join(ferramentas_permitidas)]
        ambiente = dict(os.environ)
        ambiente.setdefault("CI", "1")  # stdout nao e TTY: pula o dialogo de confianca
        try:
            concluido = subprocess.run(
                comando,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                cwd=pasta,
                env=ambiente,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            raise MotorIndisponivel("O agente passou do tempo que eu esperava, senhor.") from None
        except OSError as erro:
            raise MotorIndisponivel(f"Não consegui rodar o agente: {erro}") from erro
        dados = self._json_da_saida(concluido.stdout)
        if dados is None:
            raise MotorIndisponivel("O agente não devolveu uma resposta que eu entendesse.")
        return self._resultado_do_json(dados)

    @staticmethod
    def _json_da_saida(saida: str) -> dict[str, object] | None:
        """Pega o JSON da saida do agente (pode vir precedido de aviso)."""
        texto = (saida or "").strip()
        inicio = texto.find("{")
        if inicio < 0:
            return None
        try:
            dados = json.loads(texto[inicio:])
        except ValueError:
            return None
        return dados if isinstance(dados, dict) else None

    @staticmethod
    def _resultado_do_json(dados: dict[str, object]) -> ResultadoTarefa:
        """Transforma o JSON do agente em resultado de tarefa."""
        texto = str(dados.get("result") or "").strip()
        bloqueios = dados.get("permission_denials")
        lista_bloqueios: list[dict[str, str]] = []
        if isinstance(bloqueios, list):
            for item in bloqueios:
                if not isinstance(item, dict):
                    continue
                lista_bloqueios.append(
                    {
                        "ferramenta": str(item.get("tool_name") or ""),
                        "comando": _descreve_bloqueio(item),
                    }
                )
        erro = dados.get("is_error")
        return ResultadoTarefa(
            ok=not lista_bloqueios and erro is not True,
            texto=texto,
            comandos=[b["comando"] for b in lista_bloqueios if b["comando"]],
            bloqueios=lista_bloqueios,
        )
