# 0002 — Formato do raw de itens

Status: aceita

Contexto: A [ADR-0001](0001-estrategia-de-ingestao.md) decidiu guardar o raw em arquivos Parquet que nunca são alterados, com uma versão nova de cada item só quando o conteúdo muda. Ela não fixou o schema, o hash, o layout nem como evitar duas gravações ao mesmo tempo. Como o raw não pode ser buscado de novo, mudar qualquer um desses pontos depois exige reescrever arquivos, o que a ADR-0001 proíbe, ou carregar dois formatos no staging para sempre.

Decisão: Cada gravação com novidade vira um arquivo em `data/raw/items/` com as colunas `id`, `fetched_at`, `payload_hash` e `payload` (o JSON canônico do item, em texto). Um item ganha linha nova quando o hash difere do da sua última versão, e só uma gravação acontece por vez, garantida por uma trava de arquivo.

Alternativas consideradas:

- **Payload em colunas tipadas:** os cinco tipos de item têm campos diferentes, e um campo novo na API quebraria o schema. Tipar é papel do staging.
- **Item `null` como SQL NULL no `payload`:** mais natural em SQL, mas confunde "a API respondeu `null`" com "não temos o dado" e quebra a regra `payload_hash = sha256(payload)`.
- **Comparar com qualquer versão anterior:** um item que vai de A para B e volta para A não ganharia a terceira linha, e o staging, que usa a última versão, mostraria B para sempre.
- **Índice `id → último hash` fora do raw:** a consulta não cresceria com o raw, mas é estado mutável. Se a rodada cair entre gravar o Parquet e atualizar o índice, ele fica velho e a rodada seguinte grava uma duplicata.
- **Partições por data (`fetched_date=…/`):** a comparação e o staging leem todas as versões de qualquer jeito. Particionar depois é mover arquivos, sem reescrevê-los.
- **Sem trava, deduplicando no dbt:** nenhum código agora, mas a regra passaria a morar em cada modelo que lê o histórico.
- **pyarrow para gravar:** monta a tabela de forma mais direta, mas seria a segunda biblioteca de Parquet do projeto e pesa o dobro (39 MB contra 18 MB no macOS).

Consequências:

- **Hash:** sha256, em hex, de `json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` em UTF-8. A serialização é contrato: mudá-la faz cada item ganhar uma versão falsa na rodada seguinte. A ordem das chaves não conta; a das listas conta, então reordenar `kids` (o ranking das respostas) gera versão.
- **Item nulo:** `payload` guarda o texto `null`. Assim `payload_hash = sha256(payload)` vale em toda linha e `payload` nunca é nulo.
- **Última versão:** é a de maior `fetched_at`, um valor por gravação, em UTC. Um relógio que volte no tempo quebra essa regra. `fetched_at` é o instante anterior à primeira requisição do bloco gravado: um item pode ser mais novo do que ele diz, nunca mais velho.
- **Custo da comparação:** cada gravação lê `id`, `fetched_at` e `payload_hash` de todo o raw, então o custo cresce com ele. Medido em 23/12/2026 com um ano sintético (1,5 milhão de linhas) e um lote de 5 mil itens: ~0,07 s com 365 arquivos e ~0,26 s com 3.650. Reabrir (índice fora do raw, reconstruível a partir dele) se passar de alguns segundos.
- **Arquivos:** nome `<fetched_at>_<8 hex aleatórios>.parquet`, um por gravação com novidade e nenhum sem novidade. Arquivos pequenos não podem ser juntados depois, porque isso exigiria apagar arquivos: os chamadores devem gravar por rodada ou por bloco grande.
- **Atomicidade e durabilidade:** o arquivo é gravado como `.<nome>.tmp` na mesma pasta, passa por `fsync` e é renomeado, e depois a pasta passa por `fsync`. Os leitores só procuram `*.parquet`. A atomicidade é por arquivo, não por rodada.
- **Uma gravação por vez:** `fcntl.flock` em `data/raw/items/.lock`, mantido enquanto o gravador lê os hashes, grava e renomeia. O kernel solta a trava se o processo morrer, e o arquivo `.lock` nunca é apagado. Sob a trava, o gravador apaga os temporários que sobraram de rodadas que caíram. A trava não é confiável em disco de rede e não existe no Windows: reabrir se o raw sair do disco local.
- **Biblioteca:** DuckDB em memória, que não abre o `.duckdb` (ADR-0001) e é o mesmo motor que o dbt-duckdb usa para ler o raw.
