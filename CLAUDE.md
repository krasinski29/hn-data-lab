# CLAUDE.md

## Contexto

Laboratório pessoal de dados sobre o Hacker News. O objetivo principal é **o Andre aprender** Data Eng / Analytics Eng na era de IA. Ele é gerente de Data Platform e Analytics Engineering e tem experiência sólida em dados. Leia `docs/brief.md` antes de qualquer tarefa: lá estão as camadas, o escopo e os critérios de "pronto".

## Como trabalhar comigo

- **Explique o porquê** das decisões, não só o quê. Aponte trade-offs.
- **Antes de algo não trivial, proponha um plano** curto e espere meu ok.
- **Passos pequenos.** Prefira PRs/commits pequenos e revisáveis.
- **Simples primeiro.** Sem dependência, abstração ou ferramenta nova sem justificar. Se parecer overengineering, provavelmente é.
- **Decisão relevante → proponha uma ADR** em `docs/adr/NNNN-titulo-curto.md`, no formato:
  ```
  # NNNN — Título
  Status: proposta | aceita | substituída
  Contexto: (2-3 linhas)
  Decisão: (1-2 linhas)
  Alternativas consideradas: (bullets)
  Consequências: (bullets)
  ```
- Trabalhe na camada atual do brief. Não antecipe camadas futuras.
- **Quando eu repetir uma tarefa pela segunda ou terceira vez, sugira transformá-la em skill** (`.claude/skills/`) ou em subagente (`.claude/agents/`). Faz parte do que quero aprender.

## Stack

- Python (gerenciado com `uv`)
- DuckDB (arquivo local)
- dbt com `dbt-duckdb`
- Sem orquestrador: a ingestão roda por comando CLI

> Comandos de setup, ingestão e dbt: preencher aqui assim que existirem.

## Convenções

- Código e identificadores em inglês; docs em português.
- dbt: `staging/` (1:1 com a source, limpeza e tipagem) → `intermediate/` → `marts/`. Nomes `stg_hn__*`, `int_*`, `fct_*`, `dim_*`.
- Todo modelo de staging tem teste `unique` + `not_null` na chave.
- Toda tabela/coluna relevante documentada no YAML do dbt. Isso vira contexto para agentes na camada 3.

## Fonte: Hacker News API

- Base: `https://hacker-news.firebaseio.com/v0/`
- `item/{id}.json`: um item. Tipos: `story`, `comment`, `job`, `poll`, `pollopt`.
- `maxitem.json`: maior ID atual (cursor para ingestão incremental).
- `topstories`, `newstories`, `beststories`, `askstories`, `jobstories`: listas de IDs.
- `updates.json`: itens e perfis alterados recentemente.
- Campos principais: `id`, `type`, `by`, `time` (unix), `title`, `url`, `text` (HTML), `score`, `descendants`, `parent`, `kids`, `deleted`, `dead`.

**Cuidados:**
- `score` e `descendants` mudam depois da criação.
- Comentários formam uma árvore (`parent` / `kids`).
- `text` vem em HTML, com entidades escapadas.
- Itens podem vir `deleted`/`dead` ou nulos.
- As threads "Ask HN: Who is hiring?" são postadas mensalmente pelo usuário `whoishiring`; cada comentário de primeiro nível é uma vaga.
- A API não exige autenticação. Mesmo assim, faça requisições com concorrência moderada e retry com backoff.
