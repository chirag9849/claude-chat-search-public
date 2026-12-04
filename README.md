# Claude Chat Search

[![Tests](https://github.com/chirag9849/claude-chat-search-public/actions/workflows/tests.yml/badge.svg)](https://github.com/chirag9849/claude-chat-search-public/actions/workflows/tests.yml)

Claude Chat Search finds any past Claude conversation on your computer in seconds. It searches your Claude Code sessions and your Claude.ai chats (web, desktop app and phone) in one place. You can search in three ways:

- **By keyword.** Words that appeared anywhere in the chat, including in files you attached.
- **By file name.** Files you uploaded, or files Claude created, edited or read. For example, `file:deck.pptx`.
- **By meaning.** Describe the chat in your own words, such as "the chat where I planned my case competition pitch". This works even if the chat used different words.

Everything runs on your own computer. Your chats are not sent anywhere.

It works on Windows, macOS and Linux with Python 3.10 or newer. It is an unofficial tool, not made by Anthropic.

There are three ways to use it:

1. **A search page in your browser** (`chatsearch serve`).
2. **The command line** (`chatsearch search ...`).
3. **Inside Claude itself.** An MCP server lets Claude Code or Claude Desktop search your history for you, so you can ask: "Find the chat from last month where I built the DCF model."

---

## Where your chats come from

Claude stores the two kinds of chat in different places, so the tool reads them differently.

| Source | Where it lives | How the tool gets it |
|---|---|---|
| **Claude Code** (terminal, VS Code, the Code tab in the desktop app) | On your PC, in `C:\Users\<you>\.claude\projects\` (Windows) or `~/.claude/projects/` (Mac/Linux). One file per session. | Read automatically. New sessions are picked up every time the index refreshes. |
| **Claude.ai chats** (website, desktop app chat, mobile app) | On Anthropic's servers, not on your PC. The desktop app is a window onto claude.ai. | From the official data export, a `.zip` file you download (steps below). |

### Getting your Claude.ai chats (the export)

1. Open claude.ai, then go to **Settings → Privacy → Export data**.
2. Claude emails you a download link. It can take from a few minutes to several hours, so check your spam folder too. The link expires after a while, so download the `.zip` file soon after the email arrives.
3. Leave it in your **Downloads** folder. The tool finds the newest Claude export there by itself.
   Or point at it directly: `chatsearch add-export "C:\Users\you\Desktop\data-2026-12-01.zip"` (Windows) or `chatsearch add-export ~/Desktop/data-2026-12-01.zip` (Mac). Use your file's real name.

The export is a snapshot. Chats you have after the export are not included until you export again. A sensible habit is to export once every week or two. Chats from a newer export replace their older copies in the index. Chats you deleted on claude.ai stay searchable from older exports. Claude Code sessions stay up to date automatically.

---

## Install

You need **Python 3.10 or newer**. On a Mac, the `python3` that comes with Apple's command line tools is often 3.9, which is too old: check with `python3 --version`, and if needed install a newer one from python.org or with Homebrew (`brew install python`).

### Windows

Check with `py --version` in PowerShell. If it is missing, install it from python.org and tick "Add python.exe to PATH".

Clone it with GitHub Desktop (File, Clone repository) or in PowerShell:

```bash
git clone https://github.com/chirag9849/claude-chat-search-public.git
```

```bash
cd claude-chat-search-public
```

```bash
py -m pip install -e ".[all]"
```

If Windows later says `chatsearch` is not recognised, use `py -m chatsearch` in place of `chatsearch` in every command below.

### Mac or Linux

Recent Macs and Linux systems refuse to install into the system Python, so make a small private environment first (once):

```bash
git clone https://github.com/chirag9849/claude-chat-search-public.git
```

```bash
cd claude-chat-search-public
```

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -e ".[all]"
```

Then use `.venv/bin/chatsearch` wherever this guide says `chatsearch` (or run `source .venv/bin/activate` once per terminal).

`[all]` adds meaning search and the MCP server for Claude. Meaning search uses a small AI model (about 70 MB) that is downloaded once, on the first index, into `~/.chatsearch/models`. Install with `-e .` instead of `-e ".[all]"` for keyword and file-name search only, with no extra downloads.

### Updating

The install above is "editable": it runs the code straight from the folder you cloned. So in that folder, this is usually all an update needs:

```bash
git pull
```

Install again (the `pip install` line above) only if the update changed `pyproject.toml`; `git pull` lists the files it changed. On Windows, first quit Claude Code and the Claude desktop app. While they run, they keep Chat Search's MCP server open, which locks `chatsearch.exe`. pip then fails halfway with "WinError 32", and `chatsearch` stops working with "No module named chatsearch" until you quit Claude and install again.

## First run

1. **Stop Claude Code deleting old sessions** (recommended, once). By default it deletes session files after 30 days. This sets it to 10 years and keeps a backup of your settings:

   ```bash
   chatsearch keep-history
   ```

2. **Open the search page:**

   ```bash
   chatsearch
   ```

   The first time, it reads every chat and prints its progress every few seconds. Keyword and file-name search is ready within minutes. Meaning search is built next, newest chats first, and it is the slow part: on a long history (a few thousand sessions) it can take an hour or more on a laptop. You can search while it runs. Later starts only read what changed. Your browser opens at `http://127.0.0.1:8740` (if that port is busy, the next free one up to 8750; `--port` picks another). While it runs, it re-indexes every 10 minutes, so new sessions appear on their own. Close the window (or press Ctrl+C) to stop it. Running `chatsearch` again while it is open just opens the page.

3. **Optional: a desktop icon.** This puts a "Chat Search" icon on your desktop that does the same as step 2:

   ```bash
   chatsearch shortcut
   ```

`chatsearch index` builds or refreshes the index without opening the page. `chatsearch serve --no-browser` starts the page without opening a browser.

**If it finds no chats.** The tool looks for Claude Code sessions in `~/.claude/projects` and for a Claude export `.zip` in your Downloads folder. If neither exists yet, it says so and tells you what to do: use Claude Code once, or download your claude.ai export (see above) and run `chatsearch add-export <file>`.

---

## Searching

Type normally. One or two words is usually enough. The default mode ("Smart") combines all methods and shows why each chat matched: keyword, title, project, file or meaning, plus a short reason such as "title has 'ledger'; file ledger.py; words in 12 messages".

| You type | What it does |
|---|---|
| `dcf wacc` | Chats containing all those words (falls back to most of them) |
| `"terminal growth rate"` | Exact phrase |
| `file:pitch` or `file:deck.pptx` | Chats with a file whose name contains that text |
| `source:code` / `source:web` / `source:project` | Only Claude Code, only Claude.ai, or only Claude.ai projects |
| `after:2025-06-01 before:2025-07` | Date range: from 1 June 2025, up to the end of June (`before` is the first day *not* wanted). Dates are written 2025, 2025-06 or 2025-06-01 |
| `project:my-app` | Claude Code project folder name contains this |
| `the chat where I asked how to price my startup` | Meaning search finds it even with different wording |

Word endings are handled: "valuations" finds "valuation". The last word is prefix-matched, so half-typed words work.

A result marked only "similar meaning" shares none of your words; meaning search found it. Such results can be loosely related, so treat them as suggestions.

Meaning search fills in where your words fail. When all your words were found together (in one message, or in a title, project or file name), meaning only breaks ties, so it never pushes an exact match down.

To switch meaning search off (keyword, title, project and file search only), run `chatsearch meaning off`; `chatsearch meaning auto` turns it back on (it is on whenever it is installed), and `chatsearch meaning` shows the setting. Vectors already built are kept while it is off. The environment variable `CHATSEARCH_MEANING=off` does the same for one shell.

Typos are handled too. A word that (almost) never appears in your chats is also searched as the closest word that does, taken from your own chats, titles, project folders and file names: "ledgr" finds "ledger", "subtitels" finds "subtitles", "dolomtes" finds "Dolomites". The results say what was also searched ("Also searched: ledgr → ledger").

Each result has a button to open it. Claude.ai chats open at `claude.ai/chat/...`. Claude Code sessions have a button that copies the command to reopen them (`claude --resume ...`). Sessions marked "prompts only" were deleted by Claude Code; only the prompts you typed were recovered, from its prompt history.

### Command line

```bash
chatsearch search pitch deck fintech
```

```bash
chatsearch search "file:pitch" --source web
```

```bash
chatsearch files deck.pptx
```

```bash
chatsearch show cc:11111111-aaaa-4bbb-8ccc-000000000001 --full
```

```bash
chatsearch stats
```

The `show` example uses a made-up id; use the id that `chatsearch search` prints under each result.

To save results to a file in Windows PowerShell 5.1, first run `[Console]::OutputEncoding = [Text.Encoding]::UTF8` in that window. Otherwise PowerShell misreads the tool's UTF-8 output, and letters such as é or non-Latin scripts come out garbled. The tool also follows the `PYTHONIOENCODING` setting if you set one.

---

## Let Claude search your history (MCP)

MCP (Model Context Protocol) is the standard way to give Claude extra tools. Once connected, Claude can search, read and compare your old chats, and it can try several phrasings itself until it finds the right one.

**Claude Code.** Run this once in a terminal:

```bash
claude mcp add chatsearch --scope user -- chatsearch mcp
```

On Mac or Linux with the `.venv` install, give the full path instead of `chatsearch mcp`, for example `claude mcp add chatsearch --scope user -- ~/claude-chat-search-public/.venv/bin/chatsearch mcp` (use your real folder).

If `claude mcp list` then shows it as "Failed to connect", Claude Code cannot find the `chatsearch` command. Use the full path instead: on Windows find it with `where chatsearch`; on Mac or Linux it is `<the repo folder>/.venv/bin/chatsearch`.

**Claude Desktop.** Open the config file, add the block below, then fully quit and restart Claude Desktop.

- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "chatsearch": { "command": "chatsearch", "args": ["mcp"] }
  }
}
```

If the file already has an `"mcpServers"` section, add only the `"chatsearch": {...}` line inside it, with a comma after the entry before it. Claude Desktop often cannot see your PATH. If the tool does not appear, replace `"chatsearch"` with the full path. On Windows, find it with `where chatsearch`, then write it with doubled backslashes, for example `"C:\\Users\\<you>\\AppData\\Local\\Programs\\Python\\Python312\\Scripts\\chatsearch.exe"`. On a Mac, use `which chatsearch`; with the `.venv` install the path is `<the repo folder>/.venv/bin/chatsearch`.

Claude then has six tools:

| Tool | What Claude uses it for |
|---|---|
| `search_chats` | Search with keywords, file names, meaning, dates and sources |
| `get_chat` | Read a chat, in pages for long ones |
| `find_files` | Find chats that created, uploaded, edited or mentioned a file |
| `recent_chats` | List chats from the last few days |
| `index_status` | Show what is indexed |
| `refresh_index` | Pick up new sessions now |

Then ask in plain words, for example: "Search my old chats for the one where I prepared for the product interview and summarise what we decided."

---

## How it works

1. **Reading.** `chatsearch/ingest/claude_code.py` reads each session file line by line. It keeps your messages, Claude's replies, the names of tools Claude used, and a shortened copy of tool output. It records every file path that Claude wrote, edited or read, and every file you attached with `@`. It skips Claude's private reasoning and internal notices, and it leaves out sessions that background tools run for their own use, which would otherwise crowd real chats out of the results: the claude-mem plugin's "observer" sessions in `~/.claude-mem`, and sessions run in the system temp folder (`AppData\Local\Temp` on Windows, `/tmp` or `/var/folders` on Mac and Linux), where tools that call `claude -p` make throwaway folders. A folder of your own that merely has "Temp" in its name is not affected. `chatsearch/ingest/claude_web.py` does the same for `conversations.json` in the export, including uploaded files, the text extracted from them, artifacts and created files, and project knowledge files.
2. **Indexing.** Everything goes into one SQLite database at `~/.chatsearch/index.db`. Messages are indexed with SQLite FTS5, a built-in full-text search engine. It uses BM25 ranking, which scores rare words that appear often in a message highest. File names go into their own table so `file:` searches are exact and fast.
3. **Meaning.** If installed, a small embedding model (BAAI/bge-small-en-v1.5) runs on your CPU. It turns each chunk of a chat into a list of 384 numbers that capture its meaning. A search compares your question's numbers with every chunk's numbers.
4. **Combining.** Keyword, title, project-name, file-name and meaning matches each produce a ranked list. They are merged with Reciprocal Rank Fusion: a chat scores higher when it ranks well in several lists. Each list counts in proportion to how completely it matched (all words as whole words counts fully; "fund" inside "refund" counts little), and rarer words count more than common ones. If no single message has all your words, chats that use the most of them across their messages come first. When all your words were found together somewhere, the meaning list counts at a quarter of its weight, so it only breaks ties. Equal scores show the newer chat first.
5. **Typos.** `chatsearch/lexicon.py` reads the index's own word list (SQLite's FTS5 vocabulary table) and the words in titles, project folders and file names. A query word with no hits is matched to close, frequent words by edit distance (one typo for words of 4 to 7 letters, two for longer words).
6. **Refreshing.** Each session's file size and date are remembered. A refresh only re-reads sessions that changed, so it takes well under a second once the first index is built.

**Measured speed (illustrative synthetic test, 3,000 sessions and 270,000 messages):** the first index took 35 seconds, a refresh with no changes took 0.06 seconds, and searches took between 6 and 625 milliseconds. Those times are for keyword search. The meaning index is the slow part of a first run: it turns up to 60 pieces of each chat into numbers on your CPU. A test machine with 4 cores managed about 8 pieces a second, so 40 long sessions took about 5 minutes. A history of a few thousand sessions can take an hour or more. It runs newest chats first and only once; later refreshes embed only the chats that changed.

## Privacy

- The index and the meaning-search model stay in `~/.chatsearch/` on your PC (`C:\Users\<you>\.chatsearch` on Windows). Delete that folder to remove them.
- Nothing is uploaded. The only network use is the one-time model download for meaning search, from Hugging Face. Without meaning search (`pip install -e .`), it makes no network calls at all. If the download fails (for example offline), keyword and file search still work and the tool says why meaning search is off.
- The search page listens only on `127.0.0.1` and rejects requests from other sites.
- `python -m chatsearch.chatmap` writes `chat_map.json` next to the index: a word map for drawing your index (words, their weights, how many chats use them, which words go together). It holds no message text, titles, file or project names. Words in fewer than 3 chats, numbers, keys, email and web address parts, and words mostly written with a capital (names) are left out; add your own words to `chat_map_block.txt` in the same folder. `CHATSEARCH_CHATMAP=off` turns it off.

## Limitations

- Emoji are not searchable: the full-text index ignores them.
- Claude.ai chats are only as fresh as your latest export. Anthropic offers no official live API for chat history.
- Claude Code deletes sessions older than its `cleanupPeriodDays` setting (30 days by default). It keeps `~/.claude/history.jsonl`, the list of prompts you typed, so the tool rebuilds each deleted session from it: your prompts and short pasted text are searchable, Claude's replies are gone. These sessions are marked "Transcript deleted by Claude Code" and open with a `cd` to their folder instead of `claude --resume`. Prompts from older Claude Code versions carry no session id; those are grouped by folder, with a new session after a two-hour gap. To stop the deleting, run `chatsearch keep-history`. It sets `"cleanupPeriodDays": 3650` in `~/.claude/settings.json` and keeps a copy of the old file as `settings.json.bak`.
- Meaning search uses an English model (BAAI/bge-small-en-v1.5). Chats in other languages, or in a mix such as Spanish and English, are mostly found through their keywords. In our tests the multilingual model `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` was worse on mixed-language queries, three times larger and slower, so the English model stays the default. You can still switch with `chatsearch index --model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`.

## Why not Graphify?

Graphify (github.com/Graphify-Labs/graphify) turns a code folder and its documents into a knowledge graph, so coding assistants understand a codebase's structure. When this was written (late 2026), it was not built to search Claude chat history. It answers "how is this codebase connected?"; this project answers "which chat was that?". Check Graphify's own page for what it does today.

## Development

Install the test tools too, then run the tests. On Windows:

```bash
py -m pip install -e ".[all,dev]"
```

```bash
py -m pytest
```

On Mac or Linux (inside the repo folder, with the `.venv` from the install steps):

```bash
.venv/bin/pip install -e ".[all,dev]"
```

```bash
.venv/bin/python -m pytest
```

`eval/` holds a search-quality benchmark on a fictional chat history; see `eval/README.md`.
