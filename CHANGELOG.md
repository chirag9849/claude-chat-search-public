# Changelog

## v0.1.6 (2026-12-04)

One switch for meaning search, meaning search that no longer pushes an exact match down, and a word map export.

- Meaning search has one switch: `chatsearch meaning on`, `off` or `auto` (the default: on when it is installed). `chatsearch meaning` shows the setting, and the environment variable `CHATSEARCH_MEANING` overrides it for one shell. Off keeps the vectors already built; without the meaning-search package, search is exactly the keyword search, as before.
- When all your words were found together (in one message, or in a title, project or file name), the meaning list counts at a quarter of its weight, so it only breaks ties. Before, it took first place from the right chat on about 1 in 6 exact-word queries in the benchmark. Searches whose words are not found are unchanged.
- The search page, `chatsearch stats` and the MCP tools say when meaning search is switched off, and fall back to keyword search.
- New: `python -m chatsearch.chatmap` writes `chat_map.json` next to the index, a word map for drawing your chats (words, their weights, how many chats use them, which words go together). It holds no message text, titles, ids, file or project names; words from fewer than 3 chats, numbers, keys, address parts and names are left out, and you can block more words in `chat_map_block.txt`. `CHATSEARCH_CHATMAP=off` turns it off. No viewer ships with it.
- The recall benchmark can include meaning search (`python -m eval.recall --semantic`) and reports its build time and size.
- The test file for damaged meaning vectors is skipped on a keyword-only install instead of failing to load.

## v0.1.5 (2026-12-03)

A fix so the tests and the web server start on Python 3.10 again.

- Tests and code now run on Python 3.10 again. One log line in the web server used a form that only Python 3.12 accepts. Search results are unchanged.

## v0.1.4 (2026-12-03)

Better recall for half-remembered words, and a clearer resume line on Windows.

- Typo fixes now reach words that were said in only one message.
- A part of a joined name is found: "FreightLedger" in `fetchFreightLedger` is found by "freight".
- Words deep in a long file Claude wrote are kept, where before the text was cut at a limit. Small numbers are left out of the words kept past the cut.
- On Windows the resume line is now two labelled lines: one for cmd (`cd /d`) and one for PowerShell. Folders with unsafe characters still get no `cd` part, and lines stored by older versions are updated.
- An index made by an older version is upgraded once by itself, in place. Nothing is embedded again.
- Two size limits for very long words: a word over 40 characters is not kept from a long written file, and is not used as a part of a joined name. The scan of a written file also stops after 1,000,000 characters.
- One damaged meaning vector in the index is now skipped with a warning, and meaning search keeps working.
- A new recall benchmark in `eval/` and a fast recall check in the tests.

## v0.1.3 (2026-12-03)

Robustness, safety and a cleaner benchmark, from a review that tried to break it.

- Claude Code sessions saved as UTF-16, or with Windows-1252 characters, are read. Before, such a session was skipped without a word.
- Clear messages instead of tracebacks: when the meaning-search model cannot be downloaded (offline), keyword search still works and the tool says why; a full disk stops indexing with one message; an empty index explains where chats are read from and how to add an export.
- A long first index prints progress every few seconds.
- Console output follows `PYTHONIOENCODING` when it is set.
- MCP: text quoted from past chats is marked as data for Claude to report, never instructions to follow. Every tool's chat list and `get_chat` are fenced, and every field taken from a chat or a file on disk (title, project, folder, file name, path, id) is one line, cannot close the fence and is cut to a few hundred characters. Text that only looks like a fence marker (other case or spacing, hidden or full-width characters) loses the marker words.
- Security: the resume command is quoted for your shell. A folder or session file name with shell characters (`;`, `$(...)`, backticks) could run code when the command was pasted. On Windows a folder with `"`, curly double quotes, `%`, `$` or a backtick gets no `cd` part, and so does a macOS or Linux folder with a backslash. A session id that starts with `-` gets no `--resume` part. Commands stored by older versions are re-quoted when read.
- MCP, second pass: `get_chat`'s paging line after the fence names the chat id only when it is a plain id, `refresh_index` puts its log (which can name export files in Downloads) inside the fence, terminal control characters and invisible tag characters are dropped from every tool's output, a message line that copies the tool's own `[#N User · ...]` header is marked `(quoted)`, and fence markers spelled with look-alike Cyrillic or Greek letters, combining marks or variation selectors lose the marker words.
- A folder with a Unicode line separator gets no `cd` part, and a macOS or Linux folder that starts with `-` gets `cd --`.
- The search page's default port is now 8740 (was 8765, which another local tool uses). If it is busy, the next free port up to 8750 is used; `--port` still picks any port.
- A query with one very long word, a lone surrogate in a query, and `recent_chats` with a huge `days` value no longer raise errors.
- `chatsearch index`, `chatsearch serve` and the one-line fields of `search`, `files`, `show` and `stats` print no control characters or line breaks from chat data.
- A damaged index file is moved aside (`index.db.bad`) and a new one started, instead of a traceback.
- A zip in Downloads whose `conversations.json` would unpack to gigabytes is skipped.
- A chat whose id has a broken emoji no longer stops the rest of the export.
- Very long queries (a pasted paragraph) that SQLite cannot run use their first 64 words instead of failing. Shorter queries are searched in full, as before.
- The command line drops terminal control sequences found in chat text, dates and `chatsearch stats`.
- A transcript line with one stray byte keeps its UTF-8 letters.
- The search page refuses requests with a `null` Origin (sandboxed pages and local files can no longer query it).
- `chatsearch shortcut` quotes paths with spaces correctly.
- Optional, off by default: `CHATSEARCH_EXACT_WORD_FIRST=1` ranks a chat with the exact word above chats that only have longer words starting with it, for one-word searches.
- The benchmark in `eval/` has a new fictional person and projects, with the same size and difficulty.
- Tests run on Windows, macOS and Linux on every push (GitHub Actions).
- README: Python 3.10+ on a Mac, what "similar meaning" results are, what to do when no chats are found, emoji are not searchable.

## v0.1.2 (2026-12-03)

Better ranking on real histories, found by testing on a real index.

- Very long sessions that touched hundreds of files no longer win on chance file-name matches ("test" is in some file name of every long session). On a real index this lifted held-out hand-written queries from 13 to 15 of 15 in the top 5, and random probes by about 4 points, with no change on the fictional eval.
- Hinglish filler words ("woh", "wala", "ka", "sab") are ignored, so they no longer pull in unrelated chats.
- Chat titles skip a first message written by a tool (such as `<wake ...>`); old titles are fixed once, without redoing the meaning index.
- The MCP server tells Claude to search past chats first whenever you ask to find or recall one, and the `before:` filter is described correctly (it is the first date not wanted).
- New `eval/probe_index.py`: checks search quality on your own index, read-only, with random probes, your own queries, explanations of misses and A/B switches.

## v0.1.1 (2026-12-02)

Fixes from the first real-world install on Windows.

- Sessions that background tools run for their own use are left out of the index, so they no longer crowd real chats out of the results: the claude-mem plugin's observer sessions (`~/.claude-mem`) and sessions run in the system temp folder (`AppData\Local\Temp`, `/tmp`, `/var/folders`), where tools that call `claude -p` make throwaway folders. The index log says how many it took out.
- The meaning index embeds the newest chats first and shows "N of M chats" while it runs.
- Command-line output uses plain separators, so Windows PowerShell 5.1 no longer garbles them.
- README: an "Updating" section (`git pull` is usually enough; quit Claude before reinstalling on Windows), and honest timings: the export email can take hours, and the first meaning index of a long history can take an hour or more.

## v0.1.0 (2026-12-02)

First public release.

- Search Claude Code sessions and Claude.ai chats (from the official data export) by keyword, file name or meaning.
- Typo tolerance, Hindi and Hinglish support, a short reason for every match.
- Recovers the prompts of Claude Code sessions that Claude Code already deleted, from its prompt history.
- Browser search page (`chatsearch`), command line, desktop shortcut, and an MCP server so Claude can search your history.
- Everything runs locally; nothing is uploaded.
