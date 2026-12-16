#!/usr/bin/env python3
"""僅限本機迴路（127.0.0.1）的唯讀 HTTP 搜尋服務入口。"""
from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from search_service import (
    DEFAULT_APP_ID,
    InputError,
    ROOT,
    SearchService,
    load_config,
    resolve_db_path,
    resolve_port,
)


def make_handler(service: SearchService, app_id: str | None = None, web_root: Path | None = None, *, allow_download=False):
    resolved_app_id = app_id or service.app_id or DEFAULT_APP_ID
    static_root = (web_root or (ROOT / 'web')).resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = 'LineChatSearch/1.0'
        sys_version = ''

        def log_message(self, format, *args):
            pass

        def headers_common(self):
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Cache-Control', 'no-store')
            self.send_header(
                'Content-Security-Policy',
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                "frame-ancestors 'none'; base-uri 'none'",
            )

        def reply(self, status, data, content_type='application/json; charset=utf-8', extra=None):
            if isinstance(data, dict):
                data = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            elif isinstance(data, str):
                data = data.encode('utf-8')
            self.send_response(status)
            self.headers_common()
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            port = self.server.server_port
            hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
            if len(self.headers.get_all('Host', [])) != 1 or self.headers.get('Host') not in hosts:
                return self.reply(403, {'error': '此入口僅供本機使用。'})
            origin = self.headers.get('Origin')
            if len(self.headers.get_all('Origin', [])) > 1 or (origin is not None and origin not in {f'http://{h}' for h in hosts}):
                return self.reply(403, {'error': '來源不符。'})

            url = urlsplit(self.path)
            params = parse_qs(url.query, keep_blank_values=True)

            def arg(key: str, default: str = '') -> str:
                return params.get(key, [default])[0]

            try:
                if url.path == '/api/health':
                    return self.reply(
                        200,
                        {
                            'status': 'ok',
                            'app_id': resolved_app_id,
                            'archive_version': service.version,
                            'read_only': True,
                        },
                    )
                if url.path == '/api/overview':
                    return self.reply(200, {**service.overview(), 'allow_download': allow_download})
                if url.path == '/api/search':
                    return self.reply(
                        200,
                        service.search(
                            arg('chat'),
                            arg('q'),
                            arg('start'),
                            arg('end'),
                            arg('order', 'newest'),
                            arg('page', '1'),
                            arg('limit', '40'),
                        ),
                    )
                if url.path == '/api/message':
                    return self.reply(
                        200,
                        service.message(
                            arg('id'),
                            arg('version'),
                            arg('before', '5'),
                            arg('after', '5'),
                        ),
                    )
                if url.path == '/api/source':
                    return self.reply(200, service.source(arg('event')))
                if url.path == '/api/download':
                    if not allow_download:
                        return self.reply(403, {'error': '原始檔下載已關閉。'})
                    source = service.source_file(arg('source'))
                    disposition = "attachment; filename*=UTF-8''" + quote(source['filename'], safe='')
                    return self.reply(
                        200,
                        source['raw_bytes'],
                        'text/plain; charset=utf-8',
                        {'Content-Disposition': disposition},
                    )
                static = {
                    '/': 'index.html',
                    '/index.html': 'index.html',
                    '/style.css': 'style.css',
                    '/app.js': 'app.js',
                }
                if url.path in static:
                    file_path = static_root / static[url.path]
                    types = {
                        '.html': 'text/html; charset=utf-8',
                        '.css': 'text/css; charset=utf-8',
                        '.js': 'text/javascript; charset=utf-8',
                    }
                    return self.reply(200, file_path.read_bytes(), types[file_path.suffix])
                if url.path == '/favicon.ico':
                    return self.reply(204, b'', 'image/x-icon')
                return self.reply(404, {'error': '找不到這個頁面。'})
            except InputError as exc:
                return self.reply(400, {'error': str(exc)})
            except Exception as exc:
                print('Request failed:', type(exc).__name__, file=sys.stderr, flush=True)
                return self.reply(500, {'error': '讀取資料時發生問題，請確認查詢庫與服務狀態。'})

        def do_POST(self):
            self.reply(405, {'error': '此工具唯讀，不提供寫入操作。'})

        do_PUT = do_POST
        do_PATCH = do_POST
        do_DELETE = do_POST

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description='啟動本機唯讀 LINE 對話搜尋網頁服務。')
    ap.add_argument('--host', choices=['127.0.0.1'], default='127.0.0.1', help='監聽位址（限定 127.0.0.1）')
    ap.add_argument('--port', type=int, default=None, help='監聽埠號（優先於 PORT 環境變數與 config.json，預設 4456）')
    ap.add_argument('--config', type=Path, default=None, help='設定檔路徑（預設讀 LINE_SEARCH_CONFIG 或 config.json）')
    ap.add_argument('--db', type=Path, default=None, help='直接指定 SQLite 查詢庫路徑')
    ap.add_argument('--allow-download', action='store_true', help='允許本機下載完整原始檔（無登入保護）')
    args = ap.parse_args()

    config = {}
    config_dir = ROOT
    if args.db is None:
        config, config_dir = load_config(args.config)
    elif args.config:
        config, config_dir = load_config(args.config)

    port = resolve_port(config, port_override=args.port)
    db_path = resolve_db_path(config, config_dir, db_override=args.db)
    service = SearchService(db_path)

    server = ThreadingHTTPServer((args.host, port), make_handler(service, app_id=config.get('app_id'), allow_download=args.allow_download))
    server.daemon_threads = True
    print(f'LINE 對話搜尋： http://{args.host}:{port}/', flush=True)
    print('無登入保護，本機其他程式可讀取對話。按 Ctrl+C 停止服務。', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
