# Search-quality evaluation

An independent check of how well `chatsearch.search.search()` finds the chat a user meant.

## What it measures

- **Corpus** (`corpus.py`): a deterministic fake history for one fictional person, Lucía. She is a junior financial analyst in Valencia, Spain, studying a part-time Master in Finance, and a hobby developer on Windows. Every name, app and company in it is invented or public.
  - **70 hand-written "core" chats** (keys `C01`–`C70`), spread from Jan 2025 to Nov 2026. They cover a bird-feeder camera ("Comedero"), a family recipe app with login links ("Recetario"), a dual-subtitle browser extension ("SubLingo"), a medicine reminder app, a Bluetooth humidity logger, a family-bakery app with a WhatsApp bot (partly in Spanish), interview and case-competition prep, study notes, emails, travel and one-offs.
  - **Deliberate near-duplicates**: two DCF chats, five extension chats, five bakery chats, four bird-camera chats.
  - **Long and short chats**: four have 100–240 messages, many have only 2.
  - **Realistic source files**: Claude Code JSONL with Write/Edit/Read/Bash tool calls, summaries, custom titles, sub-agents and queued commands. The claude.ai export zip has attachments with extracted text, artifacts, `create_file` calls and a project with knowledge files.
  - **250 generated background chats** (`N000`…), such as concept explainers, error fixes, trips, recipes, emails and small scripts. No query targets them. They exist because a real two-year history has hundreds of chats: with only 70, "in the top 5" would mean the top 7% of everything, and almost any match would pass. Use `--noise 0` to drop them.
- **Queries** (`queries.py`): 171 queries in 8 kinds: `keyword1`, `keyword2`, `typo`, `mixed` (Spanish mixed with English), `vague` (nicknames and descriptions), `file`, `old` (aimed at the oldest chats) and `phrase` (quoted).
  - **What they mimic.** They are written the way people really type: mostly one or two words, misspellings, mixed languages, nicknames.
  - **Words not in the chat.** About half of the non-file, non-phrase queries contain a content word that never appears in the target chat, for example "landlord" for a chat that says "casero", "italy" for the Dolomites, or "capsules" for a chat that says "pods".
  - **Relevant chats.** `relevant` lists the chats a person who knew their own history would accept in the top 5.
- **Metrics** (`run_eval.py`):
  - recall@1 and recall@5: a relevant chat is ranked first, or in the top 5.
  - MRR@10: 1 / rank of the first relevant chat, or 0 if it is not in the top 10.
  - Median and p95 query latency.
  - Results are reported overall, per kind and per split.

## How to run

From the repo root, with the package installed:

```bash
python -m eval.run_eval                         # keyword/title/file search only
python -m eval.run_eval --semantic              # plus meaning search (default model)
python -m eval.run_eval --semantic --model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
python -m eval.run_eval --show-failures         # list dev-split misses
python -m eval.run_eval --json out.json         # write numbers and per-query ranks
python -m eval.run_eval --mode keyword          # any search() mode
```

Each run builds the corpus in a temp dir (or `--root DIR`). It points `CHATSEARCH_HOME`, `HOME` and `USERPROFILE` at that dir, so your real index is never touched, then runs `indexer.run()`. With `--semantic` it also runs `semantic.update()`. From Python, use `from eval.run_eval import evaluate; evaluate(semantic=True)`, which returns a dict.

Baselines are saved in `baseline.json` (keyword only) and `baseline_semantic.json` (default model).

## Dev / test split, and why

Within each kind, queries alternate between `dev` and `test` in list order. This is deterministic and stratified, so both halves have the same mix of kinds.

- **Tune on dev.** Ranking changes may be guided by dev failures. `--show-failures` lists only dev failures.
- **Report test.** Never look at individual test queries while tuning, and don't add synonyms or rules aimed at them. The test score shows whether a change generalises to queries nobody tuned for.

If dev improves and test does not, the change overfits the dev queries.

Do not edit queries or the corpus to make a ranking change look better. If a query or its judgement is wrong, fix it in a separate change and re-run both baselines.

## Checking your own index (`probe_index.py`)

The eval above uses a fictional history. `probe_index.py` checks search on **your** chats, without anyone writing queries. It copies your index (read-only) to a temp folder and searches only the copy, so your index is never changed.

- **Random probes.** It picks chats at random (seeded) and makes queries from their messages the way a person recalls them: the two rarest words, two words a few other chats share too, and four words in a row. It then checks where the source chat ranks. Only the source chat counts as right, so these numbers are a lower bound.
- **Text inside files.** It also reads the raw Claude Code transcripts and makes queries from file contents Claude wrote, edited or read.
- **Your own queries.** `--queries file.tsv` takes one `query<TAB>chat id` per line. Write them before you look at any results, and keep a second set you never tune on.
- **Why a miss missed.** `--explain` shows, for each miss, the signals (keyword, title, project, file, meaning) of the source chat and of the chats above it, with their message and file counts.
- **A/B tests.** `--set NAME=VALUE` changes one search setting for the run, for example `--set FILE_SIZE_DAMP=0` or `--set WEIGHTS.meaning=1.5`.

```bash
python -m eval.probe_index                          # 60 random chats, plus 60 file-text probes
python -m eval.probe_index --explain                # and why each miss missed
python -m eval.probe_index --queries mine.tsv --set FILE_SIZE_DAMP=0
```

A real index differs from the fictional one in one way that matters: a few very long sessions (thousands of messages, hundreds of files) contain almost every common word. The `FILE_SIZE_DAMP` default was chosen on a real index with this tool, with a held-out query set.

## Recall benchmark (half-remembered words)

`recall_corpus.py` and `recall.py` are a second, larger benchmark for the main use: one or two
half-remembered words should find the chat. The corpus is generated from a fixed seed: 400 chats
in all three formats (Claude Code transcripts, prompt history only, claude.ai export), 5 to 200
messages each, many with the same title, long chats that change topic half way. 335 queries in
14 classes (exact rare word, common plus rare, two words from different turns, misspelt, word
stem, part of an identifier, number or version, error fragment, title only, assistant only, code
only, synonym description, Hinglish spelling, old long chat against recent short ones). Each
query has one right chat; the builder drops any query another chat could also answer.

```bash
python -m eval.recall                  # 400 chats, library + web API + MCP tool
python -m eval.recall --chats 5000     # same queries among 5,000 chats
python -m eval.recall --misses         # list queries ranked below 3
```

The same classes (all but `synonym`) can be cut from a real index. This prints class names and
numbers only, never query text, chat ids or titles; the index is copied read-only first:

```bash
python -m eval.recall_probe            # current settings
python -m eval.recall_probe --ab       # the recall changes off, then on (search-time changes only)
```
