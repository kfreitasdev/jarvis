"""Cofre do Obsidian: a memoria dos projetos do Jarvis.

O cofre e uma pasta do OneDrive com as notas. O Jarvis guarda, dentro da subpasta
``Projetos``, uma pasta por projeto::

    Projetos/
        Indice.md              <- uma linha por projeto (o indice)
        equipe-dados/
            Contexto.md         <- o que o projeto e, e os metadados do Orca
            Decisoes.md         <- as decisoes tomadas
            Tarefas.md          <- um registro por tarefa executada

Regras:
- **Nada e sobrescrito.** Uma nota existente recebe uma entrada NOVA (datada); o Jarvis
  nunca reescreve o que ja estava escrito.
- Pasta de projeto nova: o Jarvis cria ``Contexto.md``, ``Decisoes.md`` e ``Tarefas.md``.
- O indice tem uma linha por projeto e e reescrito (e' um indice, nao memoria).
- O cofre ausente nao e erro: o Jarvis diz que nao achou e nao cria nada. Um cofre
  vazio no caminho errado seria pior que nenhum.

A busca por titulo e texto existe porque o indice sozinho nao acha tudo: ele aponta
o projeto, a busca acha a nota.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "COFRE_PADRAO",
    "Cofre",
    "Nota",
    "Projeto",
    "ProjetoNaoEncontrado",
    "caminho_cofre",
]

# Caminho do cofre do Obsidian. Padrao: a pasta "Obsidian Vault" dentro do OneDrive
# (e' onde o Obsidian cria o cofre). O caminho exato do senhor fica no ``.env``
# (JARVIS_COFRE_OBSIDIAN), para nao hardcodar nome de empresa nem pasta pessoal
# no codigo.
NOMES_COFRE = ("Obsidian Vault", "Obsidian")


def _cofre_padrao() -> Path:
    """Acha o cofre do Obsidian no OneDrive (ou None se nao achar)."""
    candidatos: list[Path] = []
    for variavel in ("OneDriveCommercial", "OneDrive", "OneDriveConsumer"):
        base = os.environ.get(variavel, "").strip()
        if base and Path(base).is_absolute():
            for nome in NOMES_COFRE:
                candidatos.append(Path(base) / "Documentos" / nome)
                candidatos.append(Path(base) / "Documents" / nome)
                candidatos.append(Path(base) / nome)
    home = Path.home()
    for nome in NOMES_COFRE:
        candidatos.append(home / "Documents" / nome)
        candidatos.append(home / "Documentos" / nome)
    for caminho in candidatos:
        if caminho.is_dir():
            return caminho
    return Path.home() / "Documents" / NOMES_COFRE[0]


COFRE_PADRAO = _cofre_padrao()

PASTA_PROJETOS = "Projetos"
ARQUIVO_INDICE = "Indice.md"
NOTA_CONTEXTO = "Contexto.md"
NOTA_DECISOES = "Decisoes.md"
NOTA_TAREFAS = "Tarefas.md"

# Extensoes que o Obsidian abre como nota.
EXTENSOES_NOTA = frozenset({".md", ".txt", ".canvas"})

# Limites de leitura: o contexto vai para o prompt do agente.
MAX_CARACTERES_NOTA = 20_000
MAX_CARACTERES_BUSCA = 400
MAX_RESULTADOS_BUSCA = 8
MAX_PROJETOS = 50

# Data ISO (2026-12-13) no comeco de uma linha de registro.
_RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}")


class ProjetoNaoEncontrado(LookupError):
    """O projeto pedido nao existe no cofre (nem no indice)."""


@dataclass(frozen=True)
class Nota:
    """Uma nota do cofre, pronta para a IA."""

    caminho: Path
    titulo: str
    texto: str

    @property
    def nome(self) -> str:
        """Nome do arquivo, sem a pasta."""
        return self.caminho.name


@dataclass(frozen=True)
class Projeto:
    """Um projeto do cofre: a pasta, as notas e os metadados do Orca."""

    nome: str
    pasta: Path
    contexto: str = ""
    decisoes: str = ""
    tarefas: str = ""

    @property
    def tem_nota_contexto(self) -> bool:
        """True quando a nota de contexto existe no disco."""
        return (self.pasta / NOTA_CONTEXTO).is_file()


def caminho_cofre(base: Path | None = None) -> Path:
    """Caminho do cofre.

    Args:
        base: cofre a usar; None usa ``COFRE_PADRAO``.

    Returns:
        A pasta do cofre (pode nao existir).
    """
    return Path(base) if base is not None else COFRE_PADRAO


def _nome_seguro(nome: str) -> str:
    """Nome de pasta de projeto: sem caminho, sem separadores, sem nomes do Windows."""
    limpo = " ".join(str(nome).split()).strip(". ")
    if not limpo:
        raise ValueError("nome de projeto vazio")
    if any(char in limpo for char in '/\\:*?"<>|'):
        raise ValueError(f"nome de projeto invalido: {nome!r}")
    if limpo in {".", ".."} or limpo.upper() in {"CON", "PRN", "AUX", "NUL"}:
        raise ValueError(f"nome de projeto invalido: {nome!r}")
    return limpo[:80]


def _data(agora: datetime) -> str:
    return agora.strftime("%Y-%m-%d")


def _hora(agora: datetime) -> str:
    return agora.strftime("%Y-%m-%d %H:%M")


class Cofre:
    """Le e escreve as notas do cofre do Obsidian."""

    def __init__(self, base: Path | None = None) -> None:
        """Cria o acesso ao cofre.

        Args:
            base: pasta do cofre; None usa o cofre padrao (achado no OneDrive).
        """
        self._base = Path(base) if base is not None else None

    @property
    def base(self) -> Path:
        """Pasta do cofre (recalculada, para o OneDrive montado depois funcionar)."""
        return self._base if self._base is not None else _cofre_padrao()

    # ------------------------------------------------------------------ estado
    @property
    def existe(self) -> bool:
        """True quando a pasta do cofre esta no disco."""
        return self.base.is_dir()

    @property
    def pasta_projetos(self) -> Path:
        """Pasta ``Projetos`` dentro do cofre."""
        return self.base / PASTA_PROJETOS

    @property
    def indice(self) -> Path:
        """Caminho da nota de indice."""
        return self.pasta_projetos / ARQUIVO_INDICE

    def indisponivel(self) -> str:
        """Mensagem para o senhor quando o cofre nao esta no caminho configurado."""
        return (
            f"Não achei o cofre do Obsidian em {self.base}. "
            "Abra o Obsidian e confira o caminho nas Preferências."
        )

    # ------------------------------------------------------------------ leitura
    def lista_projetos(self) -> list[str]:
        """Nomes dos projetos que tem pasta no cofre (em ordem alfabetica)."""
        if not self.pasta_projetos.is_dir():
            return []
        nomes = [
            item.name
            for item in self.pasta_projetos.iterdir()
            if item.is_dir() and not item.name.startswith(".")
        ]
        return sorted(nomes)[:MAX_PROJETOS]

    def projeto(self, nome: str) -> Projeto:
        """Le o projeto pelo nome.

        Args:
            nome: nome da pasta do projeto (sem caminho).

        Raises:
            ProjetoNaoEncontrado: nao existe um projeto com esse nome.
            ValueError: o nome tem caminho ou caracter invalido.
        """
        limpo = _nome_seguro(nome)
        pasta = self.pasta_projetos / limpo
        if not pasta.is_dir():
            raise ProjetoNaoEncontrado(f"nao existe o projeto {limpo!r} no cofre")
        return Projeto(
            nome=limpo,
            pasta=pasta,
            contexto=self._ler(pasta / NOTA_CONTEXTO),
            decisoes=self._ler(pasta / NOTA_DECISOES),
            tarefas=self._ler(pasta / NOTA_TAREFAS),
        )

    def _ler(self, caminho: Path) -> str:
        """Le uma nota (texto); ausente ou ilegivel = vazio (nunca levanta)."""
        try:
            if not caminho.is_file():
                return ""
            texto = caminho.read_text(encoding="utf-8", errors="replace")
        except OSError:
            logger.warning("nao consegui ler a nota %s", caminho, exc_info=True)
            return ""
        return texto[:MAX_CARACTERES_NOTA]

    def notas(self, projeto: str) -> list[Nota]:
        """Todas as notas do projeto (para o agente ler por conta propria)."""
        try:
            pasta = self.projeto(projeto).pasta
        except (ProjetoNaoEncontrado, ValueError):
            return []
        achadas: list[Nota] = []
        for item in sorted(pasta.rglob("*")):
            if not item.is_file() or item.suffix.lower() not in EXTENSOES_NOTA:
                continue
            achadas.append(
                Nota(
                    caminho=item,
                    titulo=item.stem,
                    texto=self._ler(item),
                )
            )
        return achadas

    def busca(self, termo: str, projeto: str | None = None) -> list[Nota]:
        """Procura ``termo`` no titulo e no texto das notas.

        Args:
            termo: o que procurar (vazio = todas as notas do escopo).
            projeto: limita a busca a um projeto; None = todos.

        Returns:
            As notas que casam, no maximo ``MAX_RESULTADOS_BUSCA``.
        """
        alvo = " ".join(str(termo).split()).lower()
        if not alvo:
            return []
        pasta = self.pasta_projetos
        if projeto:
            try:
                pasta = self.projeto(projeto).pasta
            except (ProjetoNaoEncontrado, ValueError):
                return []
        if not pasta.is_dir():
            return []
        achadas: list[Nota] = []
        for item in sorted(pasta.rglob("*")):
            if len(achadas) >= MAX_RESULTADOS_BUSCA:
                break
            if not item.is_file() or item.suffix.lower() not in EXTENSOES_NOTA:
                continue
            texto = self._ler(item)
            if alvo in item.stem.lower() or alvo in texto.lower():
                achadas.append(Nota(caminho=item, titulo=item.stem, texto=texto))
        return achadas

    # ------------------------------------------------------------------ escrita
    def cria_projeto(self, nome: str, contexto: str = "") -> Projeto:
        """Cria a pasta do projeto e as tres notas (nao sobrescreve as existentes).

        Args:
            nome: nome do projeto.
            contexto: texto inicial da nota de contexto.

        Returns:
            O projeto criado (ou o que ja existia).
        """
        limpo = _nome_seguro(nome)
        pasta = self.pasta_projetos / limpo
        pasta.mkdir(parents=True, exist_ok=True)
        for arquivo, titulo in (
            (NOTA_CONTEXTO, f"# {limpo}"),
            (NOTA_DECISOES, f"# Decisões — {limpo}"),
            (NOTA_TAREFAS, f"# Tarefas — {limpo}"),
        ):
            destino = pasta / arquivo
            if not destino.exists():
                destino.write_text(f"{titulo}\n", encoding="utf-8")
        if contexto.strip():
            self.acrescenta(limpo, NOTA_CONTEXTO, contexto.strip())
        projeto = self.projeto(limpo)
        self.atualiza_indice()
        return projeto

    def acrescenta(self, projeto: str, nota: str, texto: str) -> bool:
        """Acrescenta uma entrada NOVA a uma nota (nunca reescreve o que ja estava).

        Args:
            projeto: nome do projeto.
            nota: nome do arquivo (``Contexto.md``, ``Decisoes.md`` ou ``Tarefas.md``).
            texto: o texto a acrescentar.

        Returns:
            True se gravou; False se o projeto/arquivo nao existe ou o disco falhou.
        """
        try:
            pasta = self.projeto(projeto).pasta
        except (ProjetoNaoEncontrado, ValueError):
            logger.info("projeto %r nao existe no cofre; nada gravado", projeto)
            return False
        if nota not in {NOTA_CONTEXTO, NOTA_DECISOES, NOTA_TAREFAS}:
            logger.warning("nota fora da lista do projeto: %r", nota)
            return False
        destino = pasta / nota
        try:
            with destino.open("a", encoding="utf-8") as saida:
                saida.write(f"\n{texto.rstrip()}\n")
        except OSError:
            logger.warning("nao consegui acrescentar em %s", destino, exc_info=True)
            return False
        logger.info("nota %s atualizada (projeto %s)", nota, projeto)
        return True

    def registra_tarefa(
        self,
        projeto: str,
        *,
        pedido: str,
        resultado: str,
        destino: str,
        comandos: str = "",
        agente: str = "",
        agora: datetime | None = None,
    ) -> bool:
        """Guarda o registro de uma tarefa executada na nota de tarefas.

        O registro tem: quando foi, o que foi pedido, o que o agente fez (comandos),
        onde rodou e o que respondeu.

        Args:
            projeto: nome do projeto.
            pedido: o enunciado da tarefa.
            resultado: o que o agente respondeu.
            destino: onde a tarefa rodou ("local", "vps-claude"...).
            comandos: resumo dos comandos executados.
            agente: identificador da sessao do agente.
            agora: momento do registro (injetavel em teste).

        Returns:
            True se gravou; False se o projeto nao existe ou o disco falhou.
        """
        momento = agora or datetime.now()
        linhas = [
            f"## {_data(momento)} {_hora(momento)[11:]} — {destino}",
            "",
            f"**Pedido:** {pedido.strip()}",
        ]
        if comandos.strip():
            linhas.append(f"**Comandos:** {comandos.strip()}")
        if agente.strip():
            linhas.append(f"**Agente:** {agente.strip()}")
        linhas += ["", f"**Resultado:** {resultado.strip()}", ""]
        ok = self.acrescenta(projeto, NOTA_TAREFAS, "\n".join(linhas))
        if ok:
            self.atualiza_indice()
        return ok

    def registra_decisao(self, projeto: str, decisao: str, agora: datetime | None = None) -> bool:
        """Guarda uma decisao na nota de decisoes."""
        momento = agora or datetime.now()
        texto = f"## {_data(momento)}\n\n{decisao.strip()}"
        return self.acrescenta(projeto, NOTA_DECISOES, texto)

    # ------------------------------------------------------------------ indice
    def atualiza_indice(self) -> bool:
        """Reescreve o indice: uma linha por projeto (e' indice, nao memoria).

        Returns:
            True se gravou; False se o cofre nao existe ou o disco falhou.
        """
        if not self.pasta_projetos.is_dir():
            return False
        linhas = [
            "# Projetos",
            "",
            "| Projeto | Nota de contexto | Modificado |",
            "| --- | --- | --- |",
        ]
        for nome in self.lista_projetos():
            pasta = self.pasta_projetos / nome
            tem_contexto = "sim" if (pasta / NOTA_CONTEXTO).is_file() else "não"
            linhas.append(f"| {nome} | {tem_contexto} | {self._modificado(pasta)} |")
        try:
            self.pasta_projetos.mkdir(parents=True, exist_ok=True)
            self.indice.write_text("\n".join(linhas) + "\n", encoding="utf-8")
        except OSError:
            logger.warning("nao consegui atualizar o indice do cofre", exc_info=True)
            return False
        logger.info("indice do cofre atualizado: %d projeto(s)", len(self.lista_projetos()))
        return True

    @staticmethod
    def _modificado(pasta: Path) -> str:
        """Data da ultima modificacao da pasta (ISO), ou "-" se der erro."""
        try:
            return datetime.fromtimestamp(pasta.stat().st_mtime).strftime("%Y-%m-%d")
        except OSError:
            return "-"

    def le_indice(self) -> str:
        """Texto do indice (vazio se ainda nao existir)."""
        return self._ler(self.indice)
