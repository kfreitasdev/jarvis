"""Testes do motor de tarefas e da memoria dos projetos (pacote ``jarvis.projetos``).

O que estes testes garantem:
- **sem projeto resolvido, nada e encaminhado** (a regra que atravessa o pacote);
- o cofre NUNCA sobrescreve uma nota existente: so acrescenta;
- o indice tem uma linha por projeto;
- a acao bloqueada pelo agente so segue depois do "Sim" do senhor;
- as permissoes novas (``terminais``, ``observatorio``, ``vps``) sao checadas na hora.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.projetos.cofre import (
    NOTA_CONTEXTO,
    NOTA_DECISOES,
    NOTA_TAREFAS,
    Cofre,
    ProjetoNaoEncontrado,
)
from jarvis.projetos.destino import Destino, destino_do_texto, linhas_do_destino
from jarvis.projetos.motor import (
    MARCADOR_FIM,
    Motor,
    MotorIndisponivel,
    ResultadoTarefa,
    SessaoAgente,
)
from jarvis.projetos.projeto import MSG_COFRE_AUSENTE, ServicoProjetos, fala_do_agente

TUDO = {
    "arquivos": "ler_gravar_excluir",
    "apps": True,
    "internet": True,
    "email": True,
    "outros_drives": True,
    "terminais": True,
    "observatorio": True,
    "vps": True,
}


@pytest.fixture
def cofre(tmp_path: Path) -> Cofre:
    """Cofre vazio num diretorio temporario."""
    base = tmp_path / "cofre"
    (base / "Projetos").mkdir(parents=True)
    return Cofre(base)


# ================================================================== cofre
def test_cofre_vazio_nao_tem_projetos(cofre: Cofre) -> None:
    assert cofre.existe is True
    assert cofre.lista_projetos() == []
    assert cofre.le_indice() == ""


def test_criar_projeto_cria_as_tres_notas(cofre: Cofre) -> None:
    projeto = cofre.cria_projeto("equipe-dados", contexto="Monorepo de dados.")
    assert projeto.nome == "equipe-dados"
    for arquivo in (NOTA_CONTEXTO, NOTA_DECISOES, NOTA_TAREFAS):
        assert (projeto.pasta / arquivo).is_file()


def test_nota_existente_nao_e_sobrescrita(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    destino = cofre.pasta_projetos / "jarvis" / NOTA_CONTEXTO
    destino.write_text("# jarvis\n\nconteudo importante\n", encoding="utf-8")
    cofre.cria_projeto("jarvis", contexto="outro texto")
    texto = destino.read_text(encoding="utf-8")
    assert "conteudo importante" in texto
    assert "outro texto" in texto  # acrescentou, nao substituiu


def test_acrescentar_anexa_e_nao_apaga(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    cofre.acrescenta("jarvis", NOTA_DECISOES, "primeira decisao")
    cofre.acrescenta("jarvis", NOTA_DECISOES, "segunda decisao")
    texto = (cofre.pasta_projetos / "jarvis" / NOTA_DECISOES).read_text(encoding="utf-8")
    assert "primeira decisao" in texto and "segunda decisao" in texto


def test_acrescentar_em_nota_fora_da_lista_recusa(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    assert cofre.acrescenta("jarvis", "Secreto.md", "vazando") is False
    assert not (cofre.pasta_projetos / "jarvis" / "Secreto.md").exists()


def test_acrescentar_em_projeto_inexistente_nao_cria_pasta(cofre: Cofre) -> None:
    assert cofre.acrescenta("nao-existe", NOTA_TAREFAS, "x") is False
    assert not (cofre.pasta_projetos / "nao-existe").exists()


def test_projeto_inexistente_levanta(cofre: Cofre) -> None:
    with pytest.raises(ProjetoNaoEncontrado):
        cofre.projeto("nao-existe")


@pytest.mark.parametrize("nome", ["../fora", "a/b", "c:", "", "  ", ".."])
def test_nome_invalido_recusado(cofre: Cofre, nome: str) -> None:
    with pytest.raises(ValueError):
        cofre.cria_projeto(nome)


def test_indice_tem_uma_linha_por_projeto(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    cofre.cria_projeto("equipe-dados")
    cofre.atualiza_indice()
    texto = cofre.le_indice()
    assert "| jarvis |" in texto
    assert "| equipe-dados |" in texto


def test_indice_atualizado_quando_registra_tarefa(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    cofre.registra_tarefa(
        "jarvis",
        pedido="arrumar o bug",
        resultado="pronto",
        destino="local",
        agora=datetime(2026, 12, 13, 10, 30),
    )
    tarefas = (cofre.pasta_projetos / "jarvis" / NOTA_TAREFAS).read_text(encoding="utf-8")
    assert "2026-12-13" in tarefas
    assert "arrumar o bug" in tarefas
    assert "pronto" in tarefas
    assert "| jarvis |" in cofre.le_indice()


def test_registro_guarda_comandos_e_destino(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    cofre.registra_tarefa(
        "jarvis",
        pedido="rodar os testes",
        resultado="passaram",
        destino="vps-claude",
        comandos="pytest -q",
        agente="sessao-1",
    )
    tarefas = (cofre.pasta_projetos / "jarvis" / NOTA_TAREFAS).read_text(encoding="utf-8")
    assert "vps-claude" in tarefas
    assert "pytest -q" in tarefas
    assert "sessao-1" in tarefas


def test_busca_acha_por_texto_e_por_titulo(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis", contexto="palavra-secreta dentro")
    achadas = cofre.busca("palavra-secreta")
    assert achadas and achadas[0].caminho.name == NOTA_CONTEXTO
    assert cofre.busca("Contexto")  # pelo nome do arquivo
    assert cofre.busca("equipe-dados") == []  # projeto que nao existe
    assert cofre.busca("") == []


def test_cofre_inexistente_nao_cria_pasta(tmp_path: Path) -> None:
    base = tmp_path / "nao-existe"
    cofre = Cofre(base)
    assert cofre.existe is False
    assert cofre.lista_projetos() == []
    assert cofre.atualiza_indice() is False
    assert not base.exists()  # NAO criou nada


def test_destino_le_metadados_orca_e_ssh() -> None:
    destino = destino_do_texto(
        "## Execucao\n- **Ambiente Orca:** vps-claude\n- **Host:** vps-claude\n"
        "- **Pasta:** /home/claude/paperclip\n- **Transporte:** orca"
    )
    assert destino == Destino(
        host="vps-claude",
        ambiente="vps-claude",
        pasta="/home/claude/paperclip",
        transporte="orca",
    )
    assert destino.remoto is True
    assert destino.usa_orca is True
    assert "Pasta" in linhas_do_destino(destino)


def test_destino_sem_metadados_e_local() -> None:
    destino = destino_do_texto("# Jarvis\n\nProjeto local.")
    assert destino.local is True
    assert destino.rotulo() == "nesta maquina"


def test_binario_remoto_nao_depende_do_path_local() -> None:
    from jarvis.projetos.motor import REMOTE_CLAUDE_SHELL, binario_claude

    assert binario_claude("vps-claude") == REMOTE_CLAUDE_SHELL


def test_seletor_orca_com_pasta_comum() -> None:
    from jarvis.projetos.motor import seletor_orca

    assert seletor_orca("C:/repos/equipe-dados") == "path:C:/repos/equipe-dados"
    assert seletor_orca("/home/claude/paperclip") == "path:/home/claude/paperclip"
    assert seletor_orca("") == "active"
    assert seletor_orca("path:/home/x") == "path:/home/x"


def test_lanca_usa_o_agente_do_orca_em_surface_terminal() -> None:
    """O terminal abre com o agente JA rodando (nao um shell com comando avulso)."""
    from jarvis.projetos.motor import Motor

    motor = Motor(orca="orca-falso")
    pedidos: list[list[str]] = []

    def roda(argumentos: list[str], **kwargs: Any) -> dict[str, Any]:
        pedidos.append(argumentos)
        return {"result": {"outcome": {"kind": "terminal", "handle": "h1", "paneKey": "p1"}}}

    motor._roda = roda  # type: ignore[method-assign]
    sessao = motor.lanca("faça algo", worktree="C:/repos/x")
    argumentos = pedidos[0]
    assert argumentos[:2] == ["agent", "launch"]
    assert "--surface" in argumentos
    assert argumentos[argumentos.index("--surface") + 1] == "terminal"
    assert sessao.pane_key == "p1"
    assert sessao.modo == "orca"


def test_procura_sessao_so_devolve_o_agente_da_janela() -> None:
    """Sem casamento pela janela, a leitura poderia trazer a resposta de outro agente."""
    from jarvis.projetos.motor import Motor

    motor = Motor(orca="orca-falso")

    def roda(argumentos: list[str], **kwargs: Any) -> dict[str, Any]:
        return {
            "result": {
                "agents": [
                    {"orcaSessionId": "outro", "paneKey": "janela-outra"},
                    {"orcaSessionId": "nosso", "paneKey": "janela-nossa"},
                ]
            }
        }

    motor._roda = roda  # type: ignore[method-assign]
    achada = motor._procura_sessao(  # noqa: SLF001 - metodo interno a testar
        worktree="C:/repos/x", ambiente="", pane_key="janela-nossa"
    )
    assert achada == "nosso"
    # A janela do agente novo ainda nao reportou: nao vale adivinhar.
    assert (
        motor._procura_sessao(  # noqa: SLF001
            worktree="C:/repos/x", ambiente="", pane_key="janela-nova"
        )
        == ""
    )


def test_motor_sem_orca_avisa() -> None:
    motor = Motor(orca="orca-que-nao-existe")
    with pytest.raises(MotorIndisponivel):
        motor.lanca("faça algo", worktree="path:/tmp")


def test_json_do_agente_vira_resultado() -> None:
    dados = {
        "result": "pronto, senhor",
        "is_error": False,
        "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}],
    }
    resultado = Motor._resultado_do_json(dados)  # noqa: SLF001 - metodo interno a testar
    assert resultado.ok is False
    assert resultado.bloqueios[0]["comando"] == "rm -rf build"


def test_json_do_agente_sem_bloqueio_e_ok() -> None:
    resultado = Motor._resultado_do_json({"result": "tudo certo"})  # noqa: SLF001
    assert resultado.ok is True
    assert resultado.texto == "tudo certo"


def test_fala_do_agente_tira_o_marcador() -> None:
    assert fala_do_agente(f"resumo do trabalho\n\n{MARCADOR_FIM}") == "resumo do trabalho"
    assert fala_do_agente("") == ""


def test_execucao_ssh_usada_sem_ambiente_orca(cofre: Cofre) -> None:
    cofre.cria_projeto(
        "paperclip",
        contexto="## Execucao\n- **Host:** vps-claude\n- **Pasta:** /home/claude/paperclip\n",
    )
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("rode os testes", projeto="paperclip")
    assert orcamento is not None
    resultado = servico.executa(orcamento)
    assert resultado.ok is True
    assert motor.lancados[0][1] == "/home/claude/paperclip"


def test_orcamento_liga_nota_ao_destino_remoto(cofre: Cofre) -> None:
    cofre.cria_projeto(
        "paperclip",
        contexto=(
            "## Execucao\n- **Ambiente Orca:** vps-claude\n- **Pasta:** /home/claude/paperclip\n"
        ),
    )
    servico = _servico(cofre, _MotorFalso())
    orcamento = servico.resolve("rode os testes", projeto="paperclip")
    assert orcamento is not None
    assert orcamento.ambiente == "vps-claude"
    assert orcamento.worktree == "/home/claude/paperclip"
    assert orcamento.destino == "vps-claude (/home/claude/paperclip)"


# ================================================================== servico
class _MotorFalso:
    """Motor de mentira: nao chama o Orca nem o agente."""

    def __init__(self, resultado: ResultadoTarefa | None = None) -> None:
        self.resultado = resultado or ResultadoTarefa(ok=True, texto="feito")
        self.lancados: list[tuple[str, str]] = []
        self.orca_ond = True

    def orca_disponivel(self) -> bool:
        return self.orca_ond

    def lanca(self, pedido: str, **kwargs: Any) -> SessaoAgente:
        if kwargs.get("comandos_permitidos"):
            pedido = f"{pedido}\n\n{', '.join(kwargs['comandos_permitidos'])}"
        self.lancados.append((pedido, kwargs.get("worktree", "")))
        return SessaoAgente(orca_session_id="s1", handle="h1")

    def acompanha(self, sessao: SessaoAgente, **_k: Any) -> ResultadoTarefa:
        return self.resultado

    def roda_ssh(self, pedido: str, **kwargs: Any) -> ResultadoTarefa:
        if kwargs.get("comandos_permitidos"):
            pedido = f"{pedido}\n\n{', '.join(kwargs['comandos_permitidos'])}"
        self.lancados.append((pedido, kwargs.get("pasta", "")))
        return self.resultado

    def roda_direto(self, pedido: str, **kwargs: Any) -> ResultadoTarefa:
        if kwargs.get("comandos_permitidos"):
            pedido = f"{pedido}\n\n{', '.join(kwargs['comandos_permitidos'])}"
        self.lancados.append((pedido, kwargs.get("pasta", "")))
        return self.resultado


def _servico(cofre: Cofre, motor: Any, **kwargs: Any) -> ServicoProjetos:
    return ServicoProjetos(cofre, motor, permissoes_atuais=lambda: dict(TUDO), **kwargs)


def test_sem_projeto_confirmado_nada_e_encaminhado(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("arrume o bug", projeto="nao-existe")
    assert orcamento is None
    assert motor.lancados == []


def test_projeto_confirmado_vai_para_o_agente(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("arrume o bug", projeto="jarvis")
    assert orcamento is not None
    assert orcamento.projeto == "jarvis"
    assert motor.lancados == []  # so resolveu; quem chama e' o executa()


def test_executa_manda_o_pedido_e_registra(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("arrume o bug", projeto="jarvis")
    resultado = servico.executa(orcamento)
    assert resultado.ok is True
    assert resultado.fala == "feito"
    assert resultado.registrado is True
    assert len(motor.lancados) == 1
    assert "arrume o bug" in motor.lancados[0][0]
    tarefas = (cofre.pasta_projetos / "jarvis" / NOTA_TAREFAS).read_text(encoding="utf-8")
    assert "arrume o bug" in tarefas


def test_executa_sem_permissao_de_terminal_e_recusado(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = ServicoProjetos(
        cofre,
        motor,
        permissoes_atuais=lambda: {"arquivos": "ler_gravar_excluir"},
    )
    orcamento = servico.resolve("arrume o bug", projeto="jarvis")
    resultado = servico.executa(orcamento)
    assert resultado.ok is False
    assert "desligada nas permissões" in resultado.fala
    assert motor.lancados == []


def test_executa_sem_memoria_do_obsidian_e_recusado(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = ServicoProjetos(
        cofre,
        motor,
        permissoes_atuais=lambda: {**TUDO, "observatorio": False},
    )
    orcamento = servico.resolve("arrume o bug", projeto="jarvis")
    resultado = servico.executa(orcamento)
    assert resultado.ok is False
    assert "Obsidian" in resultado.fala
    assert motor.lancados == []


def test_executa_remoto_precisa_da_permissao_de_vps(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = ServicoProjetos(
        cofre,
        motor,
        permissoes_atuais=lambda: {**TUDO, "vps": False},
    )
    orcamento = servico.resolve("arrume o bug", projeto="jarvis")
    orcamento.ambiente = "vps-claude"
    resultado = servico.executa(orcamento)
    assert resultado.ok is False
    assert "hosts remotos" in resultado.fala
    assert motor.lancados == []


def test_transporte_ssh_vence_o_ambiente_orca(cofre: Cofre) -> None:
    cofre.cria_projeto(
        "paperclip",
        contexto=(
            "## Execucao\n"
            "- **Ambiente Orca:** vps-claude\n"
            "- **Host:** vps-claude\n"
            "- **Pasta:** /home/claude/paperclip\n"
            "- **Transporte:** ssh\n"
        ),
    )
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("rode os testes", projeto="paperclip")
    assert orcamento is not None
    servico.executa(orcamento)
    # Com transporte SSH, o motor vai por SSH (mesmo com ambiente Orca declarado).
    assert motor.lancados[0][1] == "/home/claude/paperclip"


def test_projeto_local_com_pasta_roda_na_local(cofre: Cofre) -> None:
    cofre.cria_projeto("paperclip", contexto="## Execucao\n- **Pasta:** /home/claude/paperclip\n")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("rode os testes", projeto="paperclip")
    assert orcamento is not None
    resultado = servico.executa(orcamento)
    assert resultado.ok is True
    assert motor.lancados[0][1] == "/home/claude/paperclip"


def test_acao_bloqueada_nao_refaz_quando_o_senhor_diz_nao(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso(
        ResultadoTarefa(
            ok=False,
            texto="bloqueado",
            bloqueios=[{"ferramenta": "Bash", "comando": "rm -rf build"}],
        )
    )
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("limpe o build", projeto="jarvis")
    perguntas: list[str] = []
    resultado = servico.executa(orcamento, confirm=lambda t, m: perguntas.append(m) or False)
    assert resultado.ok is False
    assert len(perguntas) == 1
    assert "rm -rf build" in perguntas[0]
    assert len(motor.lancados) == 1  # rodou uma vez (a que bloqueou); nao refez
    assert orcamento.comandos_permitidos == []  # nada foi aprovado


def test_acao_bloqueada_roda_de_novo_quando_aprovada(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso(
        ResultadoTarefa(
            ok=False,
            texto="bloqueado",
            bloqueios=[{"ferramenta": "Bash", "comando": "rm -rf build"}],
        )
    )
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("limpe o build", projeto="jarvis")
    servico.executa(orcamento, confirm=lambda t, m: True)
    # A segunda rodada usa o mesmo motor de mentira (que devolve o bloqueio de novo),
    # mas o pedido de fato foi refeito com o escopo aprovado.
    assert len(motor.lancados) == 2
    assert "rm -rf build" in motor.lancados[1][0]
    assert orcamento.comandos_permitidos == ["rm -rf build"]
    # O CLI do agente so libera a FERRAMENTA inteira: e' isso que vai no --allowedTools.
    assert orcamento.ferramentas_liberadas == ["Bash"]


def test_ferramenta_liberada_e_a_do_bloqueio(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso(
        ResultadoTarefa(
            ok=False,
            texto="bloqueado",
            bloqueios=[{"ferramenta": "Write", "comando": "escrever o arquivo a.txt"}],
        )
    )
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("crie o arquivo", projeto="jarvis")
    servico.executa(orcamento, confirm=lambda t, m: True)
    assert orcamento.ferramentas_liberadas == ["Write"]
    # A ferramenta liberada vai para a chamada do agente.
    assert motor.lancados[1][0]  # o pedido foi refeito com o escopo


def test_ferramenta_desconhecida_nao_e_liberada(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso(
        ResultadoTarefa(
            ok=False,
            texto="bloqueado",
            bloqueios=[{"ferramenta": "FerramentaInventada", "comando": "x"}],
        )
    )
    servico = _servico(cofre, motor)
    orcamento = servico.resolve("faça algo", projeto="jarvis")
    servico.executa(orcamento, confirm=lambda t, m: True)
    assert orcamento.ferramentas_liberadas == []


def test_cofre_ausente_avisa_sem_executar(tmp_path: Path) -> None:
    cofre = Cofre(tmp_path / "nao-existe")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    from jarvis.config import Settings
    from jarvis.tools.projeto_tools import ProjetoTools

    ferramenta = ProjetoTools(Settings(api_key="x"), servico)
    saida = ferramenta.delegar_tarefa("arrume o bug")
    assert MSG_COFRE_AUSENTE in saida
    assert motor.lancados == []


def test_ferramenta_pergunta_o_projeto_quando_falta(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    from jarvis.config import Settings
    from jarvis.tools.projeto_tools import ProjetoTools

    ferramenta = ProjetoTools(Settings(api_key="x"), servico)
    saida = ferramenta.delegar_tarefa("arrume o bug")
    assert "jarvis" in saida
    assert motor.lancados == []  # perguntou, nao executou


def test_ferramenta_registra_projeto_novo(cofre: Cofre) -> None:
    from jarvis.config import Settings
    from jarvis.tools.projeto_tools import ProjetoTools

    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    ferramenta = ProjetoTools(Settings(api_key="x"), servico)
    saida = ferramenta.registrar_projeto("paperclip", "Projeto novo.", "C:/repos/paperclip")
    assert "paperclip" in saida
    assert cofre.lista_projetos() == ["paperclip"]
    contexto = (cofre.pasta_projetos / "paperclip" / NOTA_CONTEXTO).read_text(encoding="utf-8")
    assert "C:/repos/paperclip" in contexto


def test_ferramenta_executa_com_o_projeto_confirmado(cofre: Cofre) -> None:
    cofre.cria_projeto("jarvis")
    motor = _MotorFalso()
    servico = _servico(cofre, motor)
    from jarvis.config import Settings
    from jarvis.tools.projeto_tools import ProjetoTools

    ferramenta = ProjetoTools(Settings(api_key="x"), servico)
    saida = ferramenta.delegar_tarefa("arrume o bug", "jarvis")
    assert "feito" in saida
    assert len(motor.lancados) == 1
