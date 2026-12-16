#!/usr/bin/env python3
"""從 LINE 匯出純文字檔建立唯讀導出 SQLite FTS5 搜尋庫。所有來源檔案一律唯讀。"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path

from search_service import (
    DEFAULT_APP_ID,
    DEFAULT_KIND_LABELS,
    DEFAULT_KIND_PRIORITY,
    load_config,
    resolve_db_path,
    resolve_receipt_path,
)

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE chats(chat_id TEXT PRIMARY KEY,label TEXT NOT NULL,kind TEXT NOT NULL,message_count INTEGER NOT NULL,first_date TEXT,last_date TEXT);
CREATE TABLE sources(source_id TEXT PRIMARY KEY,chat_id TEXT NOT NULL REFERENCES chats(chat_id),kind TEXT NOT NULL,filename TEXT NOT NULL,sha256 TEXT NOT NULL,snapshot_path TEXT NOT NULL,raw_bytes BLOB NOT NULL);
CREATE TABLE source_events(event_id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(source_id),chat_id TEXT NOT NULL REFERENCES chats(chat_id),source_seq INTEGER NOT NULL,date TEXT NOT NULL,time TEXT NOT NULL,sender TEXT NOT NULL,body TEXT NOT NULL,line_start INTEGER NOT NULL,line_end INTEGER NOT NULL,byte_start INTEGER NOT NULL,byte_end INTEGER NOT NULL,raw_sha256 TEXT NOT NULL,UNIQUE(source_id,source_seq));
CREATE TABLE messages(id INTEGER PRIMARY KEY,archive_version TEXT NOT NULL,local_id TEXT NOT NULL,chat_id TEXT NOT NULL REFERENCES chats(chat_id),chat_seq INTEGER NOT NULL,date TEXT NOT NULL,time TEXT NOT NULL,sender TEXT NOT NULL,primary_event_id TEXT NOT NULL REFERENCES source_events(event_id),primary_variant_id INTEGER,display_body TEXT NOT NULL,editorial_notes TEXT NOT NULL,rules_json TEXT NOT NULL,order_status TEXT NOT NULL,includes_phone INTEGER NOT NULL,UNIQUE(archive_version,local_id),UNIQUE(chat_id,chat_seq));
CREATE TABLE variants(id INTEGER PRIMARY KEY,message_id INTEGER NOT NULL REFERENCES messages(id),sender TEXT NOT NULL,body TEXT NOT NULL,folded TEXT NOT NULL,ordinal INTEGER NOT NULL,body_sha256 TEXT NOT NULL,UNIQUE(message_id,ordinal));
CREATE TABLE message_sources(message_id INTEGER NOT NULL REFERENCES messages(id),event_id TEXT NOT NULL UNIQUE REFERENCES source_events(event_id),variant_id INTEGER NOT NULL REFERENCES variants(id),match_rule TEXT NOT NULL,PRIMARY KEY(message_id,event_id));
CREATE INDEX messages_chat_date ON messages(chat_id,date,chat_seq);
CREATE INDEX messages_date ON messages(date,chat_seq);
CREATE INDEX variants_message ON variants(message_id);
CREATE INDEX events_source_seq ON source_events(source_id,source_seq);
CREATE INDEX refs_message ON message_sources(message_id);
CREATE INDEX refs_variant ON message_sources(variant_id);
CREATE VIRTUAL TABLE variant_fts USING fts5(folded,content='variants',content_rowid='id',tokenize='trigram');
'''

# 常見日期標題行格式（繁體中文與英文 LINE 手機版／電腦版匯出）
_DATE_YMD_RE = re.compile(
    r'^(?P<y>\d{4})[./-](?P<m>\d{1,2})[./-](?P<d>\d{1,2})'
    r'(?:\s*(?:[（(][^）)\t]{1,12}[）)]|(?:星期|週)[一二三四五六日天]|'
    r'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day|sday|nesday|rsday|urday)?))?$',
    re.IGNORECASE,
)
_DATE_MDY_RE = re.compile(
    r'^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),?\s+)?(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{4})$',
    re.IGNORECASE,
)

# 常見時間前綴格式（24 小時制、中文上下午、英文 AM/PM）
_TIME_ZH_RE = re.compile(r'^(?P<ampm>上午|下午)\s*(?P<h>\d{1,2}):(?P<m>\d{2})$')
_TIME_EN_RE = re.compile(r'^(?P<h>\d{1,2}):(?P<m>\d{2})\s*(?P<ampm>AM|PM)$', re.IGNORECASE)
_TIME_24_RE = re.compile(r'^(?P<h>\d{1,2}):(?P<m>\d{2})$')

# 跨裝置媒體佔位符對應分類
_MEDIA_ALIASES = {
    '[照片]': 'photo',
    '[photo]': 'photo',
    '[圖片]': 'photo',
    '[影片]': 'video',
    '[video]': 'video',
    '[貼圖]': 'sticker',
    '[sticker]': 'sticker',
    '[語音訊息]': 'voice',
    '[voice message]': 'voice',
    '[聯絡資訊]': 'contact',
    '[contact]': 'contact',
    '[位置資訊]': 'location',
    '[location]': 'location',
}
_FILE_PREFIXES = ('[檔案]', '[file]')
_CALL_TIME_RE = re.compile(r'(?:通話時間|call\s+time)\s*(\d{1,2}:\d{2}(?::\d{2})?)', re.IGNORECASE)
_MISSED_CALL_TOKENS = ('未接來電', 'missed call')
_CANCELLED_CALL_TOKENS = ('已取消通話', '取消通話', 'canceled call', 'cancelled call')
_UNANSWERED_CALL_TOKENS = ('無人接聽', '未接聽', 'no answer')
_WITHDRAW_TOKENS = ('已收回訊息', 'unsent a message')


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def folded(text: str) -> str:
    return unicodedata.normalize('NFC', text).casefold()


def normalize_ws(text: str) -> str:
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFC', text)).strip()


def parse_date_header(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or '\t' in stripped:
        return None
    for pattern in (_DATE_YMD_RE, _DATE_MDY_RE):
        match = pattern.match(stripped)
        if match:
            try:
                parsed = date(int(match.group('y')), int(match.group('m')), int(match.group('d')))
                return parsed.isoformat()
            except ValueError:
                return None
    return None


def parse_time_token(token: str) -> str | None:
    stripped = token.strip()
    zh = _TIME_ZH_RE.match(stripped)
    if zh:
        hour, minute = int(zh.group('h')), int(zh.group('m'))
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        if zh.group('ampm') == '上午':
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return f'{hour:02d}:{minute:02d}'

    en = _TIME_EN_RE.match(stripped)
    if en:
        hour, minute = int(en.group('h')), int(en.group('m'))
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        if en.group('ampm').upper() == 'AM':
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return f'{hour:02d}:{minute:02d}'

    t24 = _TIME_24_RE.match(stripped)
    if t24:
        hour, minute = int(t24.group('h')), int(t24.group('m'))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f'{hour:02d}:{minute:02d}'
    return None


def _has_unclosed_leading_quote(text: str) -> bool:
    """判斷 LINE 匯出跨行訊息是否以未閉合的雙引號開頭。"""
    if not text.startswith('"'):
        return False
    # 計算非成對轉義後的雙引號總數，奇數代表尚未閉合
    return text.count('"') % 2 == 1


def _unquote_multiline_body(body: str, is_multiline: bool) -> str:
    """僅於多行雙引號包覆格式下還原 LINE 匯出外層引號與 "" 轉義。"""
    if is_multiline and len(body) >= 2 and body.startswith('"') and body.endswith('"'):
        return body[1:-1].replace('""', '"')
    return body


def _iter_raw_lines(raw_bytes: bytes):
    """逐行切分原始位元組，精準回傳 (line_no, byte_start, byte_end_no_eol, decoded_text)。"""
    bom_offset = 3 if raw_bytes.startswith(b'\xef\xbb\xbf') else 0
    pos = 0
    line_no = 0
    total = len(raw_bytes)
    while pos < total:
        line_no += 1
        line_start = pos
        # 尋找最近的行尾換行符號 (\r\n, \n, \r)
        nl = raw_bytes.find(b'\n', pos)
        cr = raw_bytes.find(b'\r', pos)
        if nl == -1 and cr == -1:
            content_end = total
            next_pos = total
        elif cr != -1 and (nl == -1 or cr < nl):
            content_end = cr
            next_pos = cr + 2 if (cr + 1 < total and raw_bytes[cr + 1:cr + 2] == b'\n') else cr + 1
        else:
            content_end = nl
            next_pos = nl + 1

        effective_start = bom_offset if (line_no == 1 and bom_offset) else line_start
        chunk = raw_bytes[effective_start:content_end]
        yield line_no, effective_start, content_end, chunk.decode('utf-8')
        pos = next_pos


def parse_line_export(raw_bytes: bytes, source_id: str, chat_id: str) -> list[dict]:
    """解析單份 LINE 匯出純文字檔並保留精準行號與位元組雜湊證據。"""
    events: list[dict] = []
    current_date: str | None = None
    active: dict | None = None
    in_quoted_multiline = False

    def finalize_active() -> None:
        nonlocal active, in_quoted_multiline
        if active is None:
            return
        body = _unquote_multiline_body('\n'.join(active['body_lines']), active['quoted'])
        fragment = raw_bytes[active['byte_start']:active['byte_end']]
        seq = len(events) + 1
        events.append({
            'event_id': f'{source_id}:E{seq:06d}',
            'source_id': source_id,
            'chat_id': chat_id,
            'source_seq': seq,
            'date': active['date'],
            'time': active['time'],
            'sender': active['sender'],
            'body': body,
            'line_start': active['line_start'],
            'line_end': active['line_end'],
            'byte_start': active['byte_start'],
            'byte_end': active['byte_end'],
            'raw_sha256': sha(fragment),
        })
        active = None
        in_quoted_multiline = False

    for line_no, b_start, b_end, text in _iter_raw_lines(raw_bytes):
        token = text.split('\t', 1)[0].strip()
        timed = bool(re.match(r'^(?:上午|下午|AM|PM)?\s*\d{1,2}[:：]\d', token, re.I))
        dated = bool(re.match(r'^(?:\w+,?\s+)?(?:\d{4}[./-]\d{1,2}[./-]\d{1,2}|\d{1,2}/\d{1,2}/\d{4})(?:\D|$)', text.strip()))
        if in_quoted_multiline and active is not None:
            if dated or (timed and '\t' in text) or text.count('\t') >= 2:
                raise ValueError(f'第 {line_no} 行疑似新紀錄，前一則引號未閉合')
            active['body_lines'].append(text)
            active['line_end'] = line_no
            active['byte_end'] = b_end
            joined = '\n'.join(active['body_lines'])
            if joined.count('"') % 2 == 0 and joined.endswith('"'):
                in_quoted_multiline = False
            continue

        parsed_date = parse_date_header(text)
        if parsed_date:
            finalize_active()
            current_date = parsed_date
            continue

        if dated or (timed and not (current_date and '\t' in text and parse_time_token(token))):
            raise ValueError(f'第 {line_no} 行日期或時間格式異常')
        if current_date and '\t' in text:
            parts = text.split('\t', 2)
            parsed_time = parse_time_token(parts[0])
            if parsed_time is not None:
                finalize_active()
                if len(parts) == 3:
                    sender = parts[1].strip()
                    body_first = parts[2]
                else:
                    sender = ''
                    body_first = parts[1]
                quoted = _has_unclosed_leading_quote(body_first)
                active = {
                    'date': current_date,
                    'time': parsed_time,
                    'sender': sender,
                    'body_lines': [body_first],
                    'line_start': line_no,
                    'line_end': line_no,
                    'byte_start': b_start,
                    'byte_end': b_end,
                    'quoted': quoted,
                }
                in_quoted_multiline = quoted
                continue

            raise ValueError(f'第 {line_no} 行時間欄位無法辨識')
        if active is not None and text.strip():
            # 無引號包覆的多行續行內容
            active['body_lines'].append(text)
            active['line_end'] = line_no
            active['byte_end'] = b_end
        elif not text.strip():
            finalize_active()
        elif current_date:
            raise ValueError(f'第 {line_no} 行無法歸屬訊息')

    if in_quoted_multiline or not (events or active):
        raise ValueError('引號未閉合或沒有可解析的訊息')
    finalize_active()
    return events


def _canonical_duration(text: str) -> str | None:
    match = _CALL_TIME_RE.fullmatch(text.strip().lstrip('☎').strip())
    if not match:
        return None
    parts = [str(int(p)) for p in match.group(1).split(':')]
    return ':'.join(parts)


def _classify_pair(ev_a: dict, ev_b: dict) -> tuple[int, str] | None:
    """判定同分鐘內兩份不同來源的事件是否對應同一則邏輯訊息。"""
    if ev_a['sender'] != ev_b['sender']:
        return None
    body_a, body_b = ev_a['body'], ev_b['body']
    if body_a == body_b:
        return (0, 'exact')

    norm_a, norm_b = normalize_ws(body_a), normalize_ws(body_b)
    if norm_a == norm_b:
        return (1, 'normalized_body')

    fold_a, fold_b = folded(body_a).strip(), folded(body_b).strip()

    # 檔案名稱補充（例如 [檔案] vs [檔案] 報表.pdf）
    is_plain_file_a = fold_a in _FILE_PREFIXES
    is_plain_file_b = fold_b in _FILE_PREFIXES
    has_named_file_a = any(fold_a.startswith(p + ' ') for p in _FILE_PREFIXES)
    has_named_file_b = any(fold_b.startswith(p + ' ') for p in _FILE_PREFIXES)
    if (is_plain_file_a and has_named_file_b) or (is_plain_file_b and has_named_file_a):
        return (2, 'file_name')

    # 媒體佔位符差異（例如 [照片] vs [Photo]）
    media_a = _MEDIA_ALIASES.get(fold_a)
    media_b = _MEDIA_ALIASES.get(fold_b)
    if media_a and media_a == media_b:
        return (3, 'media_placeholder')

    # 通話時間格式差異（例如 ☎ 通話時間 03:12 vs 通話時間 3:12）
    dur_a, dur_b = _canonical_duration(body_a), _canonical_duration(body_b)
    if dur_a and dur_a == dur_b:
        return (4, 'call_duration')

    # 通話狀態與撤回訊息差異
    for priority, rule_name, tokens in (
        (5, 'missed_call', _MISSED_CALL_TOKENS),
        (5, 'cancelled_call', _CANCELLED_CALL_TOKENS),
        (5, 'unanswered_call', _UNANSWERED_CALL_TOKENS),
        (6, 'self_withdrawal_label', _WITHDRAW_TOKENS),
    ):
        if fold_a in tokens and fold_b in tokens:
            return (priority, rule_name)

    # 相簿補充資訊（例如「建立相簿「...」」vs「建立相簿「...」（共 4 張照片）」）
    if ('相簿' in fold_a or 'album' in fold_a) and ('相簿' in fold_b or 'album' in fold_b):
        short, long = sorted((norm_a, norm_b), key=len)
        if long.startswith(short) and re.fullmatch(r'（共 \d+ 張照片）', long[len(short):]):
            return (7, 'album_details')

    # 同金額無法識別付款，僅接受前面的原文比對。
    return None


def merge_chat_events(
    chat_id: str,
    ordered_sources: list[dict],
    events_by_source: dict[str, list[dict]],
) -> list[dict]:
    """將同一聊天室的多份來源事件按時間軸與配對規則整併為統一邏輯訊息。"""
    source_kind_map = {src['source_id']: src['kind'] for src in ordered_sources}
    buckets: dict[tuple[str, str], dict[str, list[dict]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for src in ordered_sources:
        sid = src['source_id']
        for ev in events_by_source[sid]:
            buckets[(ev['date'], ev['time'])][sid].append(ev)

    merged: list[dict] = []
    for day_str, time_str in sorted(buckets.keys()):
        per_source = buckets[(day_str, time_str)]
        slots: list[dict] = []
        source_slot_positions: dict[str, list[int]] = collections.defaultdict(list)

        for src in ordered_sources:
            sid = src['source_id']
            src_events = per_source.get(sid)
            if not src_events:
                continue

            if not slots:
                for ev in src_events:
                    idx = len(slots)
                    slots.append({
                        'primary': ev,
                        'refs': [(ev, 'primary')],
                        'used_sources': {sid},
                    })
                    source_slot_positions[sid].append(idx)
                continue

            # 收集該來源與現有槽位的所有候選配對，優先匹配高信心規則（exact -> 語意規則）
            candidates: list[tuple[int, int, int, int, str]] = []
            for ev_idx, ev in enumerate(src_events):
                for slot_idx, slot in enumerate(slots):
                    if sid in slot['used_sources']:
                        continue
                    matched = _classify_pair(slot['primary'], ev)
                    if matched is not None and all(_classify_pair(ref, ev) for ref, _ in slot['refs'][1:]):
                        rank, rule = matched
                        candidates.append((rank, abs(slot_idx - ev_idx), ev_idx, slot_idx, rule))

            candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
            assigned_ev: dict[int, tuple[int, str]] = {}
            assigned_slots: set[int] = set()
            # 兩端都必須只有一個最高優先候選，歧義不可降級再配。
            by_event, by_slot = collections.defaultdict(list), collections.defaultdict(list)
            for rank, _, i, j, _ in candidates:
                by_event[i].append(rank)
                by_slot[j].append(rank)
            for rank, _dist, ev_idx, slot_idx, rule in candidates:
                if any(ranks[0] != rank or ranks[:2] == [rank, rank]
                       for ranks in (by_event[ev_idx], by_slot[slot_idx])):
                    continue
                if ev_idx in assigned_ev or slot_idx in assigned_slots:
                    continue
                assigned_ev[ev_idx] = (slot_idx, rule)
                assigned_slots.add(slot_idx)

            for ev_idx, ev in enumerate(src_events):
                if ev_idx in assigned_ev:
                    slot_idx, rule = assigned_ev[ev_idx]
                    slots[slot_idx]['refs'].append((ev, rule))
                    slots[slot_idx]['used_sources'].add(sid)
                    source_slot_positions[sid].append(slot_idx)
                else:
                    slot_idx = len(slots)
                    slots.append({
                        'primary': ev,
                        'refs': [(ev, 'single_source')],
                        'used_sources': {sid},
                    })
                    source_slot_positions[sid].append(slot_idx)

        # 檢查同一分鐘內各來源相對次序是否與整併次序一致
        reordered = any(
            positions != sorted(positions)
            for positions in source_slot_positions.values()
            if len(positions) > 1
        )
        order_status = 'reordered_within_minute' if reordered else ''

        for slot in slots:
            primary_ev = slot['primary']
            variant_groups: dict[tuple[str, str], list[str]] = collections.OrderedDict()
            source_refs = []
            rules_set: set[str] = set()
            includes_phone = False

            for ev, rule in slot['refs']:
                key = (ev['sender'], ev['body'])
                variant_groups.setdefault(key, []).append(ev['event_id'])
                source_refs.append({
                    'source_id': ev['source_id'],
                    'event_id': ev['event_id'],
                    'match_rule': rule,
                })
                if rule not in ('primary', 'exact', 'single_source'):
                    rules_set.add(rule)
                if source_kind_map[ev['source_id']] == 'phone':
                    includes_phone = True

            variants = [
                {
                    'sender': sender,
                    'body': body,
                    'source_event_ids': event_ids,
                }
                for (sender, body), event_ids in variant_groups.items()
            ]
            rules = sorted(rules_set)
            notes = ''
            if len(variants) > 1 or rules:
                notes = '此則訊息在不同匯出來源的原文呈現有差異，已完整保留所有版本以供核對。'

            merged.append({
                'chat_id': chat_id,
                'date': day_str,
                'time': time_str,
                'sender': primary_ev['sender'],
                'primary_event_id': primary_ev['event_id'],
                'display_body': primary_ev['body'],
                'editorial_notes': notes,
                'rules': rules,
                'order_status': order_status,
                'includes_phone': includes_phone,
                'variants': variants,
                'source_refs': source_refs,
            })

    return merged


def _relative_label(path: Path, base_dir: Path) -> str:
    try:
        return str(path.resolve().relative_to(base_dir.resolve()))
    except ValueError:
        return path.name


def _private_dir(path: Path) -> None:
    if path != path.parent and not path.is_dir():
        _private_dir(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)


def write_json_exclusive(path: Path, data: dict) -> None:
    _private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def build_from_config(
    config_path: str | Path | None = None,
    output_override: str | Path | None = None,
    receipt_override: str | Path | None = None,
    write_receipt: bool = True,
) -> dict:
    """讀取設定檔、唯讀解析所有 LINE 匯出檔並建立導出 SQLite 搜尋庫。"""
    config, config_dir = load_config(config_path)
    output = resolve_db_path(config, config_dir, db_override=output_override, for_write=True)
    receipt = (
        resolve_receipt_path(config, config_dir, receipt_override=receipt_override)
        if write_receipt
        else None
    )

    if output.exists():
        raise FileExistsError(
            f'目標資料庫已存在：{output}。為避免意外覆寫既有資料，請先手動移走舊檔，或使用 --output 指定新路徑。'
        )
    if receipt and receipt.exists():
        raise FileExistsError(
            f'目標收據檔已存在：{receipt}。請先手動移走舊檔，或使用 --receipt 指定新路徑（或加上 --no-receipt）。'
        )

    probe = sqlite3.connect(':memory:')
    try:
        probe.execute("CREATE VIRTUAL TABLE probe USING fts5(body,tokenize='trigram')")
    except sqlite3.OperationalError as exc:
        raise RuntimeError('建庫需要 SQLite FTS5 與 trigram，請檢查 Python 的 SQLite 支援。') from exc
    finally:
        probe.close()

    chats_cfg = config.get('chats')
    if not isinstance(chats_cfg, list) or not chats_cfg:
        raise ValueError('設定檔中必須至少包含一個 chats 項目。')

    app_id = str(config.get('app_id', DEFAULT_APP_ID))
    kind_labels = {**DEFAULT_KIND_LABELS, **(config.get('source_kind_labels') or {})}
    kind_priority = list(config.get('source_kind_priority') or DEFAULT_KIND_PRIORITY)

    def kind_rank(kind: str) -> tuple[int, str]:
        try:
            return (kind_priority.index(kind), kind)
        except ValueError:
            return (len(kind_priority), kind)

    seen_chat_ids: set[str] = set()
    seen_source_ids: set[str] = set()
    input_records: list[dict] = []
    prepared_chats: list[dict] = []

    for chat_cfg in chats_cfg:
        chat_id = str(chat_cfg['chat_id']).strip()
        if not chat_id or chat_id == 'all' or ':' in chat_id:
            raise ValueError(f'無效的 chat_id：{chat_id!r}（不可為空、不可為 all、不可含冒號）')
        if chat_id in seen_chat_ids:
            raise ValueError(f'設定檔中重複的 chat_id：{chat_id}')
        seen_chat_ids.add(chat_id)

        label = str(chat_cfg.get('label') or chat_id)
        chat_kind = str(chat_cfg.get('kind') or 'direct')
        raw_sources = chat_cfg.get('sources') or []
        if not raw_sources:
            raise ValueError(f'聊天室 {chat_id} 尚未設定任何來源檔案（sources）。')

        sources_list: list[dict] = []
        for idx, src_cfg in enumerate(raw_sources):
            source_id = str(src_cfg['source_id']).strip()
            if not source_id or source_id in seen_source_ids:
                raise ValueError(f'無效或重複的 source_id：{source_id!r}')
            seen_source_ids.add(source_id)

            src_kind = str(src_cfg.get('kind') or 'legacy').strip()
            raw_path = Path(src_cfg['path']).expanduser()
            resolved_path = raw_path.resolve() if raw_path.is_absolute() else (config_dir / raw_path).resolve()
            if not resolved_path.is_file():
                raise FileNotFoundError(f'找不到來源匯出檔：{resolved_path}')

            raw_bytes = resolved_path.read_bytes()
            digest = sha(raw_bytes)
            rel_path = _relative_label(resolved_path, config_dir)
            input_records.append({
                'source_id': source_id,
                'path': rel_path,
                'resolved_path': resolved_path,
                'sha256': digest,
                'bytes': len(raw_bytes),
            })
            sources_list.append({
                'source_id': source_id,
                'chat_id': chat_id,
                'kind': src_kind,
                'filename': resolved_path.name,
                'snapshot_path': rel_path,
                'sha256': digest,
                'raw_bytes': raw_bytes,
                'config_index': idx,
            })

        # 按來源類型優先序與設定檔順序排列，確保主版本與整併結果具決定性
        sources_list.sort(key=lambda s: (kind_rank(s['kind']), s['config_index']))
        events_by_source = {
            src['source_id']: parse_line_export(src['raw_bytes'], src['source_id'], chat_id)
            for src in sources_list
        }
        merged_messages = merge_chat_events(chat_id, sources_list, events_by_source)
        prepared_chats.append({
            'chat_id': chat_id,
            'label': label,
            'kind': chat_kind,
            'sources': sources_list,
            'events_by_source': events_by_source,
            'messages': merged_messages,
        })

    digest_payload = [
        {'source_id': r['source_id'], 'path': r['path'], 'sha256': r['sha256'], 'bytes': r['bytes']}
        for r in input_records
    ]
    input_digest = sha(
        json.dumps(digest_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    )
    version = f'line-{datetime.now(timezone.utc).strftime("%Y%m%d")}-{input_digest[:12]}'

    _private_dir(output.parent)
    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)

    connection = sqlite3.connect(output)
    connection.execute('PRAGMA journal_mode=DELETE')
    connection.execute('PRAGMA synchronous=FULL')
    connection.executescript(SCHEMA)

    counts = collections.Counter()
    total_sources = 0
    chat_order = [c['chat_id'] for c in prepared_chats]

    try:
        with connection:
            for chat in prepared_chats:
                msgs = chat['messages']
                first_date = msgs[0]['date'] if msgs else ''
                last_date = msgs[-1]['date'] if msgs else ''
                connection.execute(
                    'INSERT INTO chats VALUES(?,?,?,?,?,?)',
                    (chat['chat_id'], chat['label'], chat['kind'], len(msgs), first_date, last_date),
                )

                for src in chat['sources']:
                    total_sources += 1
                    connection.execute(
                        'INSERT INTO sources VALUES(?,?,?,?,?,?,?)',
                        (
                            src['source_id'],
                            src['chat_id'],
                            src['kind'],
                            src['filename'],
                            src['sha256'],
                            src['snapshot_path'],
                            src['raw_bytes'],
                        ),
                    )
                    ev_rows = [
                        (
                            e['event_id'],
                            e['source_id'],
                            e['chat_id'],
                            e['source_seq'],
                            e['date'],
                            e['time'],
                            e['sender'],
                            e['body'],
                            e['line_start'],
                            e['line_end'],
                            e['byte_start'],
                            e['byte_end'],
                            e['raw_sha256'],
                        )
                        for e in chat['events_by_source'][src['source_id']]
                    ]
                    connection.executemany(
                        'INSERT INTO source_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        ev_rows,
                    )
                    counts['source_events'] += len(ev_rows)

                for seq, msg in enumerate(msgs, 1):
                    local_id = f"{chat['chat_id']}:M{seq:06d}"
                    cursor = connection.execute(
                        '''INSERT INTO messages(
                               archive_version,local_id,chat_id,chat_seq,date,time,sender,
                               primary_event_id,display_body,editorial_notes,rules_json,
                               order_status,includes_phone
                           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                        (
                            version,
                            local_id,
                            chat['chat_id'],
                            seq,
                            msg['date'],
                            msg['time'],
                            msg['sender'],
                            msg['primary_event_id'],
                            msg['display_body'],
                            msg['editorial_notes'],
                            json.dumps(msg['rules'], ensure_ascii=False),
                            msg['order_status'],
                            int(msg['includes_phone']),
                        ),
                    )
                    mid = cursor.lastrowid
                    variant_map: dict[str, int] = {}
                    primary_vid = None

                    for ordinal, variant in enumerate(msg['variants'], 1):
                        vid = connection.execute(
                            'INSERT INTO variants(message_id,sender,body,folded,ordinal,body_sha256) VALUES(?,?,?,?,?,?)',
                            (
                                mid,
                                variant['sender'],
                                variant['body'],
                                folded(variant['body']),
                                ordinal,
                                sha(variant['body'].encode('utf-8')),
                            ),
                        ).lastrowid
                        for eid in variant['source_event_ids']:
                            variant_map[eid] = vid
                            if eid == msg['primary_event_id']:
                                primary_vid = vid
                        counts['variants'] += 1

                    if primary_vid is None:
                        raise RuntimeError('缺少主版本')
                    connection.execute(
                        'UPDATE messages SET primary_variant_id=? WHERE id=?',
                        (primary_vid, mid),
                    )
                    for ref in msg['source_refs']:
                        connection.execute(
                            'INSERT INTO message_sources VALUES(?,?,?,?)',
                            (mid, ref['event_id'], variant_map[ref['event_id']], ref['match_rule']),
                        )
                        counts['source_refs'] += 1
                    counts['messages'] += 1

            if counts['source_refs'] != counts['source_events']:
                raise RuntimeError('來源筆數不符')
            connection.execute("INSERT INTO variant_fts(variant_fts) VALUES('rebuild')")
            connection.execute("INSERT INTO variant_fts(variant_fts,rank) VALUES('integrity-check',1)")

            metadata = {
                'app_id': app_id,
                'schema_version': '1',
                'archive_version': version,
                'input_digest': input_digest,
                'created_at': datetime.now(timezone.utc).isoformat(),
                'counts': dict(counts),
                'source_count': total_sources,
                'chat_count': len(prepared_chats),
                'chat_order': chat_order,
                'kind_labels': kind_labels,
                'kind_priority': kind_priority,
                'search_semantics': '原始版本內全部詞AND；Unicode NFC+casefold；3字以上trigram預篩＋literal instr；1至2字literal掃描；整併註記不進入搜尋索引',
                'source_read_policy': 'original LINE export files are never modified; app connections use mode=ro and query_only=ON',
            }
            for key, value in metadata.items():
                connection.execute(
                    'INSERT INTO metadata VALUES(?,?)',
                    (key, json.dumps(value, ensure_ascii=False)),
                )

        if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise RuntimeError('資料庫完整性檢查失敗')
        if connection.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('外鍵檢查失敗')
        connection.execute('PRAGMA optimize')
    finally:
        connection.close()

    # 建庫完成後再度確認所有原始輸入檔雜湊皆未變動
    unchanged = []
    for item in input_records:
        current_sha = sha(item['resolved_path'].read_bytes())
        if current_sha != item['sha256']:
            raise RuntimeError('建庫期間輸入檔案變更')
        unchanged.append({
            'source_id': item['source_id'],
            'path': item['path'],
            'sha256': item['sha256'],
            'bytes': item['bytes'],
        })

    result = {
        'archive_version': version,
        'database': _relative_label(output, config_dir),
        'database_sha256': sha(output.read_bytes()),
        'database_bytes': output.stat().st_size,
        'counts': dict(counts),
        'input_files': unchanged,
        'all_inputs_unchanged': True,
        'schema_version': 1,
        'fts5_integrity': 'ok',
        'sqlite_integrity': 'ok',
    }
    if receipt:
        write_json_exclusive(receipt, result)
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description='從 LINE 匯出 .txt 建立本機唯讀 SQLite FTS5 索引庫。')
    ap.add_argument('--config', type=Path, help='設定檔路徑（預設讀取 LINE_SEARCH_CONFIG 或 config.json）')
    ap.add_argument('--output', type=Path, help='覆寫輸出 SQLite 資料庫路徑')
    ap.add_argument('--receipt', type=Path, help='覆寫建庫收據 JSON 輸出路徑')
    ap.add_argument('--no-receipt', action='store_true', help='不寫出建庫收據 JSON 檔')
    args = ap.parse_args()

    result = build_from_config(
        config_path=args.config,
        output_override=args.output,
        receipt_override=args.receipt,
        write_receipt=not args.no_receipt,
    )
    summary = {k: v for k, v in result.items() if k != 'input_files'}
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
