# LINE Chat Local Search
[繁體中文](README.md) | English

A zero-dependency, fully offline local search tool for LINE `.txt` chat exports. It keeps source `.txt` files read-only, writes an unencrypted local SQLite FTS5 index (`data/archive.sqlite3`) and default build receipt (`data/build_receipt.json`), and runs all queries read-only. Note: the web UI and bundled synthetic samples are in Traditional Chinese (not localized to English).

## Requirements & Quick Start

Requires **Python 3.11+** with SQLite FTS5 and `trigram` support (`dependencies = []`). Run from the repository root using the bundled fictional samples (`examples/sample-exports/`):

```bash
cp config.example.json config.json
python3 build_db.py
bash start.command   # or: python3 app.py (default http://127.0.0.1:4456/)
```

## Synthetic Example & Expected Output

```bash
python3 query.py --chat 專案討論群 --keyword "咖啡 燕麥奶"
```

Here `專案討論群` means "Project Team", and `"咖啡 燕麥奶"` searches for "coffee" AND "oat milk". Expected output: JSON with **1** match (`project-team:M000002`, `2026-05-01 09:05`, sender `虛構角色甲` / Fictional User A, aligned from phone + desktop sources), returning an `excerpt` field; inspect full context or raw source lines via `--message-id` or `--event-id`.

## Rebuilding, Privacy & Limitations

- **Rebuilding**: `build_db.py` refuses to overwrite existing `.sqlite3` or receipt files. Move old files first, or pass a fresh `--output` **together with** a fresh `--receipt` (or `--no-receipt`).
- **Privacy & security**: Binds to `127.0.0.1` only with **no login/authentication**. Import only your own LINE `.txt` exports. Store outputs (`db_path`, `receipt_path`, `LINE_SEARCH_DATA_DIR`, `--output`, `--receipt`) in a private, non-synced local directory with **no symlinks**. Full raw file download (`--allow-download`) is off by default—do not enable unless needed; web clipboard copy writes chat text to your system clipboard.
- **Limitations**: Supports LINE `.txt` exports only (not encrypted LINE App databases); malformed timestamps or unclosed quotes abort indexing. Test data goes to the OS temporary directory. Use `python3 -B` or set `PYTHONDONTWRITEBYTECODE=1` to avoid import caches. Explicit `py_compile` still writes `.pyc` files.

## License

[MIT License](LICENSE).
