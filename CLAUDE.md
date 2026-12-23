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

## Comandos

- `uv sync`: cria o `.venv` e instala o projeto e as dependências de dev.
- `uv run pytest`: roda os testes.
- `uv run ruff check`: lint, com o conjunto padrão de regras do ruff. Com `--fix`, aplica as correções automáticas seguras.
- `uv run ruff format`: formata o código, inclusive blocos Python em Markdown. Com `--check`, só confere, sem alterar arquivos.
- `uv run hn-lab --help`: lista os comandos da CLI.
- `uv run hn-lab backfill`: coleta em `data/raw/` as 12 threads "Who is hiring?" mais recentes (~2 min). Rodar de novo grava só o que mudou. Sai com 1 se algo falhou; nesse caso, rode de novo. `--threads N` muda a quantidade, e `--raw-dir PASTA` grava em outro lugar (obrigatório em worktree).
- `uv run hn-lab daily --init`: só na primeira vez. Marca o início da coleta de stories e sai.
- `uv run hn-lab daily`: coleta em `data/raw/` as stories criadas desde a última rodada (~5 min por dia acumulado). Sai com 1 se algo falhou; nesse caso, rode de novo. Sai com 2 se `data/raw/cursor.json` sumiu ou está danificado: restaure a cópia, não use `--init`. O registro das rodadas fica em `data/raw/runs.jsonl`. Aceita `--raw-dir`, como o `backfill`.

> Comandos de dbt: preencher aqui assim que existirem.

## Convenções

- Código e identificadores em inglês; docs em português.
- dbt: `staging/` (1:1 com a source, limpeza e tipagem) → `intermediate/` → `marts/`. Nomes `stg_hn__*`, `int_*`, `fct_*`, `dim_*`.
- Todo modelo de staging tem teste `unique` + `not_null` na chave.
- Toda tabela/coluna relevante documentada no YAML do dbt. Isso vira contexto para agentes na camada 3.

## Testes

- **Teste antes da implementação.** Para cada issue, escreva primeiro o teste que prova o critério de aceite e mostre para eu revisar. Só depois implemente.
- **Rode os testes antes de me devolver qualquer tarefa.** Se falhar, corrija. Nunca altere um teste só para fazê-lo passar sem me avisar.
- **Python (pytest):** cubra a lógica de ingestão (parsing, cursor incremental) e, principalmente, a **idempotência** (rodar duas vezes não duplica). Use respostas da API gravadas em `tests/fixtures/`, sem acesso à rede.
- **dbt:** `unique` + `not_null` nas chaves, `relationships` entre comentários e stories. Rode com `dbt build`.
- **CI (GitHub Actions):** em cada PR e push para `main`, roda `uv sync --locked`, lint, formatação e pytest (`.github/workflows/ci.yml`). O `dbt build` com dados de amostra entra na KRA-42.
- **Fora de escopo:** meta de cobertura e testes end-to-end pesados.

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
