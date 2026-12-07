# scraper-toolkit · 禮貌爬蟲與資料整理工具組

**繁體中文** · [English](#english)

專為需要定期抓取公開資料、政府開放資料或企業財報並整理成乾淨報表的團隊與開發者設計，解決「手動複製貼上耗時、爬蟲容易被擋、重複資料越積越多、Excel 格式每次重調」的問題。

> **沿用來源**：核心 HTTP 請求器（`PoliteClient`）與 Google Sheets `RAW` 寫入邏輯沿用並擴充自 `cloud-scheduled-crawler` 專案，本專案在其基礎上補齊快取、三種分頁迭代器、選配 Playwright、Excel 自動排版、主鍵去重與增量更新、argparse CLI，以及台灣政府採購與財報解析範例。

---

## 快速開始

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m scraper_toolkit pcc --input fixtures/pcc_tenders_sample.html --format excel --output out/tenders.xlsx
```

約一分鐘內得到排版好的 `out/tenders.xlsx`（凍結表頭、欄寬自動、日期格式正確）。想先看完整流程，再跑下面的離線示範。

---

## 一鍵離線示範（全虛構資料）

不需要任何 API 金鑰、也不會發送外部網路請求，直接啟動本機模擬伺服器跑完整流程（`robots.txt` 阻擋、HTTP 503 重試、下一頁分頁、快取命中、CSV/Excel 增量更新、政府標案與 iXBRL 財報解析）：

```bash
python3 -m scraper_toolkit.demo
```

實際終端機輸出（完整紀錄見 [docs/demo-output.txt](docs/demo-output.txt)，示範中之機關、公司與金額皆為虛構）：

```text
=== scraper-toolkit Offline Demo (100% Fictional Data) ===
[1] robots.txt check: blocked /private/secret as expected (Disallowed)
[2] retry on HTTP 503: succeeded on attempt 2 -> 'recovered-after-retry'
[3] next-link pagination: collected 3 fictional tenders across 2 pages (cache_hit=True)
    - DEMO-115-001 | 星海市政府資訊局（虛構） | 市民服務入口網站雲端維運案 | 公告日=2026-04-01 | 預算=3,200,000
    - DEMO-115-002 | 青林縣立圖書館（虛構） | 電子書借閱系統擴充與資安健檢 | 公告日=2026-04-02 | 預算=1,450,000
    - DEMO-115-003 | 海灣港務處（虛構） | 港區環境感測器資料整合平台 | 公告日=2026-04-03 | 預算=5,800,000
[4] CSV incremental export: run1 added=3, run2 added=1, skipped_duplicates=1, total=4
[5] Excel (.xlsx) export: total=4 rows (run1=3, run2=+1, skipped=1; frozen header A2, auto column width, yyyy-mm-dd dates)
[6] MOPS Open Data CSV parser: parsed 2 fictional companies
    - 9901 北風光電（虛構） (2025 Q4): 營收=12,540,000, 淨利=1,640,000, EPS=4.85
    - 9902 南島精密（虛構） (2025 Q4): 營收=8,760,000, 淨利=952,000, EPS=2.9
[7] MOPS iXBRL XML parser: extracted 2 scaled facts
    - 9901 | tifrs-bsci-ci:OperatingRevenue | period_end=2025-12-31 | value=12,540,000,000 TWD
    - 9901 | tifrs-bsci-ci:ProfitLoss | period_end=2025-12-31 | value=1,640,000,000 TWD
=== Demo complete (0 external network requests made) ===
```

---

## 功能

- **禮貌 HTTP Client（`scraper_toolkit.http_client.PoliteClient`）**
  - 自訂 `User-Agent`
  - 自動抓取並快取每個網域的 `robots.txt`，遵守 `Disallow` 與 `Crawl-delay`（4xx 視為允許、5xx 保守拒絕）
  - 請求間隔（`min_delay`）加上隨機 `jitter`
  - 指數退避重試（針對 `429 / 500 / 502 / 503 / 504` 與網路逾時；其他 4xx 不重試）
  - 單次請求 `timeout`、回應大小上限（`max_bytes`）、手動轉址並逐跳檢查 SSRF 與 `robots.txt`
  - 選配回應快取：`MemoryCache` 與 `FileCache`（支援 TTL 與單次略過）
- **三種分頁迭代器（`scraper_toolkit.pagination`）**
  - `paginate_page_number`：頁碼型（`page=1, 2, ...`）
  - `paginate_next_link`：下一頁連結型（自動解析相對 URL 並防止循環）
  - `paginate_cursor`：Cursor / Token 型
- **選配動態頁抓取（`scraper_toolkit.browser.DynamicFetcher`）**
  - 僅在安裝 `playwright` 時啟用，核心功能不依賴瀏覽器；未安裝時會拋出清楚的安裝提示，測試會自動略過實體瀏覽器測試
- **輸出與增量更新（`scraper_toolkit.exporters`、`scraper_toolkit.dedup`）**
  - **CSV**：UTF-8 with BOM（`utf-8-sig`），Excel 開啟中文不亂碼
  - **Excel（openpyxl）**：依中英文字元寬度自動調整欄寬、凍結首列（`A2`）、粗體表頭、自動篩選、日期欄位自動轉為 Excel 日期格式（`yyyy-mm-dd`）
  - **Google Sheets（gspread）**：延後載入憑證，統一使用 `value_input_option="RAW"` 避免公式注入，支援 mock client 測試
  - **去重與增量更新**：以單一或複合主鍵比對既有資料，只新增尚未出現的列
- **兩個台灣實務範例（`scraper_toolkit.examples`）**
  - 範例 1：政府電子採購網（`web.pcc.gov.tw`）招標公告（優先解析開放資料 JSON，亦附 HTML 表格解析器與民國年轉西元年）
  - 範例 2：公開資訊觀測站（`mops.twse.com.tw`）財報（支援證交所 OpenAPI JSON / Open Data CSV 與官方 iXBRL XML 科目萃取）

---

## 專案結構

```text
scraper-toolkit/
├── scraper_toolkit/
│   ├── http_client.py      # PoliteClient、MemoryCache、FileCache
│   ├── pagination.py       # 頁碼、下一頁連結、cursor 分頁迭代器
│   ├── browser.py          # 選配 Playwright 動態頁抓取
│   ├── dedup.py            # 主鍵去重與增量比對
│   ├── exporters.py        # CSV、Excel (openpyxl)、Google Sheets (gspread)
│   ├── cli.py              # argparse 命令列介面
│   ├── demo.py             # 一鍵離線假資料示範
│   └── examples/
│       ├── pcc_tenders.py      # 政府電子採購網範例
│       └── mops_financials.py  # 公開資訊觀測站財報範例
├── fixtures/               # 虛構測試樣本（HTML / JSON / CSV / iXBRL）
├── tests/                  # pytest 測試（含本機 http.server 模擬站）
├── docs/demo-output.txt    # 實際 demo 終端機輸出
├── requirements.txt
├── requirements-dev.txt
├── .env.example            # 實際只讀 USER_AGENT、GOOGLE_APPLICATION_CREDENTIALS
└── LICENSE
```

---

## 安裝、執行與測試

### 1. 本機安裝與測試（零外部網路依賴）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

### 2. 命令列使用範例（argparse CLI）

```bash
# 執行離線示範（可用 --out-dir 保留產出的 CSV/Excel）
.venv/bin/python -m scraper_toolkit demo --out-dir out/demo

# 解析政府採購 HTML 樣本並輸出成格式化 Excel（支援 --incremental 增量更新）
.venv/bin/python -m scraper_toolkit pcc \
  --input fixtures/pcc_tenders_sample.html \
  --format excel \
  --output out/pcc_tenders.xlsx \
  --incremental

# 解析 MOPS Open Data CSV 並輸出成 Excel
.venv/bin/python -m scraper_toolkit mops \
  --input fixtures/mops_income_statement_sample.csv \
  --format excel \
  --output out/mops_income.xlsx \
  --incremental

# 解析 MOPS iXBRL 財報並輸出成 CSV
.venv/bin/python -m scraper_toolkit mops \
  --input fixtures/mops_ixbrl_sample.xhtml \
  --format csv \
  --output out/mops_xbrl.csv
```

> 若需啟用 Playwright 動態頁面抓取（選配）：`pip install playwright && playwright install chromium`。

---

## 排程與部署（三種常見跑法）

### 1. Linux / macOS `cron`

每天早上 08:30 執行增量更新，將日誌寫入 `out/cron.log`：

```cron
30 8 * * * /path/to/scraper-toolkit/.venv/bin/python -m scraper_toolkit pcc --url "https://your-opendata-endpoint" --format excel --output /path/to/out/pcc.xlsx --incremental >> /path/to/out/cron.log 2>&1
```

### 2. Google Cloud Scheduler + Cloud Run Jobs

將本專案打包成容器部署為 Cloud Run Job（詳見 `cloud-scheduled-crawler` 的 Cloud Run Jobs 部署架構），再用 Cloud Scheduler 定時觸發：

```bash
gcloud scheduler jobs create http scraper-daily \
  --location=asia-east1 \
  --schedule="30 8 * * *" \
  --time-zone="Asia/Taipei" \
  --uri="https://asia-east1-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/PROJECT_ID/jobs/scraper-job:run" \
  --http-method=POST \
  --oauth-service-account-email="SA_EMAIL@PROJECT_ID.iam.gserviceaccount.com"
```

> 建議輸出至 Google Sheets 或 Cloud Storage；Cloud Run 容器本機磁碟為暫時性，請勿只存本機檔案。

### 3. Windows 工作排程器（Task Scheduler）

1. 開啟「工作排程器」→「建立基本工作」，設定觸發時間（例如每日 08:30）。
2. 動作選擇「啟動程式」：
   - **程式或指令碼**：`C:\path\to\scraper-toolkit\.venv\Scripts\python.exe`
   - **新增引數**：`-m scraper_toolkit mops --input C:\data\mops.csv --format excel --output C:\out\mops.xlsx --incremental`
   - **開始位置**：`C:\path\to\scraper-toolkit`

---

## 台灣公開資料範例調查與來源網址

查詢日期：2026-12-06。以下只寫當天實際看到的結果，其餘一律標示「未查證，上線前請核對」。

### 範例 1：政府電子採購網（`web.pcc.gov.tw`）招標公告

- **查到的結果**：
  - 當天請求 `https://web.pcc.gov.tw/robots.txt` 一次，伺服器回 HTTP 500、無內容，因此**無法得知其 robots.txt 規則**。
  - 從 `data.gov.tw` 首頁與搜尋頁（搜尋結果為動態載入，未能顯示）**未能確認**採購類開放資料集的名稱、格式與授權條款。
- **未查證，上線前請核對**：採購資料是否有官方開放資料集或 API、使用條款、robots.txt、線上查詢頁的 HTML 欄位是否與 fixture 相同；社群 API（如 g0v 相關服務）的穩定性與條款。
- **本專案的做法**：以 `parse_pcc_opendata_json` 解析 JSON，另附 `parse_pcc_html` 處理已存檔的 HTML；`fetch_pcc_html_pages` 預設 `max_requests=3`，避免大量抓取。解析器是依虛構 fixture 撰寫，並非依真實頁面驗證。
- **參考來源**：
  - 政府電子採購網：<https://web.pcc.gov.tw/>
  - 政府資料開放平臺：<https://data.gov.tw/>
  - 資料開放授權條款：<https://data.gov.tw/license>

### 範例 2：公開資訊觀測站（`mops.twse.com.tw`）財報

- **查到的結果**：
  - 臺灣證券交易所 OpenAPI 規格存在（<https://openapi.twse.com.tw/v1/swagger.json>，Swagger 2.0），內含使用條款連結 <https://www.twse.com.tw/zh/page/terms/use.html>（本專案未讀取條款內容）。
  - 規格中確認有 `/opendata/t187ap06_X_ci`（綜合損益表-一般業）；`t187ap06_L_ci` 在已讀部分未見，**未確認**。
  - `https://mops.twse.com.tw/mops/web/index` 回傳安全性阻擋頁（自動化請求無法存取）；`robots.txt` 回 404。
- **未查證，上線前請核對**：各端點欄位名稱與速率限制、OpenAPI 是否免金鑰、XBRL／iXBRL 的官方下載管道與使用規範、各年度申報格式規定。
- **本專案的做法**：`parse_mops_opendata_csv`、`parse_mops_openapi_json` 解析開放資料；`parse_ixbrl_facts` 以標準庫解析 iXBRL 數值（處理 `contextRef` 期間與 `scale`）。皆依虛構 fixture 撰寫，欄位名以實際端點為準。
- **參考來源**：
  - 公開資訊觀測站：<https://mops.twse.com.tw/>
  - 證交所 OpenAPI：<https://openapi.twse.com.tw/v1/swagger.json>

---

## 限制、成本與未驗證項目

- **測試範圍**：所有自動化測試（`tests/`）皆由本專案自行撰寫，使用本機 `http.server` 模擬站、虛構 HTML/JSON/CSV/iXBRL 樣本與 mocked `gspread` 驗證，未對任何真實外部網站或真實 Google Sheets 帳號進行整合測試。
- **Playwright**：列為選配依賴，未納入預設 `requirements.txt`；動態抓取測試使用 mock 驗證，實體瀏覽器測試在未安裝 Playwright 時自動略過。
- **SSRF 防護限制**：直連時除連線前檢查外，連線建立後也會驗證實際對端 IP（擋 DNS rebinding）；但若透過 HTTP proxy（`HTTP_PROXY` 等環境變數）連線，對端是 proxy，此檢查不適用，請在 proxy／防火牆端限制出口。
- **驗證等級**：上述功能皆為「本機單元／mock 測試通過」；對真實站台欄位相容性、真實 Google Sheets、真實瀏覽器導向安全，皆**未驗證**。
- **瀏覽器動態抓取（Playwright）**：導覽前及每個請求（含轉址、子資源）都會套用與 `PoliteClient` 相同的公開 IP 檢查，但僅以 mock 測試，未用真實 Chromium 驗證；同樣有 DNS rebinding 空窗。
- **並行執行**：快取寫入為原子置換；但 CSV／Excel／Google Sheets 的增量更新是「讀取→比對→寫入」，**同一輸出同時跑兩個工作可能遺失或重複資料**。排程請避免重疊（cron 可用 `flock`），本工具未內建跨程序鎖。
- **`--allow-private`**：會關閉內網位址防護（執行時印出警告），僅供測試本機站台，不要用於不受信任的網址。
- **測試環境**：測試需要能在本機綁定 `127.0.0.1` 的 loopback socket；沙箱／受限 CI 若禁止會有測試錯誤，並非程式問題。
- **成本**：本機執行與 CSV/Excel 輸出完全免費；若部署於 GCP Cloud Run Jobs + Cloud Scheduler，費用未查證，請依 GCP 官方最新價格與免費額度自行評估。

---

## 安全性

已實作並有自動化測試（`tests/test_security_*.py`，全部在本機以假伺服器執行）：

- **SSRF**：只允許 http/https；DNS 解析結果與實際連線的對端 IP 都必須是公開位址（含 IPv6 內嵌 IPv4、NAT64、6to4）；每次轉址重新檢查；`--allow-private` 才會關閉。
- **轉址與機密**：跨 origin 轉址不轉送 `Authorization`／`Cookie` 等自訂標頭；帶自訂標頭的請求不讀寫快取；錯誤訊息與日誌會遮蔽 URL 的帳密與查詢字串（`?token=…` 會顯示為 `?…`）。
- **資源上限**：回應大小上限（含 gzip 解壓後）、單次回應「本文階段」總時限（`total_timeout`，預設 60 秒，防慢速滴灌；回應標頭階段的滴灌只受 `timeout` 約束，實測可拖得更久）、`Crawl-delay` 最多採用 60 秒、HTML 解析上限 2MB（未閉合的表格儲存格不會造成二次方成本）、iXBRL `scale` 超出 ±30 視為壞值、分頁預設最多 1000 頁且 `paginate_next_link` 預設拒絕跨網站的下一頁連結；內網模式（`--allow-private`）抓的快取不會被一般模式讀到。
- **robots.txt**：依 RFC 9309 比對（支援 `*`／`$` 萬用字元、最長規則優先、略過 BOM）；路徑正規化後再比對（`/a/../admin`、`//admin` 不能繞過）；取得失敗時保守禁止；`DynamicFetcher` 預設遵守 robots（未提供 client 時自動建立）。
- **匯出**：CSV／Excel 中以 `= + - @` 等開頭的文字不會被當成公式（CSV 加前綴 `'`，Excel 存成文字；表頭同樣處理，增量回讀不會疊加前綴）；Google Sheets 使用 `RAW` 寫入。
- **輸入格式**：JSON 型別不符、過深巢狀、損毀的 xlsx／CSV 以友善錯誤結束（不噴 traceback）；`inf`／`nan` 數值視為空值；Excel 輸出會移除 XML 不允許的控制字元；XML 外部實體與實體膨脹會被拒絕。

**沒做／沒測**：沒有第三方滲透測試；未對任何真實網站、真實 Google Sheets 或真實 Chromium 測試（`DynamicFetcher` 僅以假物件驗證邏輯，Playwright 對 Service Worker 與導覽請求的實際行為上線前請對照官方文件）；經 HTTP proxy 時的對端檢查不適用（偵測到 proxy 環境變數會記錄警告）；URL 路徑中的機密（如 `/bot<token>/`）不會被遮蔽，請勿把機密放在路徑；增量更新沒有跨程序鎖；本機快取目錄與輸出路徑視為可信（由使用者控制）。回報弱點請開 GitHub issue（勿附真實金鑰）。

## 常見問題與疑難排解

| 狀況 | 原因與處理 |
|---|---|
| `錯誤：找不到檔案` | `--input` 路徑錯誤；範例檔在 `fixtures/`。 |
| `錯誤：輸入內容無法解析` | 檔案格式與 `--input-type` 不符，或內容不是有效 JSON／XML／CSV。 |
| `錯誤：抓取失敗 … 非公開位址` | 預設擋內網／localhost（SSRF 防護）；測試本機站台才加 `--allow-private`。 |
| `抓取失敗 … Disallowed` | 該網站 robots.txt 禁止；請勿繞過，改找官方開放資料。 |
| `找不到 Google 憑證` | 設定 `GOOGLE_APPLICATION_CREDENTIALS`，並把試算表共用給服務帳戶 email。 |
| Excel 輸出失敗（OSError） | 檔案正被 Excel 開啟；關閉後重跑。 |
| 中文在 CSV 亂碼 | 輸出為 UTF-8 BOM，請用「資料→從文字/CSV」匯入或直接以 Excel 開啟。 |

---

## 授權

MIT License — 詳見 [LICENSE](LICENSE)。

---

## English

A polite Python web scraping, pagination, deduplication, and export toolkit for teams and developers who regularly collect public web data, open data feeds, or financial filings and want clean, deduplicated CSV/Excel/Google Sheets outputs without getting blocked or reformatting spreadsheets every run.

> **Attribution**: The polite HTTP client (`PoliteClient`) and Google Sheets `RAW` append logic are adapted and extended from the `cloud-scheduled-crawler` template, adding response caching, three pagination iterators, optional Playwright support, formatted Excel export, primary-key deduplication & incremental updates, an `argparse` CLI, and Taiwan PCC/MOPS examples.

### Quick Offline Demo (100% Fictional Data)

No API keys or external network access required. Runs a local mock HTTP server to demonstrate `robots.txt` blocking, HTTP 503 retry, next-link pagination, caching, incremental CSV/Excel export, and PCC/MOPS parsing:

```bash
python3 -m scraper_toolkit.demo
```

See the exact captured terminal output in [docs/demo-output.txt](docs/demo-output.txt). All organizations, companies, and figures in the demo and `fixtures/` are fictional.

### Features

- **Polite HTTP Client (`PoliteClient`)**: Custom `User-Agent`, per-origin `robots.txt` caching (`Disallow` & `Crawl-delay`), minimum delay + random jitter, exponential backoff retries (`429/500/502/503/504` and timeouts), request timeout, max response size guard, manual redirect checking with SSRF protection, and optional `MemoryCache` / `FileCache` with TTL.
- **Pagination Iterators (`pagination.py`)**: Page-number (`paginate_page_number`), next-link with relative URL resolution & cycle guard (`paginate_next_link`), and cursor-based (`paginate_cursor`).
- **Optional Playwright Support (`browser.py`)**: Lazy-imported only when installed; raises a clear installation message if missing, and live browser tests auto-skip when Playwright is absent.
- **Exporters & Incremental Updates (`exporters.py`, `dedup.py`)**:
  - **CSV**: UTF-8 with BOM (`utf-8-sig`) for clean Chinese display in Excel.
  - **Excel (`openpyxl`)**: CJK-aware auto column width, frozen header row (`A2`), styled header, auto-filter, and ISO date formatting (`yyyy-mm-dd`).
  - **Google Sheets (`gspread`)**: Lazy credential loading, `value_input_option="RAW"` to prevent formula injection, mockable client for offline tests.
  - **Primary-Key Deduplication & Incremental Append**: Compares incoming rows against existing records by single or composite keys and appends only new rows.
- **Taiwan Public Data Examples (`examples/`)**:
  - **PCC Tenders (`web.pcc.gov.tw`)**: Open Data JSON parser + fallback HTML table parser (with ROC-to-ISO date conversion and a default `max_requests=3` safety cap).
  - **MOPS Financials (`mops.twse.com.tw`)**: TWSE OpenAPI JSON / Open Data CSV parser + standard-library `xml.etree.ElementTree` Inline XBRL (`iXBRL`) numeric fact extractor.

### Installation & Testing

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

All tests run offline against a local `http.server` mock site, local fictional fixtures, and mocked `gspread` / Playwright objects.

### Scheduling & Deployment

- **Linux/macOS `cron`**: Schedule `.venv/bin/python -m scraper_toolkit ... --incremental` daily and redirect output to a log file.
- **Google Cloud Scheduler + Cloud Run Jobs**: Containerize the CLI as a Cloud Run Job and trigger it via Cloud Scheduler (exporting to Google Sheets or Cloud Storage rather than ephemeral local disk).
- **Windows Task Scheduler**: Configure a daily task pointing to `.venv\Scripts\python.exe` with `-m scraper_toolkit ... --incremental` arguments.

### Limitations & Unverified Items

- All tests in `tests/` are self-written unit/integration tests using a local mock HTTP server, fictional fixtures, and mocks; no live requests were made against `web.pcc.gov.tw`, `mops.twse.com.tw`, `openapi.twse.com.tw`, or a real Google Sheets account.
- Live `robots.txt` policies, current HTML table markup on `web.pcc.gov.tw`, and exact column names / rate limits on `openapi.twse.com.tw` are **unverified against live endpoints — verify before production use**.
- Incremental exports are read-modify-write with no cross-process lock: do not run two jobs against the same output concurrently. Browser fetching is mock-tested only.
- `PoliteClient` checks DNS before connecting and verifies the actual peer IP after connecting (direct connections only; not applicable behind an HTTP proxy). Use an egress proxy or VPC firewall in high-security deployments.

### License

MIT License — Copyright (c) 2026 soymilk0211. See [LICENSE](LICENSE).

### Security

Covered by `tests/test_security_*.py` (local fake servers only): SSRF guard that also verifies the actual peer IP at connect time (DNS rebinding) and IPv6-embedded IPv4; custom headers dropped on cross-origin redirects and never cached; URL secrets redacted from errors/logs; response size, total-time, Crawl-delay and HTML-size limits; robots.txt matched per RFC 9309 (wildcards, longest match) on normalized paths; pagination capped at 1000 pages and same-origin by default; CSV/Excel formula-injection neutralization; friendly errors on malformed JSON. Not done: no third-party penetration test, no real sites/Sheets/Chromium tested, peer-IP check does not apply behind an HTTP proxy (a warning is logged), header-phase slow-dribble is bounded only by `timeout`, secrets inside URL paths are not redacted, no cross-process locking.

