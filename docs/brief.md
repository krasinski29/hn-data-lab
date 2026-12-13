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
2. **Stories das listas top/best/new**, coletadas diariamente a partir de agora.

Backfill histórico além disso fica fora do escopo por enquanto.

## Camadas

| # | Camada | Skill principal | Pronto quando |
|---|---|---|---|
| 1 | Ingestão + staging | Desenvolvimento com agentes, ingestão incremental | Ver detalhamento abaixo |
| 2 | Semantic layer | Metrics as code | Métricas-chave definidas como código e consultáveis (ex.: vagas por skill/mês, score médio por tema) |
| 3 | Agente via MCP | Context engineering, construção de agentes | (a) Um assistente pronto responde perguntas de negócio usando as métricas governadas. (b) Servidor MCP próprio sobre os marts. (c) Agente mínimo próprio (API/Agent SDK) respondendo às mesmas perguntas |
| 4 | Evals | Avaliação de IA | ~30 perguntas com resposta conhecida, rodando a cada mudança, com acurácia registrada |
| 5 | LLM no pipeline | Extração estruturada, custo de tokens | Vagas extraídas em `{cargo, senioridade, remoto, skills[]}` com qualidade e custo medidos |

## Trilha transversal: skills e subagentes

Corre em paralelo a todas as camadas. **Regra: tarefa repetida duas ou três vezes vira skill.**

Candidatas prováveis: `nova-adr`, `novo-modelo-dbt` (com testes e docs no padrão), `rodar-evals`. E um subagente revisor que confere se o código segue o `CLAUDE.md`.

## Camada 1 — detalhamento

**Pronto quando:**
- Itens brutos do HN gravados no DuckDB (schema `raw`).
- A ingestão é **idempotente** (rodar duas vezes não duplica) e **incremental** (só busca o que é novo ou mudou).
- Modelos dbt de staging (`stg_hn__items`, separando stories e comments) com testes `unique` e `not_null` nas chaves, e freshness da source configurada.
- README explicando como rodar do zero.
- **ADR-0001** escrita: estratégia de ingestão e backfill (API oficial item a item vs. Algolia HN Search API vs. dataset público no BigQuery).

**Perguntas para responder nesta camada:**
- Como lidar com score e número de comentários que mudam depois da criação? (snapshot vs. sobrescrever)
- Como modelar a árvore de comentários?
- O que fazer com itens `deleted` / `dead`?

## Fora de escopo (por agora)

Dashboards, deploy, orquestração (Airflow/Dagster), streaming, cloud.
