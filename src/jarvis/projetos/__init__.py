"""Projetos do Jarvis: memoria no Obsidian e execucao pelo agente do terminal.

O pacote tem tres pecas:

- ``cofre``: le e escreve as notas do cofre do Obsidian (memoria dos projetos);
- ``motor``: lanca o agente no Orca (local ou remoto), acompanha o trabalho e
  devolve o resultado;
- ``destino``: le o host, ambiente Orca e pasta declarados na memoria do projeto;
- ``projeto``: junta as duas coisas: resolve o projeto, entrega o contexto e
  registra o resultado da tarefa.

A regra que atravessa o pacote: **sem projeto resolvido, nada e encaminhado**.
"""

from __future__ import annotations

__all__ = ["cofre", "destino", "motor", "projeto"]
