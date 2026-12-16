"""Read-only query layer and shared configuration helpers for LINE chat search."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_APP_ID = 'line-chat-search-v1'
DEFAULT_PORT = 4456
DEFAULT_KIND_LABELS = {
    'phone': '手機版',
    'desktop': '電腦版',
    'backup': '舊備份',
    'legacy': '舊版匯出',
}
DEFAULT_KIND_PRIORITY = ['phone', 'desktop', 'backup', 'legacy']


class InputError(ValueError):
    """使用者查詢參數不合規定時拋出的例外。"""


def fold(text: str) -> str:
    return unicodedata.normalize('NFC', text).casefold()


def parse_terms(keyword: str) -> list[str]:
    if len(keyword) > 300 or '\x00' in keyword:
        raise InputError('關鍵字請限制在300字以內，且不可含空字元。')
    terms = list(dict.fromkeys(fold(keyword).split()))
    if len(terms) > 10:
        raise InputError('一次最多同時搜尋10個關鍵字。')
    return terms


def parse_day(value: str, label: str) -> str:
    if not value:
        return ''
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError()
    except ValueError as exc:
        raise InputError(f'{label}格式需為YYYY-MM-DD。') from exc
    return value


def excerpt(body: str, terms: list[str], width: int = 320) -> str:
    if len(body) <= width:
        return body
    normalized = fold(body)
    positions = [normalized.find(t) for t in terms if t in normalized]
    start = max(0, min(positions) - 75) if positions else 0
    prefix = '…' if start else ''
    suffix = '…' if start + width < len(body) else ''
    return prefix + body[start:start + width] + suffix


def resolve_config_path(
    config_path: str | Path | None = None,
    base_dir: Path | None = None,
) -> Path:
    """依 CLI 參數 > LINE_SEARCH_CONFIG 環境變數 > 專案目錄 config.json 解析設定檔路徑。"""
    if config_path:
        return Path(config_path).expanduser().resolve()
    env_path = os.environ.get('LINE_SEARCH_CONFIG', '').strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return ((base_dir or ROOT) / 'config.json').resolve()


def load_config(
    config_path: str | Path | None = None,
    base_dir: Path | None = None,
) -> tuple[dict, Path]:
    """讀取設定檔並回傳 (設定內容字典, 設定檔所在目錄)。"""
    resolved = resolve_config_path(config_path, base_dir=base_dir)
    if not resolved.exists():
        raise FileNotFoundError(
            f'找不到設定檔：{resolved}。請先複製 config.example.json 為 config.json，'
            '或透過 LINE_SEARCH_CONFIG / --config 指定設定檔路徑。'
        )
    data = json.loads(resolved.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'設定檔格式錯誤（根節點必須為 JSON 物件）：{resolved}')
    return data, resolved.parent


def _output_path(path: Path) -> Path:
    if path.is_symlink():
        raise FileExistsError(f'拒絕寫入符號連結：{path}')
    return path.parent.resolve() / path.name


def resolve_db_path(
    config: dict | None = None,
    config_dir: Path | None = None,
    db_override: str | Path | None = None,
    *, for_write: bool = False,
) -> Path:
    """解析 SQLite 查詢庫路徑：--db > LINE_SEARCH_DATA_DIR > config.db_path > data/archive.sqlite3。"""
    resolve = _output_path if for_write else Path.resolve
    if db_override:
        return resolve(Path(db_override).expanduser())
    env_data_dir = os.environ.get('LINE_SEARCH_DATA_DIR', '').strip()
    if env_data_dir:
        return resolve(Path(env_data_dir).expanduser() / 'archive.sqlite3')
    base = (config_dir or ROOT).resolve()
    raw_path = (config or {}).get('db_path', 'data/archive.sqlite3')
    candidate = Path(raw_path).expanduser()
    return resolve(base / candidate)


def resolve_receipt_path(
    config: dict | None = None,
    config_dir: Path | None = None,
    receipt_override: str | Path | None = None,
) -> Path | None:
    """解析建庫收據輸出路徑。"""
    if receipt_override:
        return _output_path(Path(receipt_override).expanduser())
    env_data_dir = os.environ.get('LINE_SEARCH_DATA_DIR', '').strip()
    if env_data_dir:
        return _output_path(Path(env_data_dir).expanduser() / 'build_receipt.json')
    raw_path = (config or {}).get('receipt_path')
    if not raw_path:
        return None
    base = (config_dir or ROOT).resolve()
    candidate = Path(raw_path).expanduser()
    return _output_path(base / candidate)


def resolve_port(config: dict | None = None, port_override: int | None = None) -> int:
    """依 CLI --port > 環境變數 PORT > config.port > 預設 4456 解析埠號。"""
    if port_override is not None:
        port = int(port_override)
    else:
        env_port = os.environ.get('PORT', '').strip()
        if env_port:
            try:
                port = int(env_port)
            except ValueError as exc:
                raise ValueError(f'環境變數 PORT 必須為整數：{env_port}') from exc
        else:
            port = int((config or {}).get('port', DEFAULT_PORT))
    if not 1 <= port <= 65535:
        raise ValueError(f'無效的通訊埠號：{port}（必須介於 1 至 65535）')
    return port


class SearchService:
    """唯讀對話檢索服務，強制以 SQLite mode=ro 與 query_only=ON 運作。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path).resolve()
        if not self.db_path.exists():
            raise FileNotFoundError(
                f'找不到查詢資料庫：{self.db_path}。請先執行 python3 build_db.py 建立索引資料庫。'
            )
        with self.connect() as db:
            self.meta = {
                row['key']: json.loads(row['value'])
                for row in db.execute('SELECT key, value FROM metadata')
            }
        self.version = self.meta['archive_version']
        self.app_id = self.meta.get('app_id', DEFAULT_APP_ID)
        stored_labels = self.meta.get('kind_labels') or {}
        self.kind_labels = {**DEFAULT_KIND_LABELS, **stored_labels}
        self.kind_priority = list(self.meta.get('kind_priority') or DEFAULT_KIND_PRIORITY)
        self.chat_order = list(self.meta.get('chat_order') or [])

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path.as_uri() + '?mode=ro', uri=True, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
        finally:
            db.close()

    def kind_label(self, kind: str) -> str:
        return self.kind_labels.get(kind, kind)

    def kind_rank(self, kind: str) -> tuple[int, str]:
        try:
            return (self.kind_priority.index(kind), kind)
        except ValueError:
            return (len(self.kind_priority), kind)

    def chat_rank(self, chat_id: str) -> tuple[int, str]:
        try:
            return (self.chat_order.index(chat_id), chat_id)
        except ValueError:
            return (len(self.chat_order), chat_id)

    def check_version(self, value: str) -> None:
        if value and value != self.version:
            raise InputError('引用的資料版本與目前查詢庫不同，請重新搜尋。')

    def overview(self) -> dict:
        with self.connect() as db:
            chats = [dict(row) for row in db.execute('SELECT * FROM chats')]
        chats.sort(key=lambda c: self.chat_rank(c['chat_id']))
        return {
            'app_id': self.app_id,
            'archive_version': self.version,
            'chat_count': len(chats),
            'message_count': self.meta['counts']['messages'],
            'source_count': self.meta['source_count'],
            'source_occurrences': self.meta['counts']['source_events'],
            'read_only': True,
            'chats': chats,
        }

    def _filters(self, chat_id: str, start: str, end: str, order: str) -> tuple[list[str], list]:
        known = {c['chat_id'] for c in self.overview()['chats']}
        if chat_id not in known | {'all'}:
            raise InputError('請先選擇有效的對象。')
        start = parse_day(start, '開始日期')
        end = parse_day(end, '結束日期')
        if start and end and start > end:
            raise InputError('開始日期不能晚於結束日期。')
        if order not in ('newest', 'oldest'):
            raise InputError('排序方式不正確。')
        where: list[str] = []
        params: list = []
        if chat_id != 'all':
            where.append('m.chat_id=?')
            params.append(chat_id)
        if start:
            where.append('m.date>=?')
            params.append(start)
        if end:
            where.append('m.date<=?')
            params.append(end)
        return where, params

    def search(
        self,
        chat_id: str,
        keyword: str = '',
        start: str = '',
        end: str = '',
        order: str = 'newest',
        page: int = 1,
        limit: int = 40,
    ) -> dict:
        terms = parse_terms(keyword)
        where, params = self._filters(chat_id, start, end, order)
        try:
            page = int(page)
            limit = int(limit)
        except (ValueError, TypeError) as exc:
            raise InputError('頁碼需為整數。') from exc
        if not 1 <= page <= 100000 or not 1 <= limit <= 100:
            raise InputError('頁碼或每頁筆數超出範圍。')

        fts = [t for t in terms if len(t) >= 3]
        strategy = (
            'trigram＋原文字串確認' if fts
            else '短詞原文字串搜尋' if terms
            else '依日期瀏覽'
        )
        if terms:
            if fts:
                where.append('v.id IN (SELECT rowid FROM variant_fts WHERE variant_fts MATCH ?)')
                params.append(' AND '.join('"' + t.replace('"', '""') + '"' for t in fts))
            for term in terms:
                where.append('instr(v.folded,?)>0')
                params.append(term)
            clause = ' AND '.join(where) if where else '1'
            base = ' FROM variants v JOIN messages m ON m.id=v.message_id WHERE ' + clause
            count_sql = 'SELECT count(DISTINCT m.id)' + base
            match_sql = 'SELECT m.id,MIN(v.id) AS match_variant_id' + base + ' GROUP BY m.id'
        else:
            clause = ' AND '.join(where) if where else '1'
            count_sql = 'SELECT count(*) FROM messages m WHERE ' + clause
            match_sql = (
                'SELECT m.id,m.primary_variant_id AS match_variant_id '
                'FROM messages m WHERE ' + clause
            )

        direction = 'DESC' if order == 'newest' else 'ASC'
        with self.connect() as db:
            total = db.execute(count_sql, params).fetchone()[0]
            query = (
                'WITH hit AS (' + match_sql + ''')
                SELECT m.id,m.local_id,m.chat_id,m.chat_seq,m.date,m.time,m.sender,
                       m.primary_variant_id,m.editorial_notes,m.rules_json,m.order_status,
                       c.label AS chat_label,v.id AS matched_variant_id,
                       v.sender AS matched_sender,v.body AS matched_body,
                       (SELECT count(*) FROM message_sources r WHERE r.message_id=m.id) AS source_count,
                       (SELECT group_concat(DISTINCT s.kind)
                          FROM message_sources r
                          JOIN source_events e ON e.event_id=r.event_id
                          JOIN sources s ON s.source_id=e.source_id
                         WHERE r.message_id=m.id) AS source_kinds
                FROM hit
                JOIN messages m ON m.id=hit.id
                JOIN chats c ON c.chat_id=m.chat_id
                JOIN variants v ON v.id=hit.match_variant_id
                ORDER BY m.date ''' + direction + ',m.time ' + direction
                + ',m.chat_id ASC,m.chat_seq ' + direction + ' LIMIT ? OFFSET ?'
            )
            found = [dict(row) for row in db.execute(query, params + [limit, (page - 1) * limit])]

        for item in found:
            item['excerpt'] = excerpt(item.pop('matched_body'), terms)
            raw_kinds = [k for k in (item['source_kinds'] or '').split(',') if k]
            raw_kinds.sort(key=self.kind_rank)
            item['source_kinds'] = [self.kind_label(k) for k in raw_kinds]
            item['has_notes'] = bool(item.pop('editorial_notes'))
            item['rules'] = json.loads(item.pop('rules_json'))
            item['archive_version'] = self.version

        return {
            'archive_version': self.version,
            'chat_id': chat_id,
            'keyword': keyword,
            'terms': terms,
            'start': start,
            'end': end,
            'order': order,
            'page': page,
            'limit': limit,
            'total': total,
            'pages': max(1, (total + limit - 1) // limit),
            'strategy': strategy,
            'results': found,
        }

    def _message(self, db: sqlite3.Connection, local_id: str) -> dict:
        row = db.execute(
            '''SELECT m.*,c.label AS chat_label,v.body AS original_body
               FROM messages m
               JOIN chats c ON c.chat_id=m.chat_id
               JOIN variants v ON v.id=m.primary_variant_id
               WHERE m.archive_version=? AND m.local_id=?''',
            (self.version, local_id),
        ).fetchone()
        if not row:
            raise InputError('找不到這則訊息。')
        return dict(row)

    def message(
        self,
        local_id: str,
        version: str = '',
        before: int = 5,
        after: int = 5,
    ) -> dict:
        self.check_version(version)
        try:
            before = int(before)
            after = int(after)
        except (ValueError, TypeError) as exc:
            raise InputError('前後文筆數需為整數。') from exc
        if not 0 <= before <= 50 or not 0 <= after <= 50:
            raise InputError('前後文各最多50則。')

        with self.connect() as db:
            selected = self._message(db, local_id)
            context = [
                dict(row)
                for row in db.execute(
                    '''SELECT m.local_id,m.chat_seq,m.date,m.time,m.sender,
                              m.order_status,m.editorial_notes,v.body AS original_body
                       FROM messages m
                       JOIN variants v ON v.id=m.primary_variant_id
                       WHERE m.chat_id=? AND m.chat_seq BETWEEN ? AND ?
                       ORDER BY m.chat_seq''',
                    (selected['chat_id'], max(1, selected['chat_seq'] - before), selected['chat_seq'] + after),
                )
            ]
            variants = [
                dict(row)
                for row in db.execute(
                    '''SELECT id,sender,body,ordinal,body_sha256
                       FROM variants
                       WHERE message_id=?
                       ORDER BY ordinal''',
                    (selected['id'],),
                )
            ]
            sources = [
                dict(row)
                for row in db.execute(
                    '''SELECT r.event_id,r.variant_id,r.match_rule,
                              e.source_id,e.source_seq,e.date,e.time,e.sender,
                              e.line_start,e.line_end,e.byte_start,e.byte_end,e.raw_sha256,
                              s.kind,s.filename,s.sha256 AS source_sha256
                       FROM message_sources r
                       JOIN source_events e ON e.event_id=r.event_id
                       JOIN sources s ON s.source_id=e.source_id
                       WHERE r.message_id=?''',
                    (selected['id'],),
                )
            ]

        sources.sort(key=lambda s: (self.kind_rank(s['kind']), s['source_id']))
        for src in sources:
            src['kind_label'] = self.kind_label(src['kind'])
        for variant in variants:
            variant['sources'] = [s['source_id'] for s in sources if s['variant_id'] == variant['id']]

        selected['rules'] = json.loads(selected.pop('rules_json'))
        selected.pop('id')
        selected['archive_version'] = self.version
        return {
            'message': selected,
            'context': context,
            'variants': variants,
            'sources': sources,
            'before': before,
            'after': after,
        }

    def source(self, event_id: str) -> dict:
        with self.connect() as db:
            row = db.execute(
                '''SELECT e.*,s.filename,s.kind,s.sha256 AS source_sha256,s.raw_bytes
                   FROM source_events e
                   JOIN sources s ON s.source_id=e.source_id
                   WHERE e.event_id=?''',
                (event_id,),
            ).fetchone()
        if not row:
            raise InputError('找不到原始來源。')
        item = dict(row)
        raw = item.pop('raw_bytes')
        fragment = raw[item['byte_start']:item['byte_end']]
        if hashlib.sha256(fragment).hexdigest() != item['raw_sha256']:
            raise RuntimeError('原始片段雜湊不符。')

        text = raw.decode('utf-8-sig')
        lines = re.split(r'\r\n|\r|\n', text)
        if lines and lines[-1] == '':
            lines.pop()
        lo = max(1, item['line_start'] - 3)
        hi = min(len(lines), item['line_end'] + 3)
        item['lines'] = [
            {
                'number': n,
                'text': lines[n - 1],
                'selected': item['line_start'] <= n <= item['line_end'],
            }
            for n in range(lo, hi + 1)
        ]
        item['raw_fragment'] = fragment.decode('utf-8')
        item['kind_label'] = self.kind_label(item['kind'])
        return item

    def source_file(self, source_id: str) -> dict:
        with self.connect() as db:
            row = db.execute(
                'SELECT filename,raw_bytes,sha256 FROM sources WHERE source_id=?',
                (source_id,),
            ).fetchone()
        if not row:
            raise InputError('找不到原始檔。')
        return dict(row)
