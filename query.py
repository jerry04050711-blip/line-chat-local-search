#!/usr/bin/env python3
"""無須啟動 HTTP 伺服器的本機 JSON 查詢入口，供腳本與命令列檢索使用。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from search_service import InputError, ROOT, SearchService, load_config, resolve_db_path


def main() -> None:
    ap = argparse.ArgumentParser(description='本機唯讀 LINE 對話 JSON 查詢工具。')
    ap.add_argument('--config', type=Path, default=None, help='設定檔路徑（預設讀 LINE_SEARCH_CONFIG 或 config.json）')
    ap.add_argument('--db', type=Path, default=None, help='直接指定 SQLite 查詢庫路徑')
    ap.add_argument('--chat', help='聊天室 ID 或顯示名稱；填 all 為跨對象搜尋')
    ap.add_argument('--keyword', default='', help='關鍵字（空白分隔代表同時符合 AND）')
    ap.add_argument('--start', default='', help='開始日期 YYYY-MM-DD')
    ap.add_argument('--end', default='', help='結束日期 YYYY-MM-DD')
    ap.add_argument('--order', choices=['newest', 'oldest'], default='newest', help='時間排序方式')
    ap.add_argument('--page', type=int, default=1, help='頁碼（從 1 起算）')
    ap.add_argument('--limit', type=int, default=20, help='每頁筆數（1–100）')
    ap.add_argument('--message-id', help='查詢指定訊息的前後文與所有來源版本')
    ap.add_argument('--version', default='', help='驗證資料版本號（可選）')
    ap.add_argument('--before', type=int, default=5, help='前文則數（0–50）')
    ap.add_argument('--after', type=int, default=5, help='後文則數（0–50）')
    ap.add_argument('--event-id', help='檢視單一原始匯出事件與原文行號片段')
    ap.add_argument('--overview', action='store_true', help='輸出資料庫總覽與聊天室清單')
    args = ap.parse_args()

    config = {}
    config_dir = ROOT
    if args.db is None:
        config, config_dir = load_config(args.config)
    elif args.config:
        config, config_dir = load_config(args.config)

    db_path = resolve_db_path(config, config_dir, db_override=args.db)
    service = SearchService(db_path)

    try:
        if args.overview:
            result = service.overview()
        elif args.event_id:
            result = service.source(args.event_id)
        elif args.message_id:
            result = service.message(args.message_id, args.version, args.before, args.after)
        else:
            chat = args.chat or ''
            labels = {c['label']: c['chat_id'] for c in service.overview()['chats']}
            chat = labels.get(chat, chat)
            result = service.search(chat, args.keyword, args.start, args.end, args.order, args.page, args.limit)
    except InputError as exc:
        ap.error(str(exc))

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
