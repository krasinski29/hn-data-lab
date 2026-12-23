# HN Data Lab — Brief

## Objetivo

Laboratório pessoal para aprender, na prática, as hard skills de Data Engineering e Analytics Engineering na era de IA. **O aprendizado é o produto; o projeto é o meio.**

Pergunta norteadora: *o que a comunidade técnica está discutindo e quais skills de dados/IA o mercado está pedindo?* Fonte: Hacker News.

## Princípios

- **Local-first e simples.** Roda no notebook, custo zero ou perto disso. Nada de cloud ou orquestrador até existir uma ADR justificando.
- **O agente constrói, eu reviso.** Começa com o agente como par e, aos poucos, aumenta a delegação.
- **Decisão relevante vira ADR.** Curta, em `docs/adr/`.
- **Uma camada por vez.** Só avança quando a anterior estiver "pronta".

## Escopo inicial de dados

1. **Threads "Ask HN: Who is hiring?"** dos últimos 12 meses, com todos os comentários (vagas).
2. **Todas as stories novas**, coletadas na rodada diária por um cursor sobre o `maxitem`, a partir da primeira execução. As listas top e best entram só para o ranking ([ADR-0001](adr/0001-estrategia-de-ingestao.md)).

Backfill histórico além disso fica fora do escopo por enquanto.

## Camadas

| # | Camada | Skill principal | Pronto quando |
|---|---|---|---|
| 1 | Ingestão + staging | Desenvolvimento com agentes, ingestão incremental | Ver detalhamento abaixo |
| 2 | Semantic layer | Metrics as code | Métricas-chave definidas como código e consultáveis (ex.: vagas por skill/mês, score médio por tema) |
| 3 | Agente via MCP | Context engineering, construção de agentes | (a) Um assistente pronto responde perguntas de negócio usando as métricas governadas. (b) Servidor MCP próprio sobre os marts. (c) Agente mínimo próprio (API/Agent SDK) respondendo às mesmas perguntas |
| 4 | Evals | Avaliação de IA | (a) ~30 perguntas com resposta conhecida, rodando a cada mudança, com acurácia registrada. (b) O subagente de operações da camada 1 também avaliado, com falhas de causa conhecida |
| 5 | LLM no pipeline | Extração estruturada, custo de tokens | Vagas extraídas em `{cargo, senioridade, remoto, skills[]}` com qualidade e custo medidos |
| 6 | Coordenação de agentes | Sistemas multiagente | Pré-requisitos: camadas 3 e 4. (a) Agente de relatórios gera um relatório a partir das métricas governadas. (b) Fluxo fixo, com os passos definidos em código, coordena os agentes. (c) Só depois, um agente orquestrador decide os passos, comparado ao fluxo fixo em acurácia e custo |

## Arquitetura-alvo

Norte, não especificação: cada decisão concreta vira ADR na camada em que aparecer.

```mermaid
flowchart TD
    HN[Hacker News API] --> ING[Ingestão Python<br/>camada 1 · incremental]
    ING --> RAW[Raw em Parquet<br/>camada 1 · data/raw]
    RAW --> DB[DuckDB + dbt<br/>staging → marts]
    DB <--> LLM[Enriquecimento LLM<br/>camada 5 · vagas]
    DB --> SL[Semantic layer<br/>camada 2 · métricas]
    SL --> MCP[Servidor MCP<br/>camada 3 · contexto]
    MCP --> AG[Agente<br/>Claude ou agente próprio]
    EV[Evals<br/>camada 4 · acurácia] --> AG
    ING -.->|rodadas que falharam| OPS[Subagente de operações<br/>camada 1 · só leitura]
    EV --> OPS
    MCP --> REL[Agente de relatórios<br/>camada 6]
    COORD[Coordenação de agentes<br/>camada 6 · fluxo fixo, depois orquestrador] --> AG
    COORD --> OPS
    COORD --> REL

    classDef dados fill:#E1F5EE,stroke:#0F6E56,color:#085041
    classDef ia fill:#EEEDFE,stroke:#534AB7,color:#3C3489
    class ING,RAW,DB,SL dados
    class LLM,MCP,AG,EV,OPS,REL,COORD ia
```

**Decisões em aberto:**
- **Concorrência no DuckDB:** um único processo escreve por vez, então o dbt e o servidor MCP podem se bloquear (camada 3). A ingestão grava Parquet e não abre o banco ([ADR-0001](adr/0001-estrategia-de-ingestao.md)).
- **Onde vive o enriquecimento com LLM** e como evitar reprocessar itens (incremental por item + versão do prompt) (camada 5).
- **Qual semantic layer roda bem localmente**, sem depender de plataforma paga (camada 2).

## Trilha transversal: skills e subagentes

Corre em paralelo a todas as camadas. **Regra: tarefa repetida duas ou três vezes vira skill.**

Candidatas prováveis: `nova-adr`, `novo-modelo-dbt` (com testes e docs no padrão), `rodar-evals`. E um subagente revisor que confere se o código segue o `CLAUDE.md`.

## Camada 1 — detalhamento

**Pronto quando:**
- Itens brutos do HN gravados em Parquet (`data/raw/`) e lidos pelo dbt como source ([ADR-0001](adr/0001-estrategia-de-ingestao.md)).
- A ingestão é **idempotente** (rodar duas vezes não duplica) e **incremental** (só busca o que é novo ou mudou).
- Modelos dbt de staging (`stg_hn__items`, separando stories e comments) com testes `unique` e `not_null` nas chaves, e freshness da source configurada.
- Subagente de operações (`.claude/agents/operacoes-dados.md`), só leitura, que diagnostica rodadas que falharam: aponta a causa provável e o próximo passo, sem corrigir nada.
- README explicando como rodar do zero.
- **ADR-0001** escrita: estratégia de ingestão e backfill (API oficial item a item vs. Algolia HN Search API vs. dataset público no BigQuery).

**Perguntas para responder nesta camada:**
- Como lidar com score e número de comentários que mudam depois da criação? (snapshot vs. sobrescrever)
- Como modelar a árvore de comentários?
- O que fazer com itens `deleted` / `dead`?

## Fora de escopo (por agora)

Dashboards, deploy, orquestração (Airflow/Dagster), streaming, cloud.
