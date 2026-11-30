# Data

Catalogue data is never committed. `data/` is ignored by git and rebuilt by
script. The one derived file in the repo is the retrieval gold set, see
"Sources and licenses".

## Fetch

```bash
scripts/fetch_dataset.sh tvmaze            # 12 index pages, about 2800 series
scripts/fetch_dataset.sh cmu               # first 3000 movies with a plot
scripts/fetch_dataset.sh tvmaze --help     # pages, packages, seed, paths
```

- Raw downloads: `data/raw/<dataset>/`. Cached, not fetched twice.
- Output: `data/catalogue/<dataset>.csv`. Same input and seed give the same file.
- Source URLs and the User-Agent come from `ADA_*` settings, see `.env.example`.

## Ingest

```bash
make migrate                                   # create or update the tables
uv run python -m ada_llm.ingest load --tenant series-demo --csv data/catalogue/tvmaze.csv --prune
uv run python -m ada_llm.ingest load --tenant movies-demo --csv data/catalogue/cmu.csv --prune
uv run python -m ada_llm.ingest load --tenant demo --sheet "<Google Sheets link>"
uv run python -m ada_llm.ingest load --tenant demo --csv file.csv --dry-run   # validate only
uv run python -m ada_llm.ingest sync           # reload every registered source once
uv run python -m ada_llm.ingest backfill       # re-apply PII rules to stored rows
uv run python -m ada_llm.ingest sources        # list registered sources
uv run python -m ada_llm.ingest forget --tenant demo --csv file.csv   # drop a source and its rows
make sync                                      # Compose service, runs sync on an interval
```

Over HTTP, for a tenant with an API key:

```bash
curl -X POST "localhost:8000/v1/ingest?name=main&prune=true" \
  -H "Authorization: Bearer $KEY" -H "Content-Type: text/csv" \
  --data-binary @data/catalogue/tvmaze.csv
```

- The original file is kept in object storage: `<tenant>/<name>.csv` plus a
  dated copy under `<tenant>/history/`. Local directory by default
  (`ADA_UPLOADS_DIR`), any S3-compatible service with `ADA_S3_ENDPOINT`.
- A rejected file answers 422 with the same report the CLI prints.
- New and changed rows are embedded in the background after the response.

Pipeline: fetch, validate, PII scrub, upsert, log. One transaction per source.

| Step | Behaviour |
|---|---|
| Validate | Every row is checked against the schema. One bad row rejects the whole file. The report names line, column, reason and value |
| PII scrub | Emails, phone numbers, card numbers (Luhn check) and IBANs (mod 97 check) in `title` and `description` become `[EMAIL]`, `[PHONE]`, `[CARD]`, `[IBAN]`. Values quoted in a rejection report are scrubbed too |
| Upsert | Key is tenant plus `source_id`. Each row stores a content hash. Only new or changed rows are written, so a second run writes nothing |
| Prune | With `--prune` the source is complete: rows it supplied earlier and no longer has are deleted. Rows of other sources are never touched. A prune that would delete more than `ADA_PRUNE_MAX_DELETE_RATIO` (default 0.5) of the source's rows is refused, override with `--max-delete-ratio` |
| Log | Every load, sync and backfill is one row in `ingest_runs`: status `loaded`, `rejected`, `failed` or `backfilled`, with counts |

- `load` registers the source in `catalogue_sources`. `sync` reloads all of them.
- Google Sheets: the sheet must be shared as "anyone with the link". It is read
  through the CSV export URL, no credentials. Private sheets are not supported.
- Interval of the `sync` service: `ADA_SYNC_INTERVAL_S`. CSV paths must be under
  `data/catalogue/`, which is mounted into the container. `load` warns otherwise.
- A failing source is logged and skipped. It does not stop the other sources.
- Known PII limit: a `+` followed by number groups is treated as a phone
  number, so `score +10 2019 2020` is scrubbed.
- PII detection is pattern based on purpose. Catalogue text is full of actor and
  character names, so a name recognizer would damage it.

## Catalogue CSV schema

One row per title. Defined in `src/ada_llm/ingest/schema.py` (`CatalogueRow`).
UTF-8, header row required, no extra columns.

| Column | Type | Required | Notes |
|---|---|---|---|
| `source_id` | text, 1 to 64 | yes | Id of the row in the tenant's source |
| `title` | text, 1 to 500 | yes | |
| `kind` | `movie` or `series` | yes | |
| `genres` | list | no | Separated by `\|` |
| `description` | text | yes | Plain text, no HTML |
| `language` | text | no | |
| `release_year` | integer, 1870 to 2100 | no | |
| `runtime_min` | integer, 1 to 1000 | no | Minutes |
| `provider` | text | no | Network or streaming channel |
| `package` | text, 1 to 64 | yes | Subscription package |
| `available_from` | date, `YYYY-MM-DD` | yes | |
| `available_to` | date, `YYYY-MM-DD` | no | Empty means open ended. Not before `available_from` |
| `source_url` | http or https URL | yes | Link used for citation and attribution |

## Sources and licenses

| Dataset | Used for | License | Attribution |
|---|---|---|---|
| [TVmaze API](https://www.tvmaze.com/api) | Series tenant | CC BY-SA 4.0 | `source_url` links to the TVmaze page of each show |
| [CMU Movie Summary Corpus](https://www.cs.cmu.edu/~ark/personas/) | Movie tenant | CC BY-SA 3.0 US (the version the page links to) | `source_url` links to the Wikipedia article of each movie |

Both licenses allow redistribution and adaptation for any purpose, with credit
and under the same license. Checked on the source pages on 2026-11-30.

What is in the repo:

| Item | Committed | License |
|---|---|---|
| Raw downloads, catalogue CSV files, chunks, embeddings | no, `data/` is ignored | CC BY-SA, on your disk |
| Eval reports in `artifacts/` | no, ignored | |
| `evals/gold/retrieval.jsonl` | yes | CC BY-SA 4.0. Questions and notes are written from TVmaze and CMU (Wikipedia) descriptions. `expected` holds the source ids |
| `evals/gold/injection.jsonl`, `evals/gold/unanswerable.jsonl` | yes | MIT. Synthetic, no dataset text |
| Test fixtures | yes | MIT. Synthetic rows |

- `package`, `available_from` and `available_to` are synthetic. They are
  derived from a hash of the seed and `source_id`, so each tenant gets a
  different but repeatable assignment.
- Converters change the source data: HTML is stripped from TVmaze summaries,
  impossible years and runtimes in the CMU corpus are blanked, titles without
  a description are dropped.
- Any file derived from these sources stays under CC BY-SA. The code in this
  repo is MIT.
