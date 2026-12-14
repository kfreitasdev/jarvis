"""Destino de uma tarefa: onde o agente vai trabalhar.

O destino fica na **nota de contexto do projeto** (``Projetos/<projeto>/Contexto.md``),
que e' a memoria do projeto: e' o proprio senhor que escreve la, e o Jarvis so le.

Formato aceito (linhas de lista do Markdown, com ou sem negrito)::

    ## Execucao
    - **Host:** vps-claude
    - **Ambiente Orca:** vps-claude
    - **Pasta:** /home/claude/paperclip

Tres nomes:

- **Host**: apelido do SSH (``~/.ssh/config``) - o caminho por SSH direto;
- **Ambiente Orca**: ambiente do Orca remoto (``orca --environment <id>``);
- **Pasta**: onde o agente trabalha dentro do host.

Com **Ambiente Orca**, o trabalho acontece num terminal do Orca (o senhor ve na tela).
Com so **Host**, o trabalho acontece por SSH direto (sem terminal do Orca).
Sem os dois, o trabalho acontece nesta maquina.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["Destino", "destino_do_texto", "linhas_do_destino"]

# Chave -> atributo do destino. O texto da chave e' normalizado (minusculas, sem acento
# de formatacao), por isso "Ambiente Orca" e "ambiente" caem no mesmo campo.
_CAMPOS: dict[str, str] = {
    "host": "host",
    "ambiente": "ambiente",
    "ambiente orca": "ambiente",
    "pasta": "pasta",
    "worktree": "pasta",
    "transporte": "transporte",
}

# "**Host:** vps-claude", "- Host: vps-claude", "*Ambiente Orca*: 1.2.3.4"
_LINHA = re.compile(r"^\s*[-*+]?\s*(?P<chave>[^:]{3,40}):\s*(?P<valor>.+?)\s*$")

# Transporte aceito: "orca" (terminal no Orca) ou "ssh" (SSH direto).
TRANSPORTES = ("orca", "ssh")


@dataclass(frozen=True)
class Destino:
    """Onde a tarefa roda."""

    host: str = ""
    ambiente: str = ""
    pasta: str = ""
    transporte: str = ""

    @property
    def local(self) -> bool:
        """True quando a tarefa roda nesta maquina."""
        return not (self.host or self.ambiente)

    @property
    def remoto(self) -> bool:
        """True quando a tarefa roda num host remoto."""
        return not self.local

    @property
    def usa_orca(self) -> bool:
        """True quando o trabalho deve rodar num terminal do Orca."""
        if self.transporte:
            return self.transporte == "orca"
        return bool(self.ambiente)

    def rotulo(self) -> str:
        """Como o destino aparece para o senhor (na janela e na nota)."""
        if self.local:
            return "nesta maquina"
        rotulo = self.ambiente or self.host or "host remoto"
        return f"{rotulo} ({self.pasta})" if self.pasta else rotulo


def _chave(bruto: str) -> str:
    """Normaliza o nome do campo (minusculas, sem ``*`` e sem espaco duplo)."""
    return " ".join(bruto.replace("*", "").split()).lower()


def destino_do_texto(texto: str) -> Destino:
    """Le o destino declarado na nota de contexto.

    Args:
        texto: o conteudo da nota ``Contexto.md``.

    Returns:
        O destino declarado; um destino local se a nota nao falar de host.
    """
    valores: dict[str, str] = {}
    for linha in (texto or "").splitlines():
        achado = _LINHA.match(linha)
        if not achado:
            continue
        campo = _CAMPOS.get(_chave(achado.group("chave")))
        if not campo:
            continue
        valor = achado.group("valor").strip().strip("*").strip("`").strip()
        if valor:
            valores.setdefault(campo, valor)
    transporte = valores.get("transporte", "").lower()
    if transporte not in TRANSPORTES:
        transporte = ""
    return Destino(
        host=valores.get("host", ""),
        ambiente=valores.get("ambiente", ""),
        pasta=valores.get("pasta", ""),
        transporte=transporte,
    )


def linhas_do_destino(destino: Destino) -> str:
    """As linhas de metadados para escrever na nota de contexto."""
    linhas = ["## Execucao", ""]
    if destino.ambiente:
        linhas.append(f"- **Ambiente Orca:** {destino.ambiente}")
    if destino.host:
        linhas.append(f"- **Host:** {destino.host}")
    if destino.pasta:
        linhas.append(f"- **Pasta:** {destino.pasta}")
    if destino.transporte:
        linhas.append(f"- **Transporte:** {destino.transporte}")
    return "\n".join(linhas)
