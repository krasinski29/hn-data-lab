# 0001 — Estratégia de ingestão e backfill

Status: aceita

Contexto: A camada 1 precisa ingerir, de forma idempotente e incremental, as threads "Ask HN: Who is hiring?" dos últimos 12 meses (~6–7 mil itens) e as stories do HN dia a dia, rodando por CLI e sem orquestrador. As fontes candidatas eram a API oficial item a item, a Algolia HN Search API e o dataset público no BigQuery, e faltava escolher entre tabelas DuckDB e arquivos Parquet para o raw. Os números abaixo foram medidos em 13/12/2026.

Decisão: Usar a API oficial do HN como fonte única, com um cursor sobre o `maxitem` para as stories novas e as listas top e best só para o ranking. O raw fica em arquivos Parquet que nunca são alterados, com uma nova versão de cada item apenas quando o conteúdo dele muda; o arquivo DuckDB guarda só staging e marts e pode ser reconstruído.

Alternativas consideradas:

- **Algolia HN Search API:** o backfill caberia em ~13 requisições, mas ela não tem as listas e quase não traz itens removidos (na thread de vagas de dez/2026, 69 comentários de 1º nível `deleted` ou `dead` na API oficial, 1 na Algolia). Seria uma segunda fonte, com outro schema, só para o backfill.
- **Dataset público no BigQuery:** tem todo o histórico, mas exige GCP (quebra o local-first), chega com um dia de atraso e não tem as listas. Histórico além de 12 meses está fora do escopo.
- **Lista `newstories` em vez do cursor:** cobre só ~12 h (as 500 mais recentes, de ~1.000 por dia), com viés pelo horário da coleta, e um dia sem coleta é perdido. Rodar 2–3x por dia resolveria, mas exigiria um agendador.
- **Sobrescrever cada item a cada coleta:** mais simples, mas perde a evolução do score. Um dbt snapshot só captaria as mudanças entre execuções do dbt.
- **Apagar do raw o texto de itens que o autor deletou:** respeita a intenção do autor em todas as camadas, mas torna o raw mutável. Desnecessário enquanto os dados ficam só na máquina local.
- **Raw em tabelas DuckDB:** menos código, e gravar as versões e avançar o cursor caberia numa única transação. Mas o raw, que não pode ser buscado de novo na API, ficaria no mesmo arquivo que staging e marts, e a ingestão disputaria esse arquivo com o servidor MCP da camada 3.

Consequências:

- **Backfill de vagas:** as threads são encontradas por `user/whoishiring` e percorridas pelos `kids`, em todos os níveis (~6–7 mil itens, ~6 min). A thread mais recente é percorrida de novo a cada rodada.
- **Rodada diária:** o cursor busca todos os itens criados desde a última rodada (12 a 16 mil por dia, ~5 min com concorrência 10) e guarda só as stories (~1.700 por dia), números medidos em 23/12/2026. A rodada para 100 IDs antes do `maxitem`, porque um item recém-criado responde `null` por alguns segundos. Dias sem coleta são recuperados na rodada seguinte. O cursor começa no `maxitem` da primeira execução: não há backfill de stories.
- **Estado:** `data/raw/cursor.json` guarda o último ID processado e os IDs pendentes, que falharam. O cursor só avança até onde tudo foi concluído ou anotado como pendente, e é gravado depois dos dados. A rodada seguinte tenta os pendentes primeiro. Com mais de 20 falhas novas, a rodada para e o cursor fica antes do bloco em que o limite estourou. Se uma rodada cair no meio, a próxima repete o trecho, e a comparação por hash descarta o que já existe. A primeira execução é explícita (`daily --init`), porque confundir um cursor perdido com ela criaria uma lacuna silenciosa.
- **Registro das rodadas:** cada rodada do `daily` acrescenta a `data/raw/runs.jsonl` uma linha no início e outra no fim, com contagens, cursor, falhas com o motivo e código de saída. Início sem fim indica uma rodada que caiu ou que ainda está rodando. O registro nunca guarda texto de itens.
- **Armazenamento:** o raw fica em `data/raw/`, fora do git, porque o repositório é público e o raw guarda texto de itens apagados. Cada arquivo é gravado com nome temporário e renomeado ao final. O dbt lê os arquivos como source, e o `.duckdb` pode ser apagado e reconstruído com `dbt build`.
- **Backup:** o raw não pode ser buscado de novo, então `data/raw/` precisa de backup (Time Machine ou cópia periódica). Como os arquivos nunca mudam, podem ser copiados a qualquer momento. As exceções são `cursor.json` e `runs.jsonl`, que mudam a cada rodada: eles são copiados antes dos Parquet, para o cursor da cópia nunca estar à frente dos dados. Desde 23/12/2026, a cópia vai para uma nuvem privada e só adiciona arquivos; a ingestão e o dbt leem apenas os arquivos locais. Com isso, o texto de itens apagados também fica nessa nuvem, e não só na máquina.
- **Concorrência e nuvem:** a ingestão não abre o `.duckdb`, então na camada 3 só o dbt e o servidor MCP disputam o arquivo. Migrar para a nuvem seria mover `data/raw/` para um bucket e trocar o caminho da source.
- **Sem formato de tabela:** não há transações entre arquivos, nem update ou delete no raw. Reabrir (Iceberg, Delta ou DuckLake) se surgir escrita concorrente na mesma tabela, necessidade de apagar dados do raw, ou leitores que não possam ver uma rodada pela metade.
- **Ranking:** top e best são gravadas a cada rodada em arquivos próprios; o ranking de um dia sem coleta se perde. A `newstories` deixa de ser usada.
- **Score e comentários:** uma story é buscada de novo enquanto tiver menos de 3 dias ou aparecer em top ou best na rodada. O prazo deve ser validado com os próprios dados depois de 3–4 semanas.
- **Resolução diária:** cada story é observada a cada ~24 h, então métricas como "score após 24 h" são aproximadas.
- **Idempotência:** rodar de novo sem mudança na fonte não insere nada (comparação por hash do payload).
- **Itens removidos:** o raw guarda tudo como veio, inclusive `deleted`, `dead` e respostas nulas. O texto e o autor de itens apagados depois da coleta permanecem nas versões antigas, por escolha consciente. Staging e marts usam só a versão mais recente, e um teste dbt garante que item `deleted` não chega ao staging com texto ou autor. Reabrir esta escolha se os dados forem publicados ou compartilhados.
- **Custo de implementação:** é a opção com mais código: concorrência moderada, retry com backoff e percurso de árvore.
