"""LINE 對話本機搜尋工具的單元與整合測試（僅使用暫存目錄與純虛構範例）。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import socket
from http.client import HTTPConnection
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import make_handler  # noqa: E402
from build_db import build_from_config, parse_line_export, merge_chat_events  # noqa: E402
from search_service import InputError, SearchService  # noqa: E402


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LineChatSearchTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_path = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.config_path = ROOT / 'config.example.json'
        cls.db_path = cls.tmp_path / 'archive.sqlite3'
        cls.receipt_path = cls.tmp_path / 'build_receipt.json'
        cls.build_result = build_from_config(
            config_path=cls.config_path,
            output_override=cls.db_path,
            receipt_override=cls.receipt_path,
            write_receipt=True,
        )
        cls.db_sha_before = sha256_bytes(cls.db_path.read_bytes())
        cls.service = SearchService(cls.db_path)

    def test_01_build_and_overview_integrity(self) -> None:
        self.assertTrue(self.build_result['all_inputs_unchanged'])
        self.assertEqual(self.build_result['sqlite_integrity'], 'ok')
        self.assertEqual(self.build_result['fts5_integrity'], 'ok')
        self.assertTrue(self.receipt_path.is_file())
        if os.name == 'posix':
            self.assertEqual(self.receipt_path.stat().st_mode & 0o777, 0o600)

        counts = self.build_result['counts']
        # 手機版 18 則 + 電腦版 18 則 = 36 則原始事件；17 則共同整併 + 各 1 則獨有 = 19 則邏輯訊息
        self.assertEqual(counts['source_events'], 36)
        self.assertEqual(counts['source_refs'], 36)
        self.assertEqual(counts['messages'], 19)
        self.assertGreater(counts['variants'], counts['messages'])

        overview = self.service.overview()
        self.assertTrue(overview['read_only'])
        self.assertEqual(overview['chat_count'], 1)
        self.assertEqual(overview['message_count'], 19)
        self.assertEqual(overview['source_count'], 2)
        self.assertEqual(overview['source_occurrences'], 36)
        self.assertEqual(overview['chats'][0]['chat_id'], 'project-team')
        self.assertEqual(overview['chats'][0]['label'], '專案討論群')
        self.assertEqual(overview['chats'][0]['first_date'], '2026-05-01')
        self.assertEqual(overview['chats'][0]['last_date'], '2026-05-03')

    def test_02_keyword_and_date_search_semantics(self) -> None:
        # 1 字短詞
        one_char = self.service.search('project-team', '喝')
        self.assertEqual(one_char['strategy'], '短詞原文字串搜尋')
        self.assertGreaterEqual(one_char['total'], 2)

        # 2 字短詞
        two_char = self.service.search('project-team', '燒肉')
        self.assertEqual(two_char['total'], 2)

        # 3 字以上 trigram 搜尋
        trigram = self.service.search('project-team', '燕麥奶')
        self.assertEqual(trigram['strategy'], 'trigram＋原文字串確認')
        self.assertEqual(trigram['total'], 2)

        # 多關鍵字 AND 搜尋
        and_hit = self.service.search('project-team', '咖啡 燕麥奶')
        self.assertEqual(and_hit['total'], 1)
        self.assertIn('熱美式咖啡', and_hit['results'][0]['excerpt'])

        and_miss = self.service.search('project-team', '燕麥奶 燒肉')
        self.assertEqual(and_miss['total'], 0)

        # 標點單號與 ASCII 大小寫不敏感
        upper_sku = self.service.search('all', 'DEMO-SKU-MOON')
        lower_sku = self.service.search('all', 'demo-sku-moon')
        self.assertEqual(upper_sku['total'], 1)
        self.assertEqual([r['local_id'] for r in upper_sku['results']], [r['local_id'] for r in lower_sku['results']])

        # 特殊字元原字面比對（%、_、"）
        self.assertEqual(self.service.search('project-team', '10%')['total'], 1)
        self.assertEqual(self.service.search('project-team', 'demo_batch_moon')['total'], 1)
        self.assertEqual(self.service.search('project-team', '"確認版"')['total'], 1)

        # 類 SQL / HTML 字串安全處理
        self.assertEqual(self.service.search('all', "' OR 1=1 --")['total'], 0)
        self.assertEqual(self.service.search('all', '<script>')['total'], 0)

        # 系統訊息與付款通知
        self.assertEqual(self.service.search('project-team', 'LINE Pay')['total'], 1)
        sys_msg = self.service.search('project-team', '聚餐投票')
        self.assertEqual(sys_msg['total'], 1)
        self.assertEqual(sys_msg['results'][0]['matched_sender'], '')

        # 整併註記不應被索引搜尋命中
        self.assertEqual(self.service.search('all', '原文呈現有差異')['total'], 0)

        # 日期範圍與排序
        day2_newest = self.service.search('project-team', '', start='2026-05-02', end='2026-05-02', order='newest')
        day2_oldest = self.service.search('project-team', '', start='2026-05-02', end='2026-05-02', order='oldest')
        self.assertEqual(day2_newest['strategy'], '依日期瀏覽')
        self.assertEqual(day2_newest['total'], 6)
        self.assertEqual(
            [r['local_id'] for r in day2_newest['results']],
            list(reversed([r['local_id'] for r in day2_oldest['results']])),
        )

    def test_03_multiversion_variant_alignment_and_rules(self) -> None:
        # 搜尋僅存在於電腦版變體的 PDF 檔名
        file_hit = self.service.search('project-team', 'FAKEORDERMOON.pdf')
        self.assertEqual(file_hit['total'], 1)
        item = file_hit['results'][0]
        self.assertIn('file_name', item['rules'])
        self.assertEqual(item['source_kinds'], ['手機版', '電腦版'])
        self.assertNotEqual(item['matched_variant_id'], item['primary_variant_id'])

        detail = self.service.message(item['local_id'], self.service.version, before=2, after=2)
        self.assertEqual(len(detail['variants']), 2)
        self.assertEqual(len(detail['sources']), 2)
        self.assertTrue(detail['message']['editorial_notes'])

        # 搜尋僅存在於電腦版的英文媒體標記 [Photo]
        photo_hit = self.service.search('project-team', '[Photo]')
        self.assertEqual(photo_hit['total'], 1)
        self.assertIn('media_placeholder', photo_hit['results'][0]['rules'])

        # 搜尋電腦版補充的相簿照片數
        album_hit = self.service.search('project-team', '4 張照片')
        self.assertEqual(album_hit['total'], 1)
        self.assertIn('album_details', album_hit['results'][0]['rules'])

        # 檢查通話時間格式差異整併
        call_hit = self.service.search('project-team', '通話時間')
        self.assertEqual(call_hit['total'], 1)
        self.assertIn('call_duration', call_hit['results'][0]['rules'])

        # 檢查單一來源獨有訊息（手機版早安、電腦版訂位完成）
        phone_only = self.service.search('project-team', '咖啡清單')
        self.assertEqual(phone_only['total'], 1)
        self.assertEqual(phone_only['results'][0]['source_kinds'], ['手機版'])

        desktop_only = self.service.search('project-team', '桌號 DEMO-TABLE')
        self.assertEqual(desktop_only['total'], 1)
        self.assertEqual(desktop_only['results'][0]['source_kinds'], ['電腦版'])

    def test_04_context_order_notice_multiline_and_raw_evidence(self) -> None:
        # 檢查 11:00 同分鐘兩版次序交換提示與前後文
        hit = self.service.search('project-team', '下午一點對帳')
        self.assertEqual(hit['total'], 1)
        local_id = hit['results'][0]['local_id']
        detail = self.service.message(local_id, self.service.version, before=3, after=3)
        self.assertEqual(detail['message']['order_status'], 'reordered_within_minute')
        self.assertEqual(len(detail['context']), 7)
        self.assertIn(local_id, [c['local_id'] for c in detail['context']])

        # 驗證每個來源事件片段的位元組範圍、雜湊與行號
        for src in detail['sources']:
            ev = self.service.source(src['event_id'])
            raw_file = self.service.source_file(src['source_id'])['raw_bytes']
            self.assertEqual(ev['raw_fragment'].encode('utf-8'), raw_file[src['byte_start']:src['byte_end']])
            self.assertTrue(any(line['selected'] for line in ev['lines']))

        # 驗證雙引號跨行訊息（09:05）保留換行且涵蓋多行
        multiline_hit = self.service.search('project-team', '熱美式咖啡 燕麥奶')
        self.assertEqual(multiline_hit['total'], 1)
        ml_detail = self.service.message(multiline_hit['results'][0]['local_id'])
        self.assertIn('\n1. 熱美式咖啡\n2. 冰拿鐵（可換燕麥奶）', ml_detail['message']['original_body'])
        ml_source = self.service.source(ml_detail['sources'][0]['event_id'])
        self.assertGreater(ml_source['line_end'], ml_source['line_start'])

    def test_05_invalid_inputs_and_read_only_guard(self) -> None:
        invalid_calls = [
            lambda: self.service.search(''),
            lambda: self.service.search('nonexistent'),
            lambda: self.service.search('project-team', start='2026-05-03', end='2026-05-01'),
            lambda: self.service.search('project-team', start='2026-02-30'),
            lambda: self.service.search('project-team', page=0),
            lambda: self.service.search('project-team', limit=101),
            lambda: self.service.message('project-team:M000001', version='wrong-version'),
            lambda: self.service.message('project-team:M000001', before=51),
        ]
        for call in invalid_calls:
            with self.assertRaises(InputError):
                call()

        # 驗證 SQLite 唯讀連線確實禁止寫入
        with self.service.connect() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("UPDATE metadata SET value=value WHERE key='app_id'")

        # 確認查詢庫檔案在所有操作後完全未變動
        self.assertEqual(sha256_bytes(self.db_path.read_bytes()), self.db_sha_before)

    def test_06_http_server_api_and_security(self) -> None:
        # 以成對通訊端傳送真正的 HTTP 請求，不開監聽埠。
        class LocalConnection(HTTPConnection):
            def connect(self):
                self.sock, self.peer = socket.socketpair()
                self.sock.settimeout(5)

            def getresponse(self):
                server.process_request(self.peer, server.server_address)
                return super().getresponse()

        class LocalHandler(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(LocalConnection, req)

        urlopen = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalHandler()).open
        base = 'http://127.0.0.1:0'
        with ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.service), bind_and_activate=False) as server:
            server.server_port = 0
            # 健康檢查（不洩漏本機路徑）
            with urlopen(f'{base}/api/health') as resp:
                self.assertEqual(resp.status, 200)
                health = json.load(resp)
                self.assertEqual(health['status'], 'ok')
                self.assertTrue(health['read_only'])
                self.assertNotIn('root', health)
                self.assertEqual(resp.headers.get('X-Content-Type-Options'), 'nosniff')
                self.assertIn("default-src 'self'", resp.headers.get('Content-Security-Policy', ''))

            # 靜態首頁
            with urlopen(f'{base}/') as resp:
                self.assertEqual(resp.status, 200)
                html = resp.read().decode('utf-8')
                self.assertIn('對話檔案・本機搜尋', html)

            # 搜尋與下載原始檔
            qs = urllib.parse.urlencode({'chat': 'project-team', 'q': '出貨單 FAKE-ORDER-MOON'})
            with urlopen(f'{base}/api/search?{qs}') as resp:
                self.assertEqual(resp.status, 200)
                payload = json.load(resp)
                self.assertEqual(payload['total'], 2)

            for req in (
                f'{base}/api/download?source=project-team-phone',
                urllib.request.Request(f'{base}/api/source?event=x', headers={'Origin': 'https://other.invalid'}),
            ):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urlopen(req)
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()

            server.RequestHandlerClass = make_handler(self.service, allow_download=True)
            with urlopen(f'{base}/api/download?source=project-team-phone') as resp:
                self.assertEqual(resp.status, 200)
                downloaded = resp.read()
                expected = (ROOT / 'examples/sample-exports/sample-chat-phone.txt').read_bytes()
                self.assertEqual(sha256_bytes(downloaded), sha256_bytes(expected))

            # 無效日期回 400
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urlopen(f'{base}/api/search?chat=project-team&start=2026-02-30')
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()

            # 禁止 POST 寫入方法（回 405）
            req_post = urllib.request.Request(f'{base}/api/search', method='POST', data=b'{}')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urlopen(req_post)
            self.assertEqual(ctx.exception.code, 405)
            ctx.exception.close()

            # 非法 Host 標頭回 403
            req_host = urllib.request.Request(f'{base}/api/health', headers={'Host': 'evil.example:80'})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urlopen(req_host)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

    def test_07_cli_query_with_env_vars(self) -> None:
        env = os.environ.copy()
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env['LINE_SEARCH_CONFIG'] = str(self.config_path)
        env['LINE_SEARCH_DATA_DIR'] = str(self.tmp_path)

        proc = subprocess.run(
            [sys.executable, str(ROOT / 'query.py'), '--chat', '專案討論群', '--keyword', '咖啡 燕麥奶'],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['chat_id'], 'project-team')


    def test_08_reject_unparsed_and_swallowed_events(self):
        for body in ('', 'invalid', '11:00\tA\t"oops', '11:00\tA\t"oops\n11:01\tB\tx',
                     '11:00\tA\tx\n25:00\tB\ty', '11:00\tA\tx\n2026/02/30\n11:01\tB\ty'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                parse_line_export(('2026/01/01\n' + body).encode(), 'demo', 'chat')

    def test_09_keep_ambiguous_events(self):
        sources = [{'source_id': sid, 'kind': sid} for sid in ('phone', 'desktop')]
        for left, right in [(['[檔案]'], ['[檔案] a', '[檔案] b']), (['x', 'x'], ['x']),
                            (['LINE Pay A 10'], ['LINE Pay B 10']), (['未接來電甲'], ['未接來電乙'])]:
            events = {}
            for src, lines in zip(sources, (left, right)):
                sid = src['source_id']
                text = '2026/01/01\n' + '\n'.join('11:00\tA\t' + t for t in lines)
                events[sid] = parse_line_export(text.encode(), sid, 'chat')
            self.assertEqual(len(merge_chat_events('chat', sources, events)), len(left) + len(right))


    @unittest.skipUnless(os.name == 'posix', 'POSIX only')
    def test_10_output_guards(self):
        for index in (0, 1):
            for kind in ('dangling', 'link', 'file'):
                with self.subTest(index=index, kind=kind):
                    base = self.tmp_path / f'{index}-{kind}'
                    base.mkdir()
                    paths = [base / 'db', base / 'receipt']
                    target = paths[index] if kind == 'file' else base / 'target'
                    if kind != 'dangling':
                        target.write_bytes(b'keep')
                    if kind != 'file':
                        paths[index].symlink_to(target.name)
                    with self.assertRaises(FileExistsError):
                        build_from_config(self.config_path, *paths)
                    self.assertFalse(paths[1-index].exists())
                    self.assertEqual(paths[index].is_symlink(), kind != 'file')
                    self.assertEqual(target.read_bytes() if target.exists() else None,
                                     None if kind == 'dangling' else b'keep')

    @unittest.skipUnless(os.name == 'posix', 'POSIX only')
    def test_11_output_modes(self):
        base = self.tmp_path / 'existing'
        paths = [base / name / 'nested' / name for name in ('db', 'receipt')]
        previous = os.umask(0o022)
        try:
            base.mkdir()
            build_from_config(self.config_path, *paths)
        finally:
            os.umask(previous)
        self.assertEqual(base.stat().st_mode & 0o777, 0o755)
        for path in paths:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for directory in (path.parent, path.parent.parent):
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)


if __name__ == '__main__':
    unittest.main()
