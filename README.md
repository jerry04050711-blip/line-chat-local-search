# LINE 對話本機搜尋工具（LINE Chat Local Search）
繁體中文 | [English](README.en.md)

零第三方套件依賴、完全離線的本機 LINE 匯出對話搜尋工具，保持來源 .txt 唯讀、建庫寫入本機未加密索引與預設收據，查詢階段全程唯讀。

適用對象：需要在本機離線回溯長歷史 LINE `.txt` 匯出檔、比對手機版與電腦版差異，且不願將聊天紀錄上傳雲端或第三方服務的使用者。透過 Python 3.11+ 標準函式庫與 SQLite FTS5 `trigram` 索引，將多份匯出檔整併為可逐字核對原始行號與雜湊值的本機查詢庫。

---

## 解決什麼痛點？

- **LINE 內建搜尋難以精準回溯長歷史**：換機、清快取或跨年份對話往往載入緩慢，且不支援多關鍵字 `AND` 搭配日期區間精準過濾。
- **手機版與電腦版匯出內容各有差異**：電腦版常補充檔案名稱、相簿照片數或英文媒體標記（如 `[Photo]`），手機版則可能保留記事本與較完整的歷史；直接合併文字檔會丟失出處，分開搜尋又容易漏掉資訊。
- **純文字檔查證不易**：用文字編輯器 grep 大型 `.txt` 難以閱讀前後文，也無法快速引用確切來源與原始行號。
- **隱私顧慮**：聊天紀錄屬高度私密資料，絕不適合上傳至雲端工具或第三方索引服務。

---

## 核心功能

- **多來源版本整併與變體保留**：同一個聊天室可同時匯入手機版、電腦版、舊備份等多份 `.txt`；系統會依時間軸自動對齊相同訊息，同時將各版本不同的原文表現分別保存為 `variants`，搜尋任一版本獨有的字詞（例如電腦版才有的 PDF 檔名）都能命中。
- **中文友善的混合檢索策略**：
  - 3 字元以上詞彙：SQLite FTS5 `trigram` 預篩 ＋ `instr()` 精確字面確認（支援中文任意子字串、英數單號與大小寫不敏感）。
  - 1–2 字短詞：直接於正規化原文（Unicode NFC + casefold）進行精確字面掃描。
  - 多關鍵字以空格分隔，預設採同一原文版本內全部命中（`AND`）。
  - 特殊字元（`%`、`_`、`"`）一律原字面比對，不會觸發萬用字元或查詢語法錯誤。
  - 整併註記獨立存放，**絕不進入搜尋索引**，避免污染搜尋結果。
- **前後文展開與證據級來源核對**：
  - 每則搜尋結果皆可展開前後各 5 / 10 / 20 則完整脈絡。
  - 若同一分鐘內不同來源的訊息順序略有差異，會顯示提醒提示。
  - 可切換檢視每份來源的原始文字片段、原始行號（含前後 3 行）、位元組範圍、片段 SHA256。完整原檔下載預設關閉，僅在啟動時加上 `--allow-download` 才開放。
  - 一鍵複製標準化原文引用資訊。
- **雙入口支援**：內建無外部 CDN 的極簡網頁介面（`app.py` / `start.command`），以及無須啟動伺服器的命令列 JSON 查詢工具（`query.py`）。

---

## 系統架構

```text
LINE 匯出原始 .txt（唯讀輸入，絕不修改）
  ├── 手機版匯出.txt
  └── 電腦版匯出.txt
          │
          ▼  build_db.py（解析多格式日期/時間/多行訊息 + 同分鐘版本對齊）
SQLite 導出查詢庫（data/archive.sqlite3，權限 0600）
  ├── chats / sources / source_events（完整原檔 BLOB、行號、位元組範圍、SHA256）
  ├── messages / variants / message_sources（邏輯訊息、多版本原文、對齊規則）
  └── variant_fts（FTS5 trigram 全文檢索虛擬表）
          │
          ▼  search_service.py（強制 mode=ro + PRAGMA query_only=ON）
  ├── app.py + web/（127.0.0.1 唯讀網頁介面，含 Host/Origin 檢查與嚴格 CSP）
  └── query.py（無伺服器 JSON CLI 查詢入口）
```

---

## 快速開始（使用內附範例體驗）

> 系統需求：**Python 3.11 以上**，無須安裝任何第三方套件（`dependencies = []`）。

建庫會先在記憶體檢查 Python 所連結的 SQLite 是否支援 FTS5 與 trigram。若失敗，請改用支援兩者的 Python 發行版。可用 `python3 -c "import sqlite3; print(sqlite3.sqlite_version)"` 查版本，版本號本身不代表已啟用 FTS5。

每份來源必須至少解析出一則訊息。疑似錯誤日期、時間欄位或未閉合引號會中止建庫。若多行正文太像新紀錄，也可能被保守拒絕。請核對原檔與匯出格式，勿直接改原文。同分鐘配對若有同級歧義會分開保留，金額相同不足以推定同筆。整併結果仍需對照原始片段。

### 1. 準備設定檔

專案內附純虛構的範例對話（`examples/sample-exports/`）與設定範本：

```bash
cp config.example.json config.json
```

### 2. 建立索引資料庫

```bash
python3 build_db.py
```

成功後會於 `data/archive.sqlite3` 建立索引資料庫（權限 `0600`），並於 `data/build_receipt.json` 寫出含所有輸入檔 SHA256 的建庫收據。

### 3. 啟動本機網頁搜尋

方式 A（終端執行啟動腳本）：

```bash
bash start.command
```

方式 B（直接啟動 Python 伺服器，可透過 `PORT` 環境變數或 `--port` 調整埠號，預設 `4456`）：

```bash
python3 app.py
# 或自訂埠號：
PORT=4457 python3 app.py
```

開啟瀏覽器前往 `http://127.0.0.1:4456/` 即可開始搜尋。

### 4. 命令列 JSON 查詢（無須啟動伺服器）

```bash
# 查看資料庫總覽與聊天室清單
python3 query.py --overview

# 指定聊天室名稱或 ID 執行 AND 關鍵字搜尋
python3 query.py --chat 專案討論群 --keyword "咖啡 燕麥奶"

# 跨所有聊天室搜尋並篩選日期區間
python3 query.py --chat all --keyword "出貨單" --start 2026-05-01 --end 2026-05-03

# 查詢單一訊息前後文與多版本來源
python3 query.py --message-id project-team:M000006 --before 5 --after 5
```

### 5. 合成範例與預期結果

使用內附純虛構範例（`examples/sample-exports/sample-chat-phone.txt` 與 `sample-chat-desktop.txt`）執行 `python3 build_db.py` 後，會在 `data/` 產生 `archive.sqlite3` 與 `build_receipt.json`。執行 `python3 query.py --chat 專案討論群 --keyword "咖啡 燕麥奶"`，因採 AND 比對，預期輸出 JSON 並命中 1 筆 `project-team:M000002`（`2026-05-01 09:05`「虛構角色甲」，來源含手機版與電腦版），結果欄位為摘錄 `excerpt`，完整片段可再透過 `--message-id` 或 `--event-id` 另查；開啟 `http://127.0.0.1:4456/` 則會在側邊欄看到「專案討論群」，可展開前後文並檢視原始行號與片段 SHA256。

---

## 匯入自己的 LINE 對話紀錄

### 步驟一：從 LINE 匯出純文字檔（`.txt`）

- **LINE 手機版（iOS / Android）**：進入欲備份的聊天室 → 右上角選單「≡」→「設定」→「傳送聊天記錄」，儲存為 `.txt` 檔。
- **LINE 電腦版（macOS / Windows）**：進入聊天室 → 右上角選單「⋮」→「儲存聊天」，儲存為 `.txt` 檔。

建議將個人匯出檔存放在本機受保護目錄（例如專案內已被 `.gitignore` 忽略的 `data/exports/` 或本機私有資料夾）。

### 步驟二：編輯 `config.json`

`config.json` 已被列入 `.gitignore`，只會保留在你的本機。你可以自由新增任意數量的聊天室與來源標籤：

```json
{
  "app_id": "line-chat-search-v1",
  "port": 4456,
  "db_path": "data/archive.sqlite3",
  "receipt_path": "data/build_receipt.json",
  "source_kind_labels": {
    "phone": "手機版",
    "desktop": "電腦版",
    "backup": "舊備份",
    "legacy": "舊版匯出"
  },
  "source_kind_priority": ["phone", "desktop", "backup", "legacy"],
  "chats": [
    {
      "chat_id": "work-team",
      "label": "工作專案群",
      "kind": "group",
      "sources": [
        {
          "source_id": "work-team-phone",
          "kind": "phone",
          "path": "data/exports/work-team-phone.txt"
        },
        {
          "source_id": "work-team-desktop",
          "kind": "desktop",
          "path": "data/exports/work-team-desktop.txt"
        }
      ]
    }
  ]
}
```

- `chats` 的陣列順序即為網頁側邊欄的顯示順序。
- `chat_id` 須為唯一識別碼，不可為 `all`，且不可包含冒號 `:`。
- `kind` 可設為 `direct`（一對一對話）或 `group`（群組）。
- `source_kind_labels` 與 `source_kind_priority` 可依需求自由擴充（例如新增年度或裝置標籤）。

### 環境變數支援

若希望將設定檔與資料庫放在專案目錄之外，可使用以下環境變數：

| 環境變數 | 說明 |
| --- | --- |
| `LINE_SEARCH_CONFIG` | 指定 `config.json` 路徑 |
| `LINE_SEARCH_DATA_DIR` | 指定資料庫與建庫收據的存放目錄（預設為 `archive.sqlite3`） |
| `PORT` | 指定本機 HTTP 服務監聽埠號（預設 `4456`） |
| `LINE_SEARCH_NO_BROWSER` | 設為 `1` 時，`start.command` 啟動後不自動開啟瀏覽器 |

### 更新匯出檔後重新建庫

為避免誤覆蓋既有資料，`build_db.py` 預設不會直接覆寫已存在的 `.sqlite3` 資料庫或既有收據檔。更新聊天紀錄後，請先將舊的 `data/archive.sqlite3` 與 `data/build_receipt.json` 移至備份位置或移除，再重新執行 `python3 build_db.py`；若直接改寫入新路徑，須同時以 `--output` 指定全新資料庫檔名並搭配全新 `--receipt` 路徑（或加 `--no-receipt`）。

---

## 隱私與本機安全設計

**沒有登入驗證。** 本機其他使用者或程式仍可能透過搜尋與片段 API 讀取甚至重組對話。請勿轉發服務、使用共用電腦或將資料放進同步目錄。資料庫含完整未加密的原文，收據含檔名、路徑及雜湊。僅在私人目錄使用，分享前逐檔核對，忽略清單無法保護已追蹤的檔案。

1. **僅限本機迴路（Loopback-Only）**：`app.py` 強制僅監聽 `127.0.0.1`，並於每次請求嚴格檢查 `Host` 與 `Origin` 標頭，防止區域網路存取與 DNS Rebinding。
2. **來源與查詢唯讀（建庫寫入本機索引）**：
   - `build_db.py` 絕不修改任何原始 LINE `.txt` 匯出檔，建庫前後均會比對 SHA256；建庫過程會在本機寫入未加密的 SQLite 索引與預設建庫收據。
   - `search_service.py` 強制以 SQLite URI `?mode=ro` 與 `PRAGMA query_only=ON` 開啟資料庫。
   - HTTP 服務拒絕所有 `POST` / `PUT` / `PATCH` / `DELETE` 請求（回傳 `405`）。
3. **檔案權限與零外部相依**：
   - 在 POSIX 系統新建 SQLite 資料庫與收據時，權限上限為 `0600`（僅擁有者可讀寫）。
   - 前端介面無任何外部字型、CDN、追蹤腳本，亦不使用 `localStorage` / `cookie`，並套用嚴格 `Content-Security-Policy` 與 `Cache-Control: no-store`。
4. **版本控制防護**：`.gitignore` 預設忽略 `data/`、`config.json`、`*.db`、`*.sqlite*` 與 `logs/`，並僅放行明列的專案檔。兩個範例路徑也在清單內，切勿以真實內容取代。

### 注意事項與常見限制

- **僅匯入自有匯出檔**：請僅使用本人合法擁有的 LINE `.txt` 匯出檔，避免混入未經授權或他人的敏感對話。
- **輸出請選本機私人實際目錄且勿用符號連結**：設定 `db_path`、`receipt_path`、`LINE_SEARCH_DATA_DIR` 或 `--output`／`--receipt` 時，請放在本機私人目錄（避開雲端同步或共用資料夾），且不要指向符號連結路徑（含父目錄與目標檔）。
- **下載與剪貼簿隱私**：原始 `.txt` 與索引資料庫皆含完整未加密隱私內容；非必要請勿以 `--allow-download` 啟動（開啟後本機其他程式可透過下載端點取得完整原文）。網頁「複製引用」會將原文寫入系統剪貼簿，於共用裝置、螢幕錄影或開啟剪貼簿同步時請留意並於用完後清空。
- **常見限制**：僅支援 LINE 匯出的 `.txt` 純文字檔，無法直接讀取 LINE App 加密資料庫；非標準日期時間格式或未閉合引號會中止建庫，同分鐘多則訊息若有同級歧義會分開保留，重要查證仍建議對照原始片段。

---

## 開發與測試

執行語法檢查與完整單元／整合測試（單元測試於系統暫存目錄建立測試資料；注意 `python3 -m py_compile` 即使加上 `PYTHONDONTWRITEBYTECODE=1` 仍會於 `__pycache__/` 寫出 `.pyc` 編譯快取，並非完全不寫檔）：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile app.py build_db.py query.py search_service.py tests/test_search.py
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

---

## 授權條款

本專案採用 [MIT License](LICENSE) 授權。
