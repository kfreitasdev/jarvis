# Orquestração do Jarvis

Este contexto define os termos usados quando o Jarvis conversa com projetos, terminais locais ou remotos e a memória mantida no Obsidian.

## Projetos e tarefas

**Projeto**:
Unidade de trabalho que reúne contexto, memória, tarefas e destinos de execução relacionados.
_Avoid_: conta, sessão, ambiente

**Projeto ativo**:
Projeto atualmente associado à conversa e às tarefas em execução.
_Avoid_: projeto provável, projeto padrão

**Resolução do projeto**:
Processo de escolher, com confirmação da pessoa na conversa, qual projeto recebe uma tarefa.
Sem ela, nenhuma tarefa é encaminhada.
_Avoid_: adivinhação de projeto, inferência de projeto

**Tarefa**:
Solicitação de trabalho recebida pela interface conversacional, com objetivo, contexto e destino de execução.
_Avoid_: comando, mensagem

**Contexto do projeto**:
Conjunto de informações relevantes para compreender uma tarefa de um projeto, incluindo memória, conversa e resultados recentes.
_Avoid_: histórico global, contexto universal

## Execução

**Destino**:
Ambiente onde uma tarefa pode ser consultada, executada ou encaminhada: local, Orca ou VPS remota.
_Avoid_: terminal, host

**Terminal**:
Superfície de interação com um destino para executar tarefas e observar seus resultados.
_Avoid_: destino

**Destino remoto declarado**:
Host, ambiente Orca e pasta escritos na `Contexto.md` do projeto, que determinam onde a
sessão do agente trabalha. Com ambiente Orca, o trabalho aparece num terminal remoto; com
apenas host, o motor usa SSH direto.
_Avoid_: host escolhido pela conversa, fallback silencioso

**Ação persistente**:
Ação que altera arquivos, estado de serviços, configuração, dados ou sistemas externos.
_Avoid_: comando perigoso

## Memória

**Memória do projeto**:
Conhecimento durável do projeto mantido em notas do Obsidian, consultado para contextualizar tarefas e atualizado com decisões ou resultados.
_Avoid_: memória global, cache

**Nota do projeto**:
Nota do Obsidian que contém contexto, decisões, estado ou resultados de um projeto.
_Avoid_: arquivo de projeto

**Índice do projeto**:
Nota única que resume todos os projetos em uma linha cada, usada para encontrar rápido o
projeto certo.
_Avoid_: sumário, catálogo

**Instruções do projeto**:
Regras e comandos de execução definidos pelo próprio projeto, que valem sobre a tarefa e sobre o
agente que a executa.
_Avoid_: regras do Jarvis, política do assistente

**Encaminhamento**:
Entrega de uma tarefa a um terminal novo do agente no destino, em vez de executá-la
diretamente. O Jarvis nunca conversa com um agente que já está em execução.
_Avoid_: desvio, repasse

**Sessão do agente**:
Conversa de um agente novo, criada pelo Jarvis para uma tarefa e identificada pelo Orca.
_Avoid_: terminal do agente, aba do agente

**Confirmação de ação**:
Janela do Windows em que só o clique da pessoa autoriza uma ação persistente. Mostra o
destino e o comando exatos.
_Avoid_: confirmação de projeto, permissão

**Bloqueio de permissão**:
Recusa do agente ao executar um comando, com o motivo e o comando exato registrados. O
Jarvis mostra a confirmação de ação para o senhor decidir.
_Avoid_: erro do agente, recusa de projeto

**Ferramenta liberada**:
Ferramenta que o senhor autorizou ao aprovar uma operação. O agente pode usá-la na
tarefa; o que ele faz com ela é limitado pelo pedido, não pela ferramenta.
_Avoid_: comando aprovado, permissão exata

**Registro de tarefa**:
Entrada datada em uma nota de projeto que guarda o resultado, os comandos executados e o
destino de uma tarefa.
_Avoid_: log, histórico
