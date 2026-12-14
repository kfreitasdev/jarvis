"""Entrada do servidor MCP de aprovacao (o processo que o ``claude`` sobe).

O agente chama este processo pelo stdio: manda o pedido de aprovacao, o processo
pergunta ao senhor pela janela do Windows e devolve "sim" ou "nao".

Este arquivo e' o que o ``claude`` executa (``python -m jarvis.projetos.mcp_aprovacao``).
"""

from __future__ import annotations

import sys


def main() -> int:
    """Roda o servidor de aprovacao no stdio."""
    from jarvis.projetos.aprovacao import main as roda

    return roda()


if __name__ == "__main__":
    sys.exit(main())
