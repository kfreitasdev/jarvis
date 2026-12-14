"""Servidor MCP de aprovacao: o Jarvis decide cada operacao do agente.

O agente roda com ``--permission-prompt-tool``: quando ele precisa de aprovacao,
chame esta ferramenta, e aqui o Jarvis pergunta ao senhor (janela do Windows) e
responde "sim" ou "nao".

Por que uma ferramenta e nao uma lista de regras: o agente escolhe o comando exato
em tempo de execucao (o mesmo pedido vira ``echo X > a.txt && touch b.txt``), e
nenhum padrao previamente escrito casa com isso. Perguntando no momento, o senhor
ve exatamente o que vai acontecer.

O transporte e' stdio: o ``claude`` sobe este processo e fala JSON-RPC por ele.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["servidor_aprovacao", "main"]

# Versao do protocolo MCP.
PROTOCOLO = "2024-11-05"
NOME_SERVIDOR = "jarvis-aprovacao"

# A ferramenta que o agente chama para pedir aprovacao.
NOME_TOOL = "aprovar_operacao"

# Descricao do parametro (o agente manda um texto livre com o pedido).
DESCRICAO_TOOL = (
    "Pede aprovacao ao usuario para uma operacao. Chame esta ferramenta ANTES de "
    "executar qualquer comando que altere arquivos, estado de servicos ou dados. "
    "Descreva a operacao em uma frase, incluindo o comando ou caminho exato."
)


def _resposta(id_requisicao: Any, resultado: Any) -> dict[str, Any]:
    """Monta uma resposta JSON-RPC."""
    return {"jsonrpc": "2.0", "id": id_requisicao, "result": resultado}


def _erro(id_requisicao: Any, codigo: int, mensagem: str) -> dict[str, Any]:
    """Monta um erro JSON-RPC."""
    return {"jsonrpc": "2.0", "id": id_requisicao, "error": {"code": codigo, "message": mensagem}}


def servidor_aprovacao(
    confirmar: Callable[[str], bool],
    *,
    nome: str = NOME_SERVIDOR,
) -> Callable[[bytes], bytes]:
    """Cria o servidor MCP (stdio) que responde aos pedidos de aprovacao.

    Args:
        confirmar: funcao (pergunta) -> bool; True = o senhor autorizou.
        nome: nome do servidor MCP.

    Returns:
        Uma funcao que recebe um bloco de bytes (uma mensagem JSON-RPC) e devolve a
        resposta em bytes (vazio quando nao ha resposta).
    """

    def ferramenta(pergunta: str) -> str:
        """Pede a autorizacao ao senhor e devolve a resposta em texto."""
        texto = str(pergunta or "").strip()
        if not texto:
            texto = "O agente pediu uma operação sem descrever o que ia fazer."
        try:
            autorizado = bool(confirmar(texto))
        except Exception:  # noqa: BLE001 - falha ao perguntar = recusar
            logger.exception("falha ao pedir a confirmacao")
            autorizado = False
        logger.info("operacao %s: %s", "autorizada" if autorizado else "recusada", texto[:200])
        if autorizado:
            return "SIM - o usuario autorizou esta operacao. Pode executa-la."
        return "NAO - o usuario recusou esta operacao. Nao a execute."

    def trata(mensagem: bytes) -> bytes:
        """Trata UMA mensagem JSON-RPC e devolve a resposta."""
        try:
            dados = json.loads(mensagem.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            logger.warning("mensagem MCP invalida; ignorada")
            return b""
        if not isinstance(dados, dict):
            return b""
        metodo = dados.get("method")
        id_requisicao = dados.get("id")
        parametros = dados.get("params") or {}
        if not isinstance(parametros, dict):
            parametros = {}

        if metodo == "initialize":
            return json.dumps(
                _resposta(
                    id_requisicao,
                    {
                        "protocolVersion": PROTOCOLO,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": nome, "version": "1"},
                    },
                )
            ).encode("utf-8")
        if metodo == "notifications/initialized":
            return b""  # notificacao: sem resposta
        if metodo == "tools/list":
            return json.dumps(
                _resposta(
                    id_requisicao,
                    {
                        "tools": [
                            {
                                "name": NOME_TOOL,
                                "description": DESCRICAO_TOOL,
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "operacao": {
                                            "type": "string",
                                            "description": "A operacao a executar, em uma frase.",
                                        }
                                    },
                                    "required": ["operacao"],
                                },
                            }
                        ]
                    },
                )
            ).encode("utf-8")
        if metodo == "tools/call":
            argumentos = parametros.get("arguments") or {}
            if not isinstance(argumentos, dict):
                argumentos = {}
            pergunta = str(argumentos.get("operacao") or argumentos.get("text") or "")
            resposta = ferramenta(pergunta)
            return json.dumps(
                _resposta(
                    id_requisicao,
                    {
                        "content": [{"type": "text", "text": resposta}],
                        "isError": False,
                    },
                )
            ).encode("utf-8")
        if metodo == "ping":
            return json.dumps(_resposta(id_requisicao, {})).encode("utf-8")
        if id_requisicao is None:
            return b""  # notificacao desconhecida
        return json.dumps(_erro(id_requisicao, -32601, f"metodo desconhecido: {metodo}")).encode(
            "utf-8"
        )

    return trata


def _pergunta_padrao(pergunta: str) -> bool:
    """Pergunta ao senhor pela janela do Windows (usado quando roda avulso)."""
    from jarvis.os_integration import windows

    return windows.confirm_dialog("Jarvis - confirmacao de acao", pergunta)


def main() -> int:
    """Roda o servidor MCP no stdio ate o stdin fechar."""
    logger.info("servidor de aprovacao do Jarvis iniciado")
    trata = servidor_aprovacao(_pergunta_padrao)
    saida = sys.stdout.buffer
    for linha in sys.stdin.buffer:
        if not linha.strip():
            continue
        resposta = trata(linha)
        if resposta:
            saida.write(resposta + b"\n")
            saida.flush()
    return 0
