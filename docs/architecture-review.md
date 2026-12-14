# Flowinone 架構審查

2026-12-12，下方保留審查當時的問題與量測，檔案連結指向目前程式碼。

**建議保留 Flask、SQLite、獨立 worker 和四來源共用 Catalog 的架構。** 優先修正兩個會讓使用者看到錯誤結果的流程，再縮小單筆更新的查詢範圍。這三項都能獨立交付，無須先搬資料、換框架或增加常駐服務。

## 實作進度

| 階段 | 已完成 | 驗證重點 |
| --- | --- | --- |
| 1. 同步與工作佇列 | 匯入前取得檔案簽章，確認匯入與投影成功後才保存。Worker 每批領取使用新識別碼，以工作 ID 和領取識別碼檢查持有權，心跳延長未到期租約。 | 同檔重試、途中換檔、頁面與 CLI 錯誤提示、接手後的延遲回報、續租、重建全文搜尋。 |
| 2. 單筆查詢 | 單筆投影限制綁定查詢的 Resource ID，保留批次查詢與既有索引。 | SQLite 查詢計畫、共用同筆資源的書籤、未變更項目與全量同步。 |
| 3. 共用工具 | 統一識別碼與時間、資料路徑、返回網址驗證、前端路徑判斷。 | 設定覆寫與空白值、型別解析、瀏覽模式、封面比例和返回位置。 |
| 4. Navigator 與 Catalog | 分離請求導向、側欄、相關圖集、卡片、圖集與篩選資料組裝。將工作階段和已儲存搜尋移至 [browse_history.py](../src/flowinone/catalog/browse_history.py)，維持 CatalogService 的方法介面。 | 網頁、局部載入、篩選、游標、搜尋與跨頁返回。 |

[回歸測試對照](regressions.md) 列出 CI 涵蓋的操作。Eagle 同步流程拆分和 wheel 發佈屬後續階段。租約檢查保護工作狀態，無法撤銷舊工作在失去租約前已完成的外部操作。

## 審查時重現的兩個問題

### 1. 書籤匯入顯示成功，收藏卻找不到新項目

[匯入流程](../src/flowinone/resource_library/service.py#L149) 先儲存檔案時間與大小，再呼叫 [全量投影](../src/flowinone/resource_library/projection.py#L14)。[同步服務](../src/flowinone/catalog/sync.py#L652) 會把來源錯誤轉成 `status="failed"`，投影函式忽略了這個回傳值。[Chrome 匯入頁](../src/flowinone/resource_library/blueprint.py#L156) 仍依匯入筆數顯示完成。

在暫存資料庫匯入一筆合成書籤，停用擷取，令 `_sync_resources` 第一次拋出例外。匯入回報新增 1、失敗 0，Resources 有 1 筆而 Catalog 有 0 筆。再送出相同檔案得到 `changed=False`。另外執行一次成功的 Resources 同步後，Catalog 才有 1 筆。

**修正與驗收**　確認投影完成後才儲存這次讀取的檔案簽章。若資料已匯入但投影失敗，畫面與 CLI 應明確回報並允許重試。在 [Resource 測試](../tests/test_resource_library_core.py) 驗證相同檔案第二次能補齊投影、沒有重複 Resource 或工作，第三次才跳過。另測匯入期間檔案被替換時，不得把新檔誤記成已處理。

### 2. 舊 worker 可以覆寫接手者的工作狀態

[JobQueue.claim](../src/flowinone/resource_library/jobs.py#L146) 預設租期 180 秒。[Worker 心跳](../src/flowinone/resource_library/worker.py#L45) 只更新程序狀態，沒有延長執行中的工作租期。[complete 和 fail](../src/flowinone/resource_library/jobs.py#L199) 只按工作 ID 寫入。長時間同步若超過租期，另一個執行緒或程序就有機會重領。

用暫存 SQLite 讓 A 領取工作，將租期調到過去，再讓 B 領取同一筆。此時 A 回報成功會將狀態改為 `complete` 並清掉 B 的持有權。另一輪 A 回報失敗則會改成 `retry`，重試次數多 1。這是可重現的佇列競爭，尚未量測實際資料庫的發生頻率。

**修正與驗收**　每次領取都產生唯一識別碼。即使同一個 worker 的兩個執行緒先後領取，識別碼也要不同。續租、成功和失敗應在同一條件更新中檢查工作 ID、執行中狀態與本次識別碼。過期回報不得觸發 Resource 失敗標記。沿用 [SQLite 競爭測試](../tests/test_worker_sqlite_contention.py)，分別測試正常續租、程序中斷可接手、舊回報無效和同程序重領。另檢查檔案與資料寫入的冪等性，單靠回報檢查無法阻止重複副作用。

## 最先值得做的效能改善

[單筆 Resource 投影](../src/flowinone/catalog/sync.py#L249) 已用 ID 限制主查詢，接著卻載入全部書籤綁定並建立字典。這段在 [寫入交易](../src/flowinone/catalog/sync.py#L307) 內執行，標題、標籤及擷取結果更新都會走到。資料庫已有 [resource_id 索引](../migrations/versions/0013_bookmark_bindings.py#L50)。

| 綁定查詢 | 實際 schema 的 SQLite 查詢計畫 | 25,000 筆合成綁定中讀回的筆數 |
| --- | --- | ---: |
| 現行 SQL | `SCAN b` | 25,000 |
| 單筆時加上 `WHERE b.resource_id = :resource_id` | `SEARCH b USING INDEX idx_bookmark_binding_resource` | 1 |

查詢計畫取自遷移完畢的暫存庫。筆數取自記憶體 SQLite，每個 Resource 各有一筆綁定。這項比較只涵蓋綁定查詢。建議保留批次同步的全量查詢，單筆更新只查該 ID 的所有綁定，避免用 `LIMIT 1` 假設一對一。用 [書籤身分測試](../tests/test_bookmark_bindings.py) 核對多個別名、網址變更、未綁定資源與全量同步的一致性。

## 如何精簡模組

| 順序 | 觀察 | 建議改動與保留條件 |
| --- | --- | --- |
| 1 | Catalog 有 27 個模組在頂層匯入 [Resource ORM](../src/flowinone/identifiers.py)，只取 `new_id` 或 `utc_now_text` | 將這兩個函式移到共用模組，ORM 也從同一處匯入。保持 UUID 格式、UTC 秒精度與既有資料相容。 |
| 2 | [ResourceSettings](../src/flowinone/resource_library/settings.py#L11) 與 [paths](../src/flowinone/paths.py#L9) 分別解析根目錄與資料路徑，對空白設定的處理不同。`typing.get_type_hints(ResourceSettings)` 會因缺少 `Optional` 而失敗 | 統一路徑解析，選用 Python 3.11 的 `str \| None`。驗證未設定、空白、相對路徑與各資料庫的明確覆寫。 |
| 3 | [詳情頁](../src/flowinone/web/ui.py#L201) 呼叫 [圖片檢視器](../src/flowinone/web/image_viewer.py#L8)，再經 [推薦](../src/flowinone/web/detail_recommendations.py#L20) 匯回 UI 的返回網址驗證 | 將 `safe_browse_return` 移到無渲染依賴的網址模組。保留伺服器端允許清單與既有返回行為。 |
| 4 | [版面](../static/js/navigator_view.js#L4) 和 [封面比例](../static/js/browse_presentation.js#L4) 各自辨認瀏覽路徑，對 `/search` 和無尾斜線的 `/navigator` 判定不同 | 共用路徑判定，明確保留各參數的傳遞規則。測試完整頁面、追加卡片、篩選、進詳情再返回，確認 `view`、`shape` 和 `return_to`。 |
| 5 | [Navigator 回應](../src/flowinone/catalog/blueprint.py#L798) 共 344 行，同時負責網址整理、側欄、統計、圖集閱讀和頁面組裝 | 先把側欄與圖集片段拆成獨立處理函式，共用已檢查來源可見性的查詢。保留 HTML、片段與狀態碼契約。再從 [CatalogService](../src/flowinone/catalog/browse_history.py) 抽離瀏覽紀錄與已存搜尋，維持對外方法相容。 |
| 6 | [Eagle 同步](../src/flowinone/catalog/eagle_sync.py#L162) 共 384 行，分頁、續傳與刪除判定相依 | 先抽取單頁轉換。頁面資料和游標仍在同一交易提交，來源與資料夾驗證完成後才清理。保留 [中斷續傳測試](../tests/test_eagle_catalog_sync.py#L239)。 |

## 啟動、發佈和 CI

- [啟動器](../scripts/flowinone_host.py#L95) 管理 Web 與 worker 子程序，[WorkerRuntime](../src/flowinone/workers.py#L25) 管理擷取、縮圖、來源偵測、備份和預熱。保留單一啟動入口。主資料庫的工作與縮圖快取有不同的復原需求，合併前應先證明能在清掉快取時保留使用者資料和工作。
- 目前 README 與 CI 都從原始碼目錄以 editable 模式執行。[打包設定](../pyproject.toml) 能建立 wheel，但產物使用頂層 `flowinone/`，缺少 `src/`、根目錄入口、模板、靜態檔和 Alembic 遷移。離開原始碼目錄只載入 wheel，匯入 `flowinone.workers` 會因缺少 `src` 失敗。若只支援原始碼啟動，這項可以延後。若要發佈 wheel，先統一匯入路徑和資產定位，再從專案外測試啟動、遷移與靜態檔，並排除私人資料目錄。
- 繼續沿用 [現有 CI](../.github/workflows/thumbnail-regression.yml) 與 [手動回報對照表](regressions.md)。前兩項修正各加入離線 pytest。涉及瀏覽行為時，另在 1280×900 與 1440×900 用滑鼠、鍵盤驗證。

## 審查範圍

掃描 `src` 下 177 個 Python 模組、35,046 行，其中 Catalog 佔 19,043 行。另盤點 45 個遷移、9 個 Python 腳本、44 個 JavaScript 檔、32 個 CSS 檔和 101 個 HTML 模板。依 AST 靜態分析，模組最外層直接匯入的 731 條專案內依賴未形成環。計入函式內和條件式匯入後可見相互依賴，這不等同於啟動錯誤。

初次審查在原始碼副本執行 117 項 Python 測試及 86 項 Node 測試，另做暫存庫故障注入、查詢計畫與 wheel 匯入驗證。沒有操作個人收藏或連線到真實 Eagle、Chrome 及 AI 服務，也未重跑完整跨平台與桌面 CI。
