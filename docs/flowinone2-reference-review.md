# Flowinone2 借鏡整理

檢視日期：2026-10-20。依據當前原始碼、實際瀏覽器操作與 Flowinone 現行實作比較；不是只讀舊規劃書。初次檢視新增 Flowinone2 的啟動入口與參考素材；後續獲准導入的 Flowinone UI／UX 改善見第 10 節。

## 先看結論

**最值得拿回來的是「讓收藏變成可繼續探索的內容庫」的產品觀念，以及簡單、穩定的操作層級。Flowinone 現在的後端、資料來源與搜尋基礎反而較完整，不宜倒回舊原型。**

優先考慮：常用範圍入口、低干擾的卡片資訊、相關推薦的呈現、用途明確的檢視。收藏、詳情預覽、接著看、來源篩選與資料夾脈絡，Flowinone 已經有對應實作，應改善現有入口而不是再做第二套。

Flowinone2 規劃書很完整，但實作品主要是「書籤匯入＋瀏覽＋基本關聯」。React、Tauri、向量搜尋、AI 等名詞不能直接視為產品優勢。

## 1. 如何雙擊打開

在同層的 `Flowinone2` 資料夾，雙擊 **`啟動 Flowinone2.command`**。

- 使用既有 Conda `py3.11`；需要 Node.js／npm。缺少前端依賴時執行 `npm ci`，缺少 Flask 時才安裝 Python requirements。
- 每次建立最新 React 前端，再用同一個本機 Flask 程序提供頁面與 API：`http://127.0.0.1:5902`。這是新增的預覽啟動方式；舊開發方式仍是 Vite 3000＋API 5001。
- 自動開瀏覽器；保留終端機視窗。`Ctrl+C` 或關閉終端機視窗停止服務；只關閉瀏覽器不會停止。
- 重複啟動會識別既有預覽服務；啟動鎖避免同埠重複建立。其他程式佔用埠時報錯，不會殺掉對方。
- 預覽入口在 Chrome `Bookmarks` 不存在時改讀 `AccountBookmarks`。原本 UI 中的路徑說明仍是舊文字。
- 原 UI 載入時會重新匯入本機 Chrome 書籤到 **Flowinone2 自己的** `data/flowinone2.sqlite3`；不改寫 Chrome。收藏／封存等也保存在該 DB。
- 原型仍依賴 Tailwind CDN、Google Fonts 與遠端圖片，因此不是完整離線產品。啟動建置會將 Gemini key 設成空值；觀看現有 UI 不需要 AI key。

如要只看示範內容，可在 Flowinone2 目錄執行：

```zsh
./啟動\ Flowinone2.command --demo --port 5903
```

示範模式只使用暫存 DB 和合成書籤，不讀個人書籤；結束即清除。文件中的截圖均來自此模式。

建議操作順序：首頁 Grid → List → Shelf → 搜尋 → 資料夾／主題篩選 → 點卡片 → 右側 Related items → 關閉詳情 → 收藏／封存 → 左側 Favorites／Archived → Import。

## 2. 觀念與功能：哪些真的能借鏡

| 觀念／功能 | Flowinone2 實際狀態與優點 | Flowinone 對應與建議 |
| --- | --- | --- |
| 收藏是探索入口，不只是資料夾樹 | 首頁搜尋＋主題 chips＋卡片；讀到一筆就能接下一筆 | 已有主題、隨機探索、詳情與接著看。優先統一入口與上下文，讓「找回來」接到「繼續看」 |
| 少數清楚的日常範圍 | Explore all／Favorites／Archived 放在左側，容易理解 | 既有「只看最愛」、未看與常用條件可作快捷入口；保留四來源選擇，不另建重複清單 |
| 封存與喜歡分開 | `is_archived` 和 `is_favorite` 獨立；封存從首頁移除且可還原 | 收藏已存在。若確實需要「暫時收起但保留」，再定義封存；不要把 `hidden`、上游刪除、Chrome mirror 清理混成同一狀態 |
| 資料夾也是主題上下文 | 匯入保留父子 collection，一筆可屬於多個 collection，並包含祖先資料夾 | 已有來源資料夾、breadcrumb、folder filter／collection label。沿用來源脈絡；日後使用者自建跨來源主題應與來源資料夾分開 |
| 內容卡片同時支援辨識與行動 | 封面／網站／標題／描述／tag／日期／開啟次數；收藏、封存、原站分開 | 已有卡片收藏、資料夾資訊及更多操作。可以借鏡明確的行動位置；不要把所有 metadata 都常駐在每張卡上 |
| 詳情後仍可持續探索 | 大圖＋metadata＋右側 Related items，直接切到下一筆 | 已有詳情預覽與「接著看」。可讓推薦理由更清楚，保留篩選與返回位置；不是新增第二個 viewer |
| 用途導向的檢視 | Grid 看封面、List 掃標題、Shelf 橫向逛 | Flowinone 的「連續模式」是原圖／影片閱讀，和這個 List 不同。可評估額外的緊湊資訊清單；Shelf 只適合少量精選主題 |
| 匯入時先選來源方式 | Chrome Local／HTML／URL List 在同一 modal | Flowinone 已支援這些匯入與背景工作。可借鏡簡化入口，但需保留來源、重複、成功／略過／失敗及後續處理狀態 |
| 先規則，再 AI | 實際 related 是 SQL 加權，基本探索不用付費模型 | Flowinone 已有可解釋關聯與 reason_json，適合先改善推薦理由與品質；向量搜尋應以明確找不到的案例再評估 |

## 3. UI／UX：保留風格，調整密度

視覺上是深藍黑底 `#0d1117`、暖金主色 `#f4c98a`、分層 surface、圓角卡片／膠囊與 Lucide 圖示。主色用於選取狀態和主要行動，辨識性不錯。固定頂部搜尋、左側常用入口、中央結果也容易學會。

**值得保留：**搜尋在固定位置；卡片內的標題、網站與操作有穩定順序；選取範圍看得出來；詳情中的推薦不會把人送出產品；匯入方式集中。

**不宜直接複製：**

1. 首頁大標語、介紹卡與 Snapshot 占掉大量首屏。日常內容庫應讓結果先出現；說明適合初次使用或可收起區塊。
2. 1280 與 1440 桌面都是三欄網格，加上 288px sidebar、卡片內距與大圓角，卡片資訊容易換行。應按「找標題」和「看素材」分配密度。
3. 相同 source type 在每張卡又當 tag 顯示，例如 `chrome_default_bookmarks`。這是內部名稱，既噪雜又不利理解。來源應用人類可讀標籤，與主題分開。
4. 「主題」chips 實際多是網站 domain，不等於內容主題。Domain、來源、資料夾、使用者標籤應有清楚語意。
5. 缺少總結果／已載入數的明確區分。不能把目前 24 筆的收藏數，呈現成整個收藏庫的總數。
6. 詳情 modal 沒有 Escape 關閉、焦點圈限與回復、dialog 語意；關閉按鈕也缺名稱。這些不應帶入 Flowinone。
7. 搜尋、範圍、檢視與詳情都存在 React state，URL 不反映狀態；重新整理及瀏覽器返回不具完整上下文。
8. 不同網站被強制塞進固定 16:9 封面；缺圖時的大面積 domain 佔位更像空卡。Flowinone 應保留素材比例與網站備援圖策略。

首頁實際桌面配置（示範資料，不是私人收藏）：

![1440×900 首頁](references/flowinone2/home-1440.png)

詳情的左右配置與相關項目：

![1280×900 詳情](references/flowinone2/detail-1280.png)

其他參考：[1280 首頁](references/flowinone2/home-1280.png)、[List](references/flowinone2/list-1280.png)、[Shelf](references/flowinone2/shelf-1280.png)、[Import](references/flowinone2/import-1280.png)。只驗證桌面滑鼠／鍵盤，未增加手機範圍。

## 4. 前端與後端

### Flowinone2 實際資料流

```mermaid
flowchart LR
  UI[React 元件] --> API[services/api.ts]
  API --> Bridge[BookmarkBridge 介面]
  Bridge --> HTTP[HTTP adapter]
  HTTP --> Flask[Flask routes]
  Flask --> Import[Import adapters / metadata]
  Flask --> DB[(SQLite + FTS5)]
  Import --> DB
  Host[規劃中的 desktop host] -. 未提供 runtime .-> Bridge
```

- 前端：React 19、TypeScript、Vite、Lucide；Tailwind 透過 CDN 執行。UI 由 App、Header、Sidebar、VideoCard、ImportModal、PlayerOverlay 六個主要元件構成。
- API facade 與 transport bridge 分開：`api.ts → bookmarkBridge.ts`。如果 host 注入完整的 `__FLOWINONE_BRIDGE__`，介面可接 desktop adapter；目前沒有桌面 host 實作，使用 HTTP。
- 後端：Flask app factory＋`sqlite3`；`app.py` 同時包含路由、查詢 SQL、序列化、匯入協調與狀態更新。小原型容易理解，擴大後責任過度集中。
- 匯入 parser 與共用 `ImportedEntry`／`BaseImportAdapter` 是可借鏡的邊界：來源解析後走同一條正規化、collection、tag、asset、FTS 流程。
- HTML／URL 匯入逐筆抓 metadata，仍在 HTTP request 內同步執行；`import_jobs` 雖記錄狀態，並不是背景 queue／worker。Chrome JSON 匯入刻意不抓 metadata。
- `useDeferredValue` 不是網路 debounce；查詢 effect 沒有取消或版本檢查，較慢的舊回應可能蓋過新查詢結果。此模式不值得照搬。

### 對 Flowinone 的取捨

Flowinone 現有 Flask＋Jinja＋原生 JS 可以做相同互動，且已有 Web／Worker 分工、Catalog／Resource service、來源 adapter、持久 queue、縮圖下載與失敗重試。**不需要為視覺一致性換 React，也不需要為本機讀檔改成 Tauri。**

可以借鏡「畫面不直接知道資料怎麼取得」的介面概念；只有當同一功能確實需要多種 transport 時，再抽 bridge。若日後只剩單一 Flowinone，先追求清楚的 service 邊界，不必先建立兩個產品共用的 package。

## 5. DB：值得保留的模型與不可退步的地方

| Flowinone2 表／模型 | 值得理解的設計 | Flowinone 的處理建議 |
| --- | --- | --- |
| `items`＋`bookmark_pages` | 共通 item 與網頁專屬 metadata 分開 | 現有 Catalog／Resources 已有更完整責任分工，沿用 |
| `assets` | asset 用 ID 引用，支援 remote_url／local_path／尺寸等 | 現有縮圖 cache 與檔案邊界較完整；不要為統一表名搬資料 |
| `tags`＋`item_tags` | 多對多、tag_type、weight、source | 可借鏡區分標籤來源與型別；避免把來源標籤混進內容相似度 |
| `collections`＋`collection_items` | 父子階層與多對多，可保存 position | 可作未來使用者自建跨來源主題的模型參考；現有來源 folder 不要轉成可任意改寫的自建 collection |
| `user_events`＋open count | 事件與彙總支援最近、常開、回訪 | Flowinone 已有 `catalog_events`、`item_user_state`、瀏覽 session；重用即可 |
| `items_fts` | title／description／domain／channel／tags／collections 都能索引 | Flowinone 的 Catalog FTS、Resource 全文、BM25 與命中理由更完整；若漏資料夾語意，再在現有索引補足 |
| `import_jobs` | 能追匯入完成或失敗 | 現有持久工作 queue／worker 更適合大量匯入，不能退回同步請求 |
| WAL＋foreign keys | 基本交易與關聯完整性 | 已有 WAL、busy timeout、worker 競爭處理及 Alembic；原型只有 `CREATE TABLE IF NOT EXISTS`，缺 migration |

特別不能照搬的資料行為：

- canonical URL 唯一可以去重，但 `items.source_type` 只有一個值；再次由另一來源匯入會覆寫來源。Flowinone 的多 origin 與 Chrome GUID／profile binding 應保留。
- 舊匯入把新的 tag／collection 加上去，沒有完整移除過期歸屬，也沒有 Chrome 刪除鏡像。不能視為可靠同步。
- URL 正規化只有遇到 `utm_source` 才處理其他 `utm_*`，且直接 unquote path。不要取代 Flowinone 現有 canonicalization。
- 來源、個人狀態與可重建投影要分清楚。封存不應使來源刪除判定改變；直接搬 Flowinone2 SQLite 也不會自動成為 Flowinone 的資料。

## 6. 推薦邏輯：借鏡可理解性，不照抄分數

目前 Related items 分數：

```text
同 domain：+2.5
任何共同 collection：+2.0
每個共同 tag：+1.5
同分再按 imported_at 排列
```

這很適合原型驗證「看完這筆接什麼」。但所有 Chrome 項目共用 source tag，許多又共用根資料夾；不相關內容也容易拿分。甚至沒有共同特徵的零分項目也可能補進結果。SQL 沒有把分數／理由交給 UI 顯示，也沒有完整沿用使用者的來源／封存範圍。

Flowinone 已有 `DiscoveryService`、`item_relations`、`reason_json`、版本化演算法，以及推薦候選套用查詢 context。建議保留這些能力，改善理由文字，例如「同資料夾：設計參考」「共同標籤：排版」。若要加 domain 訊號，應排除太寬的網站／根資料夾／來源 tag，並限制同 domain 占比。不是單純改成 Flowinone2 的三個常數。

## 7. 哪些只是規劃，哪些是未完成

| 項目 | 實際狀態 |
| --- | --- |
| Chrome JSON／HTML／URL 匯入、集合、FTS 查詢、收藏／封存 | 已實作；仍有同步與分頁限制 |
| 三種卡片檢視、詳情、相關內容 | 已實作；PlayerOverlay 名稱雖叫 Player，實際沒有內嵌影片播放器 |
| Tauri／Electron 桌面 app | 只有方向與 bridge adapter，沒有 app shell／native host |
| FAISS／向量 DB／embedding／hybrid search | 設計計畫；目前沒有實作 |
| AI 分類／摘要 | 留有未接入現行 UI 的 `geminiService.ts`；不是可用功能。摘要提示只憑影片標題推測內容，不能當真實內容摘要 |
| 網頁快照／離線閱讀 | 有 `snapshot_status` 等欄位，沒有實際快照擷取流程 |
| 個人化推薦／recent interest feed | 有 open event／計數基礎，沒有完整個人化 feed |
| 搜尋同時回傳 item／collection／tag | `/api/search` 有 endpoint；目前 UI 主要呼叫 `/api/items`，沒有呈現完整混合搜尋結果 |

另外確認的原型缺口：

- API 有 page 參數與 pagination，但前端固定 `page_size: 24`，沒有下一頁或載入更多；sidebar 也只取前 18 個 collection。
- 部分中文查詢靠 LIKE；中英混合查詢的 ASCII token 會進 FTS，中文部分可能被忽略。不能當完整中文搜尋方案。
- 每筆結果各自讀取詳情／tags／collections，存在 N+1 查詢；大量資料不能僅以小頁面正常顯示推論效能良好。
- 卡片「開原站」不記 open event；詳情的原站按鈕才記錄，數據不完整。後者先 await API 再 window.open，也有被瀏覽器視為非直接使用者動作而阻擋的可能。
- 標記／詳情等非主載入操作錯誤沒有一致 UI 回饋，bootstrap 錯誤也可能在後續載入時被清掉。
- 原 API 使用 wildcard CORS，缺少 Flowinone 現有的本機 Host／Origin／CSRF 防護；只能當本機原型，不能當可直接取代的服務基礎。
- Vite build 成功不代表型別檢查成功：目前 `tsc --noEmit` 因 `geminiService.ts` 引用不存在的 `Video` type 失敗。未為參考需求重修未使用的 AI 模組。

## 8. 建議導入順序與完成條件

以下是初次檢視時的候選工作；後續已導入的 UI 改善見第 10 節，封存、自建主題集合等仍未實作。

| 順序 | 工作 | 對應現有位置 | 完成條件 |
| --- | --- | --- | --- |
| 1 | 常用範圍更容易抵達 | `templates/browse.html`、`_catalog_filters.html`、`_catalog_context.html` | 全部／最愛／未看一兩步可達，保留來源與已選條件，不新增另一組狀態 |
| 2 | 卡片與工具列減噪 | `_item_card.html`、`static/css/gallery.css` | 網站、標題與主要操作易辨識；1280×900／1440×900 無頁面橫向溢位；長中文標題不擠壞操作 |
| 3 | 改善「接著看」理由與範圍 | `catalog/discovery.py`、`_detail_content.html`、`navigator_detail.js` | 推薦說得出原因、遵守來源／篩選；關閉詳情可回到原來位置 |
| 4 | 評估真正的緊湊清單 | Navigator 檢視與卡片 template | 用來掃標題／網站；不更名或取代原圖影片的連續閱讀模式 |
| 5 | 需要時才加封存 | `item_user_state`、Catalog query／API＋migration | 封存與刪除／隱藏分開、能還原、能搜尋，所有清單／推薦／統計定義一致 |
| 6 | 需求明確再加自建主題集合 | Catalog／collection service＋migration | 能跨來源收錄、移除不刪原檔，與 Chrome／Eagle folder 同步責任分離 |

暫不建議：整體改 React、導入 Tauri、合併兩個 DB、建立向量庫、一次加入所有檢視、恢復已移除的筆記／專案工作流。它們都不是這次 UI 參考所需的前提。

## 9. 驗證、參考保存與刪除 Flowinone2 之後

本次已完成：

- 雙擊入口的 zsh 語法檢查、執行權限與實際啟動；Vite production build 成功。
- 已從 Finder 開啟 `.command`，確認 5902 的預覽識別與 health endpoint 正常。重複啟動復用既有服務；以測試 listener 佔用另一個埠時，啟動失敗且原 listener 保留。
- 原有 `backend.test_api` 三項測試通過：匯入／查詢、collection／收藏封存、Chrome JSON 匯入。這三項不涵蓋所有 UI 或大量資料情境。
- 真實瀏覽器 1280×900、1440×900 首頁，並以示範資料操作搜尋、Grid／List／Shelf、詳情與相關內容、收藏、封存與還原、匯入視窗。
- 1280 首頁 document 寬度檢查未發現頁面橫向溢位；Shelf 內部橫向捲動屬原本設計。Escape 未關閉詳情，列為缺口。
- 型別檢查另外失敗，原因如上；不影響目前 Vite 預覽建置，但仍應記錄。

參考截圖使用示範資料。原型程式碼和清單另存於本機封存目錄。

## 10. 已導入 Flowinone 的第一輪 UI／UX 改善

2026-10-20 依使用者要求實作，沿用 Flask／Jinja／原生 JS、既有 Catalog query／API／推薦資料；沒有新增 DB schema、封存狀態或 React 依賴。

- 常用範圍直接放在搜尋下方：「全部項目／我的最愛／尚未瀏覽」。最愛與未看可組合並可取消；切換保留搜尋、來源、標籤、資料夾、排序及顯示設定，清除分頁。
- 「隨機探索／儲存條件」不再藏在輔助選單；結果旁顯示來源範圍，最愛／未看頁標題反映當前條件。
- 網頁卡片直接顯示網站與來源；有資料夾時提供簡短脈絡，完整路徑仍可查看。收藏與開原站可直接操作，已收藏狀態可辨識。圖片自動隱藏名稱、原比例與連續閱讀維持既有方式。
- 收藏預覽在三套桌面外觀中都把「接著看」放在右側。既有 `shared_tags` 與持久化 `shared` 特徵轉成「共同標籤／標題線索」，不把 `tag:`／`word:` 直接露出；類型名稱也以中文顯示。
- 更新使用說明，並以合成資料檢查 1280×900、1440×900 的 baseline／curator／workbench。六種組合沒有頁面橫向溢位，首排收藏位於約 299px；已操作組合篩選、預覽、Escape 關閉與焦點返回。
- 回歸：Python 393 項通過（排除 4 項 online／performance），Node 40 項通過。新增測試涵蓋範圍組合、上下文保留、標題與兩種推薦理由來源。

以下是實際 Flowinone 模板搭配暫存示範收藏的畫面；示範資料、DB 與私人設定沒有加入 Git：

![Flowinone 更新後的 1440 桌面首頁](references/flowinone2/flowinone-after-1440.png)

[1280 桌面首頁](references/flowinone2/flowinone-after-1280.png) · [詳情與推薦](references/flowinone2/flowinone-detail-1440.png)
