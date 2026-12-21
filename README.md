# Flowinone — 快速接手指南

Flowinone 把 **本機圖片／影片、Eagle、Chrome 書籤、Flowinone 匯入的網址 Resources** 放到同一個介面瀏覽與搜尋。技術主體是 **Python + Flask + Jinja HTML template + SQLite**，互動功能用少量 JavaScript 呼叫 API。完整三張圖見 [現行架構](docs/architecture.md)。

首頁現在依真實收藏推薦多種 Collection：精選、主題、人物／創作者、最近更新與接著逛。可搜尋集合、依內容類型探索，或開完整分頁目錄；主題探索從集合進入作品；已開始閱讀的作品另有續看入口。每張卡片的「整理」可置頂、隱藏、保存為智慧集合，或選封面與順序。「設定與管理 → 首頁集合整理」可以恢復隱藏入口。圖集在首頁按本計數，不重複計算書內頁面。「我的收藏」仍提供完整 Catalog；General 的「履歷與求職」與既有返回流程繼續保留。設計、盤點、升級與驗收見 [多主題首頁實作紀錄](docs/home-discovery-implementation.md)。

「設定與管理 → 瀏覽設定」提供「導覽列設定」和「來源分類規則」。影片、漫畫／圖集預設開啟 NSFW 的書籤與 Eagle。可分別設定 NSFW 和 Music 的書籤資料夾，也能指定每個 Eagle 資源庫的分類方式。入口可新增、調整順序及儲存檢視。瀏覽模式統一為 **General** 與 **NSFW**，舊連結仍可使用。既有資料庫需先升級至 `0047_general_nsfw`，詳見[導覽入口與來源分類](docs/browse-modes.md)。

Worker 會在背景預熱常用模式／來源的首頁聚合，未準備的條件仍即時計算。圖集與影片保存閱讀位置，卡片與首頁「繼續閱讀」可接回頁碼或播放時間；圖集的「同主題下一本」留在原集合並跳過已讀完的作品。「設定與管理 → 分類欄位 → 人物別名與同義標籤」可預覽、儲存或移除名稱對應，讓舊名稱與正式名稱找到同組作品；不回寫 Eagle。細節與驗證見 [瀏覽延續與主題整理](docs/browse-continuity-implementation.md)。

這份 README 的目標：讓你快速知道 **有什麼能用、如何驗證、結果由哪段程式造成、要改哪裡**。完成第一輪後，你應該能自己追完一個「操作 → route → 資料 → 畫面」的流程。

首頁可「建立 Collection」，收藏搜尋可「存成 Collection」；以關鍵字、標籤、資料夾與既有搜尋篩選建立會自動更新的智慧集合，放在指定模式首頁。「設定與管理 → 智慧集合」提供編輯與移除。完整規則與「水彩」驗證見 [自訂智慧 Collections](docs/smart-collections.md)。

頂部「影片」及「漫畫／圖集」提供固定類型專區，搜尋旁可切換 **NSFW／General**。兩個專區共用上次選擇的範圍，搜尋、來源／資料夾探索、最愛、未看、隨機探索、推薦與清除篩選也會保留它。影片播放與單本圖集閱讀沿用既有流程。範圍、相容性與測試見 [影片與漫畫／圖集專區](docs/video-channel.md)。

舊原型參考：[Flowinone2 借鏡整理](docs/flowinone2-reference-review.md) 保存啟動方式、桌面截圖、功能／UI／架構／DB 比較與選定原始碼快照，供後續棄用 Flowinone2 時查閱。

- 第一次讀：本頁 → [現行架構](docs/architecture.md) → [動手接手練習](docs/hands-on.md)。先認識四個來源，再看資料流和 Web／Worker，最後用一個操作驗證。
- 要安裝、日常使用或排錯：查 [使用手冊](docs/renderer-architecture.md)；測試與排錯見本頁對應章節。

## 四個資料來源，一份 Catalog

| Catalog 來源 | 原始資料在哪裡 | 如何進入統一搜尋 |
| --- | --- | --- |
| Local | 設定的本機圖片／影片資料夾，可附 `.flowinone.json` | 先掃描到 `item_db.db`，再同步到 Catalog |
| Eagle | Eagle library／執行中的 Eagle local API | 經 Eagle adapter 同步 |
| Chrome Bookmarks | Chrome Default profile 的 `Bookmarks` JSON | 解析書籤檔並同步；不安全或非網頁 URL 略過 |
| Resources | Flowinone 主 SQLite 中自行匯入的 URL 與 `data/content/` | 建立／更新 Resource 後投影到 Catalog |

```text
Local 檔案 → item_db.db ─┐
Eagle API ───────────────┼→ Catalog（主 SQLite）→ 我的收藏（Navigator）
Chrome Bookmarks ────────┤
匯入 URL → Resources ────┘
                └→ processing_jobs → Worker 擷取 → data/content/ → Catalog 全文索引
```

「我的收藏」預設包含四個來源。Navigator 搜尋列上方提供「全部來源／書籤／Eagle」，點選即套用，並標示目前範圍；搜尋、接著看與返回均沿用選定來源。「篩選」面板內仍可複選書籤、Eagle、本機與新增網址，按 Apply 後生效，至少保留一個來源；「全選」勾選四來源後仍需按 Apply。選擇寫入目前網址，例如 `?source=bookmarks&source=eagle`。同一瀏覽流程的搜尋、分頁、推薦與返回連結會帶入來源，重新整理及瀏覽器上一頁／下一頁依各網址的選擇還原。直接開啟未指定來源的收藏入口時，顯示預設範圍。頁內「重設／清除條件」保留來源。切換來源保留其他頁內條件，但回到第一批結果，並清除已排除來源的資料夾條件；未包含書籤時，書籤資料夾顯示空狀態並提供「加入書籤來源」。管理頁的同步、匯入與維護依操作指定的來源執行。舊 `scope=gallery` 連結仍只查 Local、Eagle、Chrome。`/resources/` 提供新增網址、匯入與處理工具；閱讀內容仍由 Resource 詳情呈現，Navigator 讀 Catalog 投影。同一 URL 可同時有 Chrome 與 Resource 兩個 origin，但在 Catalog 合成一個 item。網頁／PDF 文字、字幕和可選 AI 摘要是 Resource 的內容，並非額外 Catalog 來源。三張可追程式與儲存層的圖見 [現行架構](docs/architecture.md)。

找程式碼時，先看 `src/` 的應用邏輯；`scripts/` 是匯入、維護與 macOS 啟停的執行入口。根目錄的 `run.py` 供 Flask 與手動啟動使用，`config.py`、`routes.py` 只保留舊匯入相容性；設定與路由實作已在 `src/flowinone/`。

## 功能清單

以下路徑都接在 `http://127.0.0.1:5894` 後面。

| 功能 | 怎麼用 | 成功時會看到什麼／限制 |
| --- | --- | --- |
| 多主題首頁 | 開 `/home/`；上方選來源，點主題再逛作品 | 主題 Collection 優先，續看區輔助；首批候選有上限，完整目錄 `/home/collections/` 每頁 24 個集合 |
| 首頁集合整理 | 卡片「整理」，或 `/library/collections/home/` | 置頂、順序、隱藏／恢復、成員封面、保存成智慧集合；不搬動或刪除原檔 |
| 收藏瀏覽 | 開 `/navigator/`，選主題、類型或排序 | 網格／連續兩種模式；網格以圖片為主，連續模式直接混排原圖與影片 |
| 收藏搜尋 | 在「我的收藏」輸入關鍵字 | 四來源的搜尋結果與命中片段；擷取完成的 Resource 全文也能被找到 |
| 收藏、未看、隨機探索 | 卡片按「收藏」；進階篩選選未看，或按「隨機探索」 | 收藏狀態、篩選結果；同一個 seed 維持同一隨機順序 |
| 常用條件、回到瀏覽位置 | 結果上方按「儲存條件」；用「主題／常用」或快速開啟重訪 | 保存來源與查詢條件；最近瀏覽與返回位置另由 session 管理 |
| 盤點全部收藏 | 右上角齒輪開啟 `/library/` | 去重總數、四來源範圍與跨來源表格，包含封存、隱藏、失效及離線來源的既有索引 |
| 表格與批次整理 | 在收藏總覽搜尋、篩選、排序或設定欄位；勾選本頁項目 | 每頁 50 筆；欄位選擇會記住；可批次最愛、隱藏／取消隱藏、Chrome 封存／還原；不適用的操作不顯示 |
| 更新來源索引 | 「設定與管理」→「來源與同步」→「同步變更」 | 各來源顯示同步狀態與筆數；Web 會排 job，需要 worker |
| 自動偵測來源變化 | 「來源與同步」→「啟用自動偵測」 | macOS 本機使用 FSEvents，其他來源沿用輪詢；先建立基準，變化穩定後排同步 |
| [找相似作品、圖片與長相](docs/similarity-search.md) | 卡片「⋯」選擇搜尋方式 | 本機與 Eagle 圖片可比對視覺內容，Eagle 人臉可切換人物或作品。原「分析本機圖片」仍可用於重複與近似比對 |
| [人臉探索](docs/smart-collections.md#人臉探索) | 模式首頁 → 人臉探索 | 跨 Eagle 影片、圖片和圖集查看人臉群組，管理命名、合併、拆分和自動更新 |
| 重複圖片檢閱 | 「設定與維護」→「重複圖片檢閱」，選參考圖片、開啟、顯示位置或複製路徑 | 只記錄 Flowinone 的參考選擇，不會刪除或搬動來源檔案 |
| 匯入網址 | 開 `/resources/` 加入 URL；也可匯入 Chrome、JSON／HTML 書籤檔 | 建立 Resource、去除重複 URL，並排入擷取工作 |
| 網頁／PDF／影片內容擷取 | 開著 worker，在 Resource 詳情看工作狀態、metadata 與全文 | 依來源擷取網頁、PDF、YouTube 字幕或 GitHub 內容；實際可用性取決於來源 |
| AI 摘要與標籤 | 設定 LLM provider 後，在 Resource 詳情勾選 AI 再擷取 | 可選功能；需設定 `LLM_BASE_URL`、`LLM_MODEL`，依 provider 需求加 `LLM_API_KEY`；可用本機或外部服務 |
| Resource 標籤、相關內容、版本差異 | 詳情頁修改 tag、查看相關資源；「重新擷取」後看「查看差異」 | 只有擷取文字內容改變才產生新的文字快照；比較需要至少兩個版本 |
| 來源專屬頁面 | `/library/sources/` 進來源與同步；`/folders/`、`/chrome/`、`/EAGLE_folders/`、`/EAGLE_tags/`、`/EAGLE_smart_folders/`、`/EAGLE_stream/` | 保留來源自己的資料夾／樹狀／標籤瀏覽；Eagle 需開啟且 API 可連線 |
| 本機索引、圖片／影片 viewer | `/item_db` 按「同步索引」或「補縮圖」；從卡片開啟 viewer | 顯示本機索引與媒體詳情；索引更新成功後會接著同步 Catalog |
| 可攜 metadata（sidecar） | 用下方維護指令 audit／export／import `.flowinone.json` | metadata 隨本機素材保存；import／export 預設 dry-run |

全站共用頂部導覽與[可收合的收藏側欄](docs/workbench.md)。左上角按鈕或 Ctrl／⌘ + B 開關側欄，右上角齒輪直接開啟淺色的「設定與管理」。頁面測試位於管理側欄的「開發工具」。參見[頁型與路由](docs/ui-consolidation.md)。

啟用 Eagle 後，從左上角選單點「Eagle 管理」，或從齒輪進入「設定與管理」，在「收藏管理」下點「Eagle 管理」。管理清單同時顯示 General 和 NSFW，開啟作品時才套用該作品的瀏覽模式。

每次 Eagle 同步成功後，Flowinone 都會將五星圖片與影片加入「我的最愛」，包含先前已索引的項目。圖集內的五星圖片只會收藏單張。降星或清除星級會保留最愛。在 Flowinone 手動移出最愛後，即使重新評為五星或完整重掃也不會自動加回，仍可手動加入。最愛操作不會回寫 Eagle。想找圖集內的五星圖片，可在「我的收藏」選「圖片」、來源「Eagle」，再開啟「我的最愛」。

圖集標題列的「⋯」管理整本圖集。單頁閱讀時，圖片右上角的「⋯」只操作這張圖片。也可以在卡片或閱讀圖片上按右鍵，Shift 加右鍵會保留瀏覽器選單。點彈窗外或按 Esc 可關閉視窗，已送出的操作會繼續。

Eagle 單筆移出或移至垃圾桶後，Flowinone 會先更新相關素材、圖集張數與封面，再由 Worker 核對來源。「移除圖集與管理素材」會列出直接成員及共用數量。預設只解除資料夾關聯，另可選擇將專屬素材或全部素材移至垃圾桶。選擇全部會影響其他資料夾。子資料夾不會遞迴處理。一般資料夾本身會保留，若要刪除空資料夾，請用「在 Eagle 開啟資料夾」。批次操作在資料庫旁的 `eagle-audit/` 記錄每筆寫入前的資料夾、網址及預計變更。中斷時先核對 Eagle 和同步狀態，避免重複操作。

收藏總覽的「全部」是仍保留來源關聯的 Catalog 紀錄，每個收藏計一次；來源筆數則是各來源關聯的去重收藏數，同一收藏可能出現在多個來源，不能相加。總覽獨立於瀏覽頁的來源選擇，始終顯示「符合條件／全部」；尚未同步的內容標為完整性未知。來源不可用時保留上次索引與最後狀態時間，不會以零筆取代。點擊名稱可在側欄查看完整位置與各來源紀錄，Esc 關閉後保留清單位置。完整數量、狀態與操作定義見 [收藏管理](docs/collection-management.md)。

「設定與管理 → 分類欄位」可設定人物、作品國家／地區、有無碼、題材及網站欄位對應；支援新增分類、人工覆寫、分類 column 與組合篩選。Eagle album 分開呈現自身標籤、全體共同標籤及成員包含比例；分類原文與人工修改都會保留。操作與升級方式見 [分類與 Album](docs/classification.md)。

「設定與管理 → 媒體待確認」可逐筆查看收藏標題、不確定原因與原站，選擇影片、Album 或維持網頁後儲存。提供搜尋、分頁與待確認／已確認狀態，已確認項目可改選；人工決定會套用至 Navigator 的專區、搜尋及數量，原始來源類型保留。操作、匯入與驗證見 [媒體確認清單](docs/media-review.md)。

結果上方可直接切換「全部項目／我的最愛／尚未瀏覽」；最愛與尚未瀏覽可同時啟用，再按一次可取消。「全部項目」只取消這兩個條件，保留搜尋、來源與其他篩選。旁邊可「隨機探索」或「儲存條件」。網頁卡片顯示網站與資料夾脈絡，收藏、開原站可直接操作；詳情右側的「接著看」依目前篩選顯示共同標籤或標題線索。

網格以圖片為主，可切換名稱與縮圖比例；連續模式以 900px 同寬呈現原圖與影片，接近底部自動追加，並保留詳情返回位置。Eagle 圖集可混排同資料夾的圖片與影片；一般書籤提供封面與原站入口。完整行為見 [網格與連續模式](docs/gallery-reading.md)。

「我的收藏」預設按最近加入排列，主題探索沿用既有標籤與目前條件，並非語意分類或個人化模型；「隨機探索」使用 seed 維持分頁順序。搜尋、篩選與排序保留模式及來源選擇，舊檢視值對應網格或連續模式。Collection 首頁獨立於項目清單；履歷與求職使用主題規則，瀏覽模式使用人工與明確來源規則，並非影像／語意辨識模型。原有主題探索的限制與手動流程見 [操作練習](docs/hands-on.md#9-主題探索如何驗證)。

OCR／人物資料有基礎介面，尚不是完整的日常瀏覽功能。舊筆記／專案工作流與筆記匯出功能已移除；目前也沒有跨裝置同步。

## 啟動

以下命令都在 repo 根目錄執行，使用既有 Conda 環境 `py3.11`。

### 首次設定或升級

先確認 repo 根目錄的 `config.json` 指向存在的媒體資料夾。兩個路徑可以相同，請把範例換成你的實際路徑；已有設定就保留：

```json
{
  "DB_route_external": "/absolute/path/to/media",
  "DB_route_internal": "/absolute/path/to/media"
}
```

`external` 是目前本機索引預設掃描的 root；`internal` 也供來源瀏覽／媒體存取使用。未設定時，互動啟動會嘗試跳出資料夾選擇視窗；無桌面環境可用 `FLOWINONE_HEADLESS=1`，路徑不完整會直接報錯。

```bash
conda run -n py3.11 python -m pip install -e '.[dev]'
conda run -n py3.11 flask --app run resources-db-upgrade
conda run -n py3.11 flask --app run flowinone-doctor
```

預期：升級指令顯示 `resource database is at head`；doctor 的兩個媒體 root 與主資料庫檢查顯示 `OK`。doctor 不代表 Eagle、Chrome 或網頁抓取已驗證成功。

升級會先備份既有主 SQLite；舊版 migration `0007`、`0008` 會移除工作流／筆記資料，升級舊庫前請確認備份。平常啟動不需要每次重裝依賴或升級資料庫。

### 主資料庫備份與還原

預設將主 SQLite 備份寫到與 `data/` 並列的 `data-backups/`。可設定 `FLOWINONE_DB_BACKUP_DIR` 指向外接碟或其他目錄。Worker 運作期間約每 24 小時保留一份經完整性檢查的快照，輪替最近兩份。手動備份和升級前的備份另有時間戳記。

```bash
conda run -n py3.11 flask --app run resources-db-backup
conda run -n py3.11 flask --app run resources-db-restore "/path/to/backup.sqlite3.bak" --to "/path/to/restored.sqlite3"
```

還原前先停止 Web 和 Worker。省略 `--to` 會還原到設定的主庫路徑，例如整個 `data/` 被刪後。還原指令要求目的地沒有現存資料庫或 SQLite 附屬檔。備份包含收藏、演員、作品關聯和其他主庫記錄。Eagle 素材、本機影片及 Resources 的獨立內容檔案各自保存。

### 影片演員、圖集模特與漫畫作者

在影片詳情的「演員 → 編輯演員」建立新人物，或選擇現有人物以連結同一人的其他作品。點演員名字會在目前影片模式與來源範圍中查詢相同人物 ID。「人物線索」仍可按來源名稱搜尋。只知道藝名時可以直接使用公開署名。

確認後的影片演員、圖集模特與漫畫作者都儲存在 Flowinone 主資料庫。Eagle 備註供同步時讀取原始署名，Description 更新由外部資料工具管理。Worker 啟動時會取消舊版的影片署名回寫工作。新資料庫首次同步 Eagle 影片時，仍可讀取既有的 `[Flowinone Cast v1]` 區塊重建歷史關聯。

### 同群相簿

「作品資料」會顯示「同群相簿」。點擊「查看同群」可在目前的瀏覽模式與來源中查看模型認為主角相同的圖集。這個群組是本機比對的候選結果，人物署名仍由原有的編輯功能管理。

先完成主要 Eagle 資源庫的同步和 Flowinone 資料庫升級。將既有 buffalo_l 的 `det_10g.onnx` 和 `w600k_r50.onnx` 放在同一個本機資料夾，再執行下列指令。

```bash
conda run -n py3.11 python -m pip install -e '.[face-groups]'
conda run -n py3.11 flask --app run catalog-refresh-album-face-groups --model-dir /path/to/buffalo_l
```

預設掃描主要庫所有已索引的 Eagle 圖集，每本均勻抽最多 10 張原圖。`--samples` 可調整上限，`--all-photos` 可掃描所有已索引的原圖。使用本機 CPU、偵測信心 0.70、最大餘弦距離 0.50 和至少 3 張照片找出每本圖集的主角。跨圖集至少需要 2 組互不重複的代表照配對，且群內每對圖集都要達標。比較時排除兩本受掃圖集中共用的同檔副本。

掃描可離線執行，Eagle 僅供讀取原圖。Flowinone 會在完整掃描後一次更新群組和各本圖集的處理狀態。中斷的掃描可重跑以接續，暫存的人臉向量在完成索引更新後清除。Eagle 新增或調整圖集後，先做一般 Catalog 同步，再重跑此指令。

### Eagle 人物封面

完成 Eagle 同步後，可使用同一組模型和本機 FFmpeg 更新人物封面。只需有作品署名，不必先完成人臉分群。

```bash
conda run -n py3.11 flask --app run catalog-refresh-person-portraits --mode nsfw --model-dir /path/to/buffalo_l
```

依目錄選擇 `--mode general`、`--mode nsfw` 或 `--mode music`。預設跳過版本未變的作品。`--force` 重掃全部符合範圍的作品。`--retry-missing` 只針對尚無自動人臉候選的人物，在單獨署名影片多取 96 幀。結果存入本機 Flowinone 資料庫，不改動 Eagle。詳見[選擇封面](docs/smart-collections.md#選擇封面)。

跨媒體推薦另用 `catalog-refresh-face-index` 建立本機特徵索引。人物集合的「待確認」可逐筆或批次確認、排除、稍後處理與撤銷。詳見[人物作品推薦與參考臉](docs/smart-collections.md#人物作品推薦)。

### 同群影片

「影片資訊」會列出「同群影片」。展開可查看目前模式與來源下的強候選、待複核影片和兩邊的代表畫面時間。點本片時間可跳到畫面，點候選時間可開啟對方影片並定位。演員署名由原有的人工確認流程管理。

使用本機 FFmpeg、`face-groups` 選用套件，以及上節的 buffalo_l 權重。先升級 Flowinone 資料庫並確認 Eagle 影片已同步和索引片長。

```bash
conda run -n py3.11 flask --app run catalog-refresh-video-face-groups \
  --model-dir /path/to/buffalo_l --eagle-id EAGLE_VIDEO_A --eagle-id EAGLE_VIDEO_B
```

每部影片預設取前、中、後各一段，約每秒 4 幀，使用 buffalo_l 偵測和辨識。依剪接與人臉軌跡分群後，餘弦距離 `0.40` 以內的群可成為強候選，`0.50` 以內的其餘候選留待複核。每對至少須有兩組非重複時間的代表畫面，原始檔副本及重複畫面會排除。要重現有固定時間窗的試跑，可以用 `--selection /path/to/report.json` 傳入含 `videos`、`eagle_id` 和 `windows` 的本機 JSON。

指令只比對所選的原檔，將候選和時間戳寫入 Flowinone。資料來源可離線使用，Eagle 維持唯讀。成功發佈後清除向量暫存。縮圖、向量與匹配結果皆由本機處理。

### 網站觀看次數與精簡排序

一般排序保留「最近加入、網站觀看次數、標題、隨機探索」；搜尋未指定排序時使用相關度，圖集內保留頁碼／檔名順序。「依最近瀏覽」與「依我的開啟次數」移到結果旁的更多選單；我的最愛保留為篩選。舊 `newest` 網址對應最近加入，其餘舊排序網址仍可開啟。

網站觀看次數來自原站數據，與 Flowinone 的個人開啟次數分開儲存。升級至 `0019` 後，可回填現有 Eagle 註解中的結構化快照，無需連線 Eagle 或網站：

```bash
conda run -n py3.11 flask --app run catalog-metrics-import
```

後續來源同步會自動投影這些資料。支援目前作品的 `views`、`statistics.viewCount`、`metadata.statistics.viewCount`，以 `galleryUrl`／`url` 連回作品；不讀相關影片、作者或縮圖的數字。沒有取得時間的快照明確標示時間未知，Eagle 星等另存於來源 metadata，不當作網站人氣。

選擇「網站觀看次數」會顯示目前範圍的資料覆蓋率，以及卡片上的原站數字。「更新這頁觀看次數」只將這頁可見作品排入既有 Resource Worker，完成後重新整理。需保持平常的 Web＋Worker 啟動流程運作；只啟動 Flask 不會處理佇列。更新後回到第一批，避免沿用排序變更前的分頁游標。

目前提供 YouTube 與設定的影音平台 metadata、圖集標頭計數，以及頁面 JSON-LD 的 WatchAction／ViewAction。網站限制、403、登入需求或缺少計數都可能導致無法更新；不使用瀏覽器 cookies、不下載影片、不以 AI 推估。數據存於 `catalog_web_metrics`，來源透過 `catalog_metric_links` 共用，圖集僅在全部成員對應同一作品時繼承計數，不加總圖片的觀看次數。跨來源不重複發出同一作品的工作。

未知與 0 分開，未知排在最後；更新失敗保留上次數值，更多資訊顯示來源、取得時間與失敗狀態。排序讀取本機 DB，不會在開頁時爬網。不同網站的觀看定義不一致，目前呈現原始累計數，沒有混合成跨站熱門分數。偏好排序另見下節，與網站觀看次數獨立。

### 符合偏好排序

「符合偏好」依你明確標記的「喜歡這類／少看這類」，以收藏標籤與標題線索排序；music、NSFW、General 各自累積，開啟次數、網站觀看數及最愛不會自動當成喜歡。這是本機、可解釋的偏好排序，無需 AI API 或外傳內容。

切換到「符合偏好」後，可直接在卡片標記；其他排序也能從項目的更多選單給回饋。再按一次已選的按鈕即可取消，改選另一個只更新同一筆回饋。數據沒有回饋時依最近加入排列；有回饋後，明確喜歡的項目優先、少看的項目後移，其餘按相似標籤及標題線索排列，同分依最近加入。少看不會隱藏或刪除收藏。

卡片顯示推薦理由，不以百分比宣稱預測準確率。儲存回饋後保持卡片位置，按「重新套用排序」才更新結果，便於連續標記；原有搜尋、Collection、來源、最愛、尚未瀏覽與反向排序都可繼續使用。分頁游標綁定該模式的偏好版本，另頁更新偏好後，網頁會回到第一批，API 回傳 409；其他模式的回饋不影響游標。

資料庫 `0020` 新增 `catalog_preference_feedback`，以模式與收藏 ID 作為唯一鍵，保存回饋當時的標籤／標題特徵。之後修改來源標籤或將收藏改分到別的模式，不會把過去回饋搬到新模式；新的模式需另外標記。原有最愛、觀看紀錄、網站數據與原始檔案不受影響。升級仍使用既有 `resources-db-upgrade` 備份流程。

在「設定與管理 → 偏好管理」（`/library/preferences/`），可切換 music、NSFW、General，查看各筆回饋、當時的線索與回饋時間，或逐筆取消。每頁顯示最近 50 筆，包含已隱藏、來源失效與改分模式的項目；已移除收藏的回饋仍可清理，但不參與排序。管理分頁不受瀏覽模式與來源篩選影響，也不會搬移回饋。

展開「重設此模式的全部偏好」並勾選確認後，只清除該模式的全部回饋；收藏、最愛、開啟紀錄與其他模式會保留。重設後該模式先依最近加入排序，之後可重新標記。取消與重設均檢查清單版本；若另一頁已更新同一模式，會顯示最新清單並要求重新確認，避免清除尚未檢視的回饋。「符合偏好」排序旁也提供管理入口。

### Eagle 主要庫與手動清理

新電腦第一次啟動時，先在 Eagle 開啟要使用的資源庫。Flowinone 首頁會顯示庫名、路徑和素材總數。確認後按「設為主要庫並開始同步」，Worker 會在背景建立索引，首頁顯示進度。選「稍後設定」會在這個分頁暫時收起提示。同步完成後按「瀏覽 Eagle」可進入對應模式。新庫預設使用 NSFW，可在「來源分類規則」調整。

每次啟動 Worker 時會檢查已確認的主要庫，即使全來源自動偵測關閉也會執行一次。首次建立索引後，Worker 比對上次成功同步的庫識別、版本、資料夾封面與素材總數。偵測到變更或缺少可核對的版本時，會逐頁比對並更新有變動的素材。同步中關閉終端機後，重開時需等舊工作的租約到期（預設最多約 3 分鐘），再驗證上次保存的分頁，通過才會接續。若啟動時 Eagle 離線或開錯庫，Worker 會定期重試。使用期間如需持續偵測變更，可另外開啟全來源自動偵測。

「設定與管理 → 來源與同步 → Eagle 主要資源庫」顯示目前與固定主要庫的名稱、路徑。首次使用先確認後按「將目前資源庫設為主要庫」。設定儲存在主 DB 的 `runtime_state`，不會隨同步改綁；Eagle 若只提供路徑作為識別，搬移或更名資源庫也會暫停同步，需先確認設定。

固定後，開到其他庫或 Eagle 無法連線時，Eagle 項目會從瀏覽、搜尋、最愛、推薦與數量中排除，直接開啟 Eagle 頁面也會受保護；同步與清理暫停，主要庫資料及個人狀態保留。切回主要庫後，下一次查詢即可恢復顯示。已開頁面的舊內容需重新整理。同步工作也會在讀取分頁後及標記刪除前重新確認資源庫。

固定主要庫後，Navigator 收藏裡的 Eagle 素材和 Eagle 管理頁的一般資料夾都可使用「移至 Eagle 垃圾桶」。在單張圖片或單部影片的三點選單中選擇後，先核對縮圖、名稱和受影響的資料夾數。確認後，Flowinone 透過 [Eagle Web API v2](https://developer.eagle.cool/web-api/api/item#update) 將整個素材移至垃圾桶，所有所屬資料夾都會受影響。收到成功回應後會同步 Eagle 索引。若同步失敗，請檢查 Eagle 垃圾桶，再執行「同步變更」。需要復原時，先在 Eagle 還原，再重新同步。

在 Eagle 管理頁可選「移出目前資料夾」。這只會解除目前資料夾的關聯，保留素材和其他資料夾。最後一個關聯移除後，素材仍保留在 Eagle。兩種操作都只處理單張圖片或單部影片，不提供整本圖集或整個資料夾的刪除。同步只更新 Eagle 來源，保留書籤與本機副本。

若只想調整瀏覽結果，選「從 Flowinone 隱藏」即可保留 Eagle 原檔，並可從畫面下方的提示立即復原。

在主要庫刪除的檔案，成功同步後會在 Flowinone 軟刪除並隱藏。要永久移除 DB 殘留，按「預覽 Eagle 殘留資料」完整比對後，再按「確認永久清理」。執行時會重新核對預覽、在 `data/` 外建立 SQLite 備份，才移除多出的 Eagle 來源；無其他來源的項目會連同最愛、觀看紀錄及搜尋索引一併清除，其他來源與 Eagle 原始檔案保留。比對不完整、切庫或預覽已變更時會拒絕清理。使用期間也可按「同步變更」立即檢查新增的 Eagle 檔案。

### 平常使用：Windows 和 macOS 雙擊啟動

完成首次設定後，在專案資料夾雙擊對應的啟動檔。

- Windows 檔案總管用 **[啟動 Flowinone.cmd](啟動%20Flowinone.cmd)**。可在桌面建立捷徑，保留原檔在專案裡。
- macOS Finder 用 **[啟動 Flowinone.command](啟動%20Flowinone.command)**。可在桌面建立 Finder「替身」。

啟動檔會在同一個終端機啟動 Web 和 Worker，檢查 Chrome 書籤是否可讀，確認服務回應後自動打開預設瀏覽器。

**使用期間請保持這個終端機視窗開啟；關閉視窗或按 `Ctrl+C`，Web 和 Worker 會一起停止。** 關閉瀏覽器不會停止服務。重複啟動會提示回到原本的終端機，不會建立第二組服務。

Windows 入口使用目前環境的 `python`。從檔案總管雙擊時，使用檔案總管 PATH 找到的 Python。macOS 快捷入口仍使用 Conda `py3.11`。素材路徑未設定或失效時，前景入口會先開啟資料夾選擇視窗，選好後儲存供下次使用。首次安裝依賴與資料庫升級仍依上方步驟完成。預設關閉 debug/reloader。

若原本用下方手動方式啟動，請先在兩個終端機按 `Ctrl+C`，再改用快捷入口。5894 埠被其他程序佔用時會提示，不會直接殺掉該程序。任何一個服務意外退出時，啟動入口會停止另一個服務並顯示錯誤。

啟動與停止狀態會直接顯示在這個終端機，詳細記錄位於 `.flowinone_local/host/web.log`、`worker.log`。若要從已開啟的終端機執行同一個入口，可執行 `./啟動\ Flowinone.command`。

更新 Python 路由或共用模板後，請重新啟動既有 Web 程序；預設未啟用 reloader，舊程序不會載入新路由。更新後須在實際使用的 `http://127.0.0.1:5894` 點右上角的齒輪，確認總覽、篩選與詳情能正常使用。啟動入口以 `/readyz` 檢查服務和資料庫，頁面與操作流程另以瀏覽器驗證。

### Windows 背景控制台與 SSH

使用 Python 3.11 以上，在專案根目錄執行 `python -m pip install -e .` 更新依賴（含 pywin32、psutil）。先完成資料庫升級及素材路徑設定。專案資料夾可自由命名。從已啟用環境的終端機執行 `.\flow.cmd gui`，或雙擊 [Flowinone 控制台.cmd](Flowinone%20控制台.cmd)。關閉控制台不會停止背景服務。

從 Mac 執行 `ssh -L 127.0.0.1:15894:127.0.0.1:5894 user@host`，登入 Windows 後進入專案資料夾，選好 Python 環境再執行下列指令。在 Mac 用 `http://127.0.0.1:15894` 存取 Windows，保留 `http://127.0.0.1:5894` 給 Mac 本機服務。中斷 SSH 會關閉通道，Windows 背景服務繼續運作。

Windows 的 `flow.cmd stop` 不會關閉 Mac 上的 SSH 轉發。若 Mac 啟動時顯示 5894 已被使用，執行 `lsof -nP -iTCP:5894 -sTCP:LISTEN`。若占用者是舊的 SSH 轉發，請在原 SSH 視窗輸入 `exit` 結束連線，再用上方指令重連。只新增另一條轉發仍會保留舊的監聽埠。

| PowerShell 或 CMD 指令 | 用途 |
|---|---|
| `.\flow.cmd setup` | 建立或重設此帳戶及專案的三個隨需排程。啟動時也會自動建立所需排程 |
| `.\flow.cmd status` | 查看 Web、Worker、排程模式、Eagle 及 API |
| `.\flow.cmd start`、`stop`、`restart` | 管理背景 Web 和 Worker。前景啟動的服務請在原終端按 Ctrl+C |
| `.\flow.cmd eagle start`、`stop`、`restart`、`status` | 管理目前 Windows 帳戶的 Eagle，顯示背景或桌面模式、PID 和 API 連線狀態 |
| `.\flow.cmd all start`、`stop`、`restart` | 先啟動 Eagle，等 API 就緒後啟動 Flowinone。停止時順序相反，也會關閉原本手動開啟的 Eagle |
| `.\flow.cmd logs` | 顯示控制台、Web 和 Worker 近期紀錄 |

排程以帳戶和專案路徑區分。每次啟動會比對目前的 Python 路徑，必要時更新排程。排程使用 Windows 登入環境，SSH 臨時設定的環境變數不會自動帶入。移動專案前，先停止背景程序，再依 `setup` 顯示的名稱前綴從工作排程器移除舊排程。

透過 SSH 登入後執行 `conda activate py3.11` 和 `.\flow.cmd all start`。目前帳戶沒有登入桌面時，控制器自動改用 Windows S4U 排程，在背景啟動 Eagle、Web 與 Worker。可中斷 SSH，重新連線後執行 `.\flow.cmd status`。背景 Eagle 沒有可見視窗，即使稍後登入桌面，控制器仍會管理原來的背景實例。若啟動時已有自己的桌面，Eagle 會在該桌面開啟。若其他帳戶、工作階段或程式占用 41595，控制器會拒絕操作。

先用 `.\flow.cmd all stop` 正常停止。Eagle 可能在關窗後繼續常駐。若顯示「Eagle 仍在執行」，指令會以失敗碼結束，Web 與 Worker 已停止。桌面模式可在系統匣選「關閉 Eagle」。背景模式下，確認匯入、同步及寫入都完成後，可執行 `.\flow.cmd eagle stop --force`。也可用 `.\flow.cmd all stop --force` 或 `.\flow.cmd all restart --force`。**指定 `--force` 會直接終止 Eagle，可能遺失未儲存的資料。** 只想停止 Web 和 Worker 時使用 `.\flow.cmd stop`。

S4U 需要排程權限和批次登入權限，只適用本機檔案，無法使用網路磁碟或加密檔案。請先完成 Eagle 首次設定並選好本機收藏庫，背景模式無法處理互動提示。Web 與 Worker 使用過 S4U 後會沿用此模式，也可用 `.\flow.cmd setup --s4u` 預先指定。停止服務後執行 `.\flow.cmd setup` 可重設為自動選擇。

若 `worker.log` 出現 Chrome 書籤的 `Operation not permitted`，代表背景程序讀取被拒。縮圖 Worker 會保留既有佇列工作、每 60 秒重試書籤讀取，不會因此讓整組服務退出；讀取成功前不會更新書籤掃描時間。

Chrome 書籤仍直接讀取設定路徑的 JSON。啟動時顯示 `Chrome 書籤讀取成功（… 筆）` 即代表當次終端機程序可讀取；若仍被 macOS 拒絕，會顯示實際錯誤，不會自動變更系統權限。

### 開發或其他平台：手動開兩個終端機

終端機 A：Web，負責頁面與 API。

```bash
conda run --no-capture-output -n py3.11 python run.py
```

終端機 B：Worker，負責擷取、縮圖、排程同步與圖片分析。

```bash
conda run --no-capture-output -n py3.11 python -m src.flowinone.workers
```

開 `http://127.0.0.1:5894`，首頁會轉到 Collection 入口。終端機各按 `Ctrl+C` 可停止對應程序。

Web 不會自動啟動 worker。只開 A 可以讀取已有資料，但排隊工作會等 B 啟動才執行。兩個程序需要使用相同資料路徑設定；預設都用 repo 的 `data/`，可透過 `FLOWINONE_DATA_DIR` 覆寫。

Chrome 來源預設讀平台的 Default profile `Bookmarks` 檔；若它不存在，會讀同資料夾的 `AccountBookmarks` JSON，不會使用備份或加密檔。Resources 匯入、Chrome 瀏覽、Catalog 同步與背景偵測共用這個路徑。要固定使用其他 profile 或書籤檔，可在 `config.json` 加入 `"CHROME_BOOKMARK_PATH": "/完整路徑/AccountBookmarks"`，或設定優先於它的 `FLOWINONE_CHROME_BOOKMARK_PATH` 環境變數；修改後重新啟動 Web 與 Worker。若 `Bookmarks` 和 `AccountBookmarks` 都存在，預設保留 `Bookmarks`；可用上述設定指定帳戶書籤。若只要把其他書籤檔匯入 **Resources**，可用 `resources-sync --path`，不會改變 Chrome 來源路徑。Eagle 來源需要 Eagle app 正在執行。此服務只設計給本機 loopback 使用，沒有多使用者認證，請勿透過 LAN／proxy／tunnel 對外開放。

### Chrome guid/id 對應與回填

書籤身分對應採用 Chrome profile、local/account 儲存區和 guid（id 作為備援），保留既有 Catalog／Resources 主鍵。migration 本身不回填資料。下方的已檢閱名單模式只建立核准的 binding；另可明確啟用整個 profile 的 Chrome 同步模式。共用 row 網址分歧、目標網址已有其他 row、切換 profile／儲存區或有擷取任務正在執行時，會記錄衝突，不會拆分或合併。`catalog-sync` 回傳 `identity_matched`、`identity_conflicts`、`identity_excluded`；Resources 匯入回傳 `conflicts` 和 `skipped`。

### Chrome 作為書籤主來源

啟用後，Flowinone 會同步目前設定的整個 Chrome profile，包括新增書籤、網址、標題、資料夾和刪除；原先只限已核准名單的範圍不再適用。Chrome 不會被改寫。停止 Web／Worker 後執行：

```bash
conda run -n py3.11 python -B scripts/chrome_mirror.py enable --compact
```

這會直接升級並套用，不建立備份或回收站。往後重新啟動 Worker，Chrome 變動會經預設 30 秒輪詢及 8 秒 debounce 排入同步；停用「來源自動偵測」時則需手動同步。未設定全來源自動偵測時，mirror 模式只自動監看 Chrome。也可用同一指令的 `sync` 手動套用、`status` 查詢數量及縮圖覆蓋率；`--compact` 會 VACUUM 主 DB 和縮圖 DB，僅在服務已停止時使用。

指定其他 `--database` 時，必須同時指定獨立的 `--cache-database` 與 `--cache-dir`，避免用測試資料清理正式快取。

刪掉一個書籤會移除其 GUID binding 和來源；最後一個書籤消失、且沒有手動匯入、Eagle 等獨立來源時，實際刪除內容 row、收藏、標籤關聯、搜尋資料、相關工作和無人使用的快取檔案。同一書籤產生的 Resources 投影不算獨立來源。共用 row 還有書籤時會保留，若剩下的書籤換網址可沿用原 row；其他網址衝突仍需另行處理。資料夾衍生標籤隨移動更新，使用者標籤保留。

啟用時會將兩個 DB 設為 incremental auto-vacuum。一般書籤異動只更新受影響的索引，刪除留下的 SQLite 空頁可供後續寫入重用。完整維護會回收空頁並嘗試截斷 WAL；其他讀寫程序佔用時會延後空間回收。

`chrome_bookmark_nodes` 保存每個現存 URL 節點，因此它的數量應和 Chrome URL 書籤數一致；資料夾不計入。非 HTTP(S) 項目也保存在這張清單中，但不建立 Resource 或抓縮圖。`bookmark_bindings` 只包含可匯入項目，Catalog／Resources 則可能因重複網址共用 row。這幾種數字不能直接互相比較。衝突項目的清單仍保存 Chrome 目前網址，內容 row 保留最後接受的網址並標示 conflict。

來源讀取失敗、JSON 結構不完整、GUID/id 重複、或來源在同步期間改變時不套用刪除。縮圖清理只刪 Flowinone 自己管理且無引用的檔案，不刪外部原圖。

### 已核准的網址擁有者衝突整併

一般同步仍不合併衝突。針對已逐組檢閱、兩個 Chrome GUID 現在指向同一 canonical URL 的衝突，可明確整併到目標網址既有的 Catalog／Resource row。選擇檔需列明保留與退役的 row ID、兩個 binding／GUID／Chrome id、網址、資料夾、標籤聯集及描述；不能只提供網址清單。先建立唯讀計畫：

```bash
conda run -n py3.11 python -B scripts/bookmark_consolidate.py preview \
  --database /path/to/flowinone.sqlite3 \
  --bookmarks /path/to/Default/AccountBookmarks \
  --selection /path/to/proposed-plan.json --output /path/to/new-consolidation-plan.json
```

核准後先停止 Web／Worker，再以該計畫的 `approval_digest` 明確套用；不升級 schema、不建立備份，也不改寫 Chrome：

```bash
conda run -n py3.11 python -B scripts/bookmark_consolidate.py apply \
  --database /path/to/flowinone.sqlite3 \
  --bookmarks /path/to/Default/AccountBookmarks \
  --plan /path/to/new-consolidation-plan.json --confirm-plan DIGEST \
  --cache-database /path/to/cache.db --cache-dir /path/to/thumbnails \
  --output /path/to/new-consolidation-result.json
```

指令在 `BEGIN IMMEDIATE` 交易內重查計畫；資料、來源或 Chrome 在執行前／期間改變，整批拒絕或回滾。只支援互不重疊、各有一個 Chrome binding 的 row 對，若有個人狀態／瀏覽事件、獨立來源、內容擷取、工作或人工關聯，需另外規劃，不會自行取捨。保留雙方 binding、來源 ID、資料夾與既有網址歷程，追加一次已接受的網址修改；標籤取聯集、資料夾標籤依兩個現存位置重建，不同非空描述保留雙方內容。目標 row 的 Chrome 標題作為主標題，另一來源標題仍保留；若主 GUID 日後被刪，會使用剩下的來源標題。

資料交易提交後重算自動推薦，再依全 DB 與現存 Chrome 網址引用清理縮圖。回報的 `data_committed` 區分資料整併是否已完成；若後續清理失敗，不應重套已提交的 row 整併，可重跑正常 mirror 同步回收快取。仍被任一書籤或其他內容引用的圖片會保留，因此內容 row 減少不一定同時減少縮圖檔案。

### 已檢閱名單回填模式

先用唯讀預檢報告的 `all-bookmarks.json` 作為基準；其中只有 `classification=matched` 的書籤會列入回填。獨立預覽指令不啟動 Flask、不升級資料庫、不排入網路工作，也不寫 Chrome 書籤。它將資料庫和已提交 WAL 讀入記憶體，查詢只發生在記憶體副本：

```bash
conda run -n py3.11 python -B scripts/bookmark_bindings.py preview \
  --database /path/to/flowinone.sqlite3 \
  --bookmarks /path/to/Default/AccountBookmarks \
  --baseline /path/to/all-bookmarks.json \
  --output /path/to/new-preview.json
```

可加 `--expected-count N` 核對自行檢閱的候選數量。檢閱預覽中的 counts、bindings、conflicts 與 approval_digest。正式套用前停止 Web／Worker，避免舊同步程序同時寫入。**只有確認寫入後**才使用以下命令；它會先再次驗證預覽，建立資料庫備份、升級 schema，再於單一寫入交易中回填。來源檔、既有 row、收藏、標籤或來源關聯若已改變，必須重新預覽；修改 JSON 也會使核對失敗。

```bash
conda run -n py3.11 python -B scripts/bookmark_bindings.py apply \
  --database /path/to/flowinone.sqlite3 \
  --bookmarks /path/to/Default/AccountBookmarks \
  --baseline /path/to/all-bookmarks.json \
  --plan /path/to/new-preview.json --confirm-plan DIGEST_FROM_REVIEWED_PREVIEW
```

套用時只新增來源登記、binding 與來源紀錄，將已被取代的舊書籤來源標為歷史；不刪除或重建內容 row，不改內容網址、收藏或標籤。成功後可重新啟動 Web／Worker。重跑先產生新預覽，已綁定的書籤不會再次新增。往後網址變更會更新原 row 並保存歷史；Resources 首次收錄的 original_url 保留，canonical_url 反映目前網址。綁定中的網址不會被背景 metadata 抓取自行改寫，舊待處理工作會在網址更新時取消。

migration 0013 尚未套用時，新版 Web／Worker 仍會遵循既有 schema 檢查；不要在檢閱回填前以啟動程式代替 migration。需要復原已回填的資料時使用套用前備份，migration 不允許直接丟棄已有 binding 的表。

### 第一次開起來沒有素材？

1. 到 `/item_db` 按「同步索引」，把本機檔案寫進 `item_db.db`。
2. 「同步索引」成功後會接著更新 Catalog；若掃描顯示錯誤，先處理錯誤再重試。
3. 重新整理我的收藏，在「篩選 → 來源」先只勾本機來源驗證。

資料流為 **檔案 → 本機索引 → Catalog → 畫面**。在 `/item_db` 按「同步索引」會依序完成掃描與 Catalog 同步；掃描出錯時保留錯誤明細，不發布部分索引。一般 Catalog 同步仍只讀既有索引；CLI 可用 `catalog-sync --source local --refresh-local-index`，API `/api/catalog/sync` 可傳 `refresh_local_index: true`，與自動偵測工作共用先掃描再同步的流程。

macOS 的本機自動偵測監看設定的 external 根目錄。Worker 收到新增、刪除、搬移或修改事件後，等變更穩定才將受影響的檔案或子樹同步到本機索引與 Catalog。事件遺失或根目錄被替換時，才會自動全掃。首次啟用會建立事件基準，既有檔案可用「同步索引」納入。重新啟動可從磁碟保留的事件接續。其他作業系統的本機自動偵測沿用輪詢。

## 測試

每次 push 和 pull request 都會執行[回歸測試](.github/workflows/thumbnail-regression.yml)。[手動回報與測試對照表](docs/regressions.md)列出曾經出錯的操作、對應案例和仍需人工確認的範圍。

使用既有 Conda `py3.11`，測試以臨時資料庫、合成資料與替代來源隔離個人收藏及本機擴充。

```bash
conda run -n py3.11 pytest -q -m "not online and not performance"
node --test tests/browser/*.mjs
```

效能測試獨立執行，會建立較大量的合成資料：

```bash
conda run --no-capture-output -n py3.11 pytest -q -s -m performance
```

僅在需要驗證公開網站縮圖時執行連網測試；結果會受網站及網路影響：

```bash
FLOWINONE_ONLINE_SMOKE=1 conda run -n py3.11 pytest -q -m online
```

以 `pytest -vv tests/<檔名>.py::<案例>` 追查個別行為。`tests/browser/*.mjs` 使用模擬 DOM／fetch，不能取代真實瀏覽器布局檢查；桌面以 1280×900、1440×900 驗證。追碼與操作練習見 [動手接手](docs/hands-on.md)。

## 從結果追原因

開瀏覽器開發工具的 Network，重做一次操作，記下 **request URL、method、HTTP status、response**。頁面錯誤看終端機 A，背景擷取／同步錯誤看終端機 B。

| 現象 | 先看什麼證據 | 往哪裡追／下一步 |
| --- | --- | --- |
| Navigator 沒本機素材 | `/item_db` 是否有該檔案？來源同步有沒有完成？ | 無索引：`item_db.py`；有索引沒卡片：`CatalogSyncService._sync_local()`、scope／filter |
| 新 Resource 在舊連結搜不到 | URL 是否為 `scope=gallery`？目前選了哪些來源？ | 在「篩選 → 來源」加入新增網址或按「全選」 |
| 匯入成功但沒全文／縮圖 | Resource 詳情 jobs 是 pending、running、retry 還是 failed？ | pending 查 worker；failed 查 error、`enrichment.py`／`extractors.py`；縮圖另有 `ThumbnailWorker` |
| 同步按下去收到 202 | response 的 job id，再看 `/api/catalog/sync/jobs/<job_id>` | 202 只代表接受排程；配合 `/api/catalog/sync/status` 查看來源進度 |
| Eagle 卡片消失／同步失敗 | Eagle app 與 local API 是否可用？ | `eagle_integration.py` → `eagle_api/client.py`；Navigator 會略過目前不可用的 Eagle 來源 |
| API 回 400 | JSON 中的 `error`／`details`、欄位名稱與型別 | `web/schemas.py`、`web/api.py`；例如字串 `"false"` 不等於 JSON 的 `false` |
| 表單回 403 | 是否從同一個本機網址開頁面？表單 token 是否存在？ | `web/security.py` 的 Host、Origin、CSRF；重新從頁面提交表單 |
| 頁面正常，按鈕沒反應 | Console error、Network 是否送出 request？ | 對應 `static/js/`；已送出就按 response 查後端 |
| 改了 template 沒看到變化 | 編輯的是哪頁的 template？Web 是否重啟？ | 預設 debug 關閉，重啟 A、重新整理；看 `render_template()` 指定哪個檔案 |
| SQLite schema 版本錯誤 | `flowinone-doctor` 與錯誤訊息 | 用 `resources-db-upgrade` 顯式升級；一般 request 不會自動升級 |
| 重新擷取後沒有新版本 | 文字內容的 hash 是否改變？ | `enrichment.py` → `versions.py`；內容沒變可沒有新文字快照 |

## 程式入口地圖

從畫面相關的 route 開始，只讀當次操作會經過的函式。

| 我想理解／修改 | 閱讀順序 |
| --- | --- |
| 啟動與 route 註冊 | [run.py](run.py) → [app.py](src/flowinone/app.py) → [registration.py](src/flowinone/web/registration.py)；根目錄 [routes.py](routes.py) 只保留舊匯入相容性 |
| Navigator 搜尋／篩選 | [catalog/blueprint.py](src/flowinone/catalog/blueprint.py) 的 `navigator_page()` → [catalog/query.py](src/flowinone/catalog/query.py) 的 `CatalogQuery` → [catalog/browse.py](src/flowinone/catalog/browse.py) 的 `CatalogService.list()` → [browse.html](templates/browse.html) |
| 同步按鈕 | [navigator_sync.js](static/js/navigator_sync.js) → [catalog/api.py](src/flowinone/catalog/api.py) 的 `api_sync()` → [jobs.py](src/flowinone/resource_library/jobs.py) → [worker.py](src/flowinone/resource_library/worker.py) → [catalog/sync.py](src/flowinone/catalog/sync.py) 的 `CatalogSyncService`；Eagle 續傳在 [eagle_sync.py](src/flowinone/catalog/eagle_sync.py) |
| URL 匯入／全文擷取 | [Resource UI／API](src/flowinone/resource_library/blueprint.py)（JSON route 在 [api.py](src/flowinone/resource_library/api.py)）→ [ResourceService](src/flowinone/resource_library/service.py)／[Repository](src/flowinone/resource_library/repository.py) → jobs → [EnrichmentService](src/flowinone/resource_library/enrichment.py)／[Extractors](src/flowinone/resource_library/extractors.py)；提交後由 [projection.py](src/flowinone/resource_library/projection.py) 刷新 Catalog |
| Local／Chrome／Eagle 瀏覽 | [web/](src/flowinone/web/) 的對應 route → [file_handler/](src/file_handler/) 的對應來源函式 → template |
| Worker 為何會跑／不跑 | [workers.py](src/flowinone/workers.py) 的 `WorkerRuntime` → Resource worker、[Thumbnail worker](src/file_handler/thumbnails/worker.py)、[Source watcher](src/flowinone/catalog/watch.py) |
| 樣式與畫面互動 | [templates/](templates/) → [static/css/](static/css/)／[static/js/](static/js/) |

### 資料與維護

資料庫、縮圖與歷史內容的保存位置和備份性質見 [現行架構](docs/architecture.md#3-資料架構權威投影與儲存位置)；同步、升級、重建與 sidecar 指令集中在 [使用手冊](docs/renderer-architecture.md#5-維護指令)。

## License

Distributed under the [MIT License](LICENSE).

## 書籤縮圖與本機擴充

新增 Chrome 書籤由 Thumbnail Worker 每 60 秒檢查並排入持久佇列；批次補圖也使用同一個 Worker、下載器、圖片驗證與快取。Web 與 Worker 需一起啟動。

Chrome 來源頁與「我的收藏」的 Chrome 書籤卡片提供「強制重爬縮圖」，可更新單筆已有或失敗的封面。頁面上方「Chrome 書籤縮圖」可選「這一頁」或「全部 Chrome 書籤」，批次重試失敗、未爬、待重試與只有網站佔位圖的項目；全部範圍只讀目前 Chrome 書籤，不包含已刪除書籤的舊快取。

工具列顯示本輪完成、成功、失敗、排隊與處理中數量，展開結果可看逐筆原因。每筆完成一次嘗試便計入本輪結果；之後的自動重試由背景 Worker 處理。進度與結果在同一瀏覽器保存 24 小時，重整或回到瀏覽頁可接續查看。重爬期間保留原封面；新圖片使用版本網址立即更新，已排隊或正在處理的工作不會重複建立。

```bash
conda run -n py3.11 flask --app run thumbnails-sync --missing
conda run -n py3.11 flask --app run thumbnails-sync --missing --retry-failed --limit 20
```

`--missing` 也包含網站佔位圖。`--retry-failed` 立即重試缺圖項目並保留好封面；`--force` 則連已有封面也更新。已有 Worker 執行時，批次只排隊，由該 Worker 使用相同流程處理；命令的 `processed` 只計算當次執行的工作。

Git 追蹤通用 metadata 解析、佇列、下載邊界、圖片處理與擴充介面。網域特例、個人資料來源與對應測試放在 Git 忽略的 `.flowinone_local/`，預設載入 `.flowinone_local/thumbnail_provider.py`；也可用 `FLOWINONE_LOCAL_THUMBNAIL_PROVIDER` 指定本機檔案。沒有該檔案時仍可解析標準頁面 metadata。

本機擴充可提供以下 hooks（均非必填）：

- `media_url_rules()`：回傳影片／圖片／圖集的本機網址規則，例如 `{"album": (("gallery.example", "/albums/%"),)}`。鍵限 `video`、`image`、`album`；host 精確匹配，path 使用 `%`／`_` 萬用字元，反斜線跳脫下一個字元。只確認過單一作品網址時，可用 `src.flowinone.catalog.media.escape_media_url_path(path_and_query)` 跳脫字面的 `%`、`_` 及反斜線，避免誤收相似網址；fragment 若有也需包含。卡片與 SQL 篩選共用規則，無擴充時只套用內建分類。
- `classify_url(url)`：回傳來源分類，無匹配時回傳 `None`。
- `canonicalize_url(url)`：提供來源專用的穩定網址；遷移既有來源時需維持原有正規化結果，以沿用縮圖 ID。
- `resolve(url, fetch_html)`：回傳 `ProviderResult`，包含候選圖片網址、最小寬度與快取期限。
- `resolve_sources(url, media_id, store)`：回傳本機素材或既有 metadata 的候選 `ProviderResult`；來源路徑與索引只在本機擴充內處理。
- `fetch_image(url, page_url, client)`：選擇本機連線策略；使用傳入的 `client.fetch_bytes(...)`，可指定 `headers` 與 `session_factory`，仍共用每網域限流、逐次 redirect 檢查和 byte 上限。無覆寫時回傳 `None`。

`ProviderResult(provider, image_urls=(), local_paths=(), min_width=80, ttl_days=30)` 是共用資料介面；原有只提供 `provider` 和 `image_urls` 的擴充仍可使用。素材重用或圖片下載失敗後會嘗試下一候選；更新失敗保留既有好封面，並依佇列規則退避重試。

本機擴充由 Web 與 Worker 各自載入並快取，修改規則後需重新啟動兩者。公開測試使用假網域與臨時擴充檔，會隔離開發者本機規則與個人資料。

需要人工確認的混合內容可用 `conda run -n py3.11 python scripts/render_media_review.py input.json output.md` 產生本機 Markdown 清單。輸入為 JSON array，每筆包含 `id`、`title`、`original_url`、`reason` 字串；輸出按來源分組，包含穩定編號、收藏標題、可點開的 HTTP(S) 原站連結、不確定原因及「影片／Album／維持網頁」欄。重複 Catalog ID 去重，有衝突則拒絕產生；工具不連外，也不修改分類或資料庫。個人輸入與清單請保存在 `.flowinone_local/`。

## 從 Navigator 下載 Chrome 書籤

1. 開啟「啟動 Flowinone.command」及 EAGLE 資料處理的「啟動下載器.command」。下載服務固定在本機 `127.0.0.1:8765`，停止時仍可瀏覽書籤。
2. 進入 [Navigator 書籤](http://127.0.0.1:5894/navigator/?source=bookmarks)。圖集和影片可從「⋮ → 下載至 Eagle」直接排入固定主要庫。Flowinone 先核對媒體類型、下載器支援度、目前庫與下載紀錄。已收錄或已有完成紀錄時會略過，排隊中則沿用原任務。預留給獨立資料庫的漫畫來源不提供下載操作。
3. 若要確認目的地或重新下載，從卡片「⋮ → 進階下載…」或「快速預覽 → 下載書籤」選 Eagle 或本機資料夾。畫面列出來源與目的路徑，按「加入下載佇列」才會開始。
4. 同頁多選時，逐張點「⋮ → 加入批次下載」，再點右下方的「批次下載」。預覽完成後，按鈕上的數量只計入可送出的項目。每一筆獨立送入下載器，已送出的工作在關閉視窗後仍會執行。
5. 同一分頁重新開啟相同書籤與儲存位置，可查詢進度、取消或重試。切換資料庫或重啟 Flowinone 後，若提示確認已失效，請先到[下載器](http://127.0.0.1:8765/)的「匯入與下載」查歷史，再按「重新預覽」。此功能不會修改 Chrome 書籤。

Flowinone 後端只接受 Catalog 中可唯一解析的有效書籤，操作權杖留在伺服器。下載器負責來源判斷、去重、任務執行及 Eagle 寫入。只使用 Flowinone 瀏覽時無需安裝下載器套件。

### 共用 Eagle Client

`src/allinone_core` 包含共用的 Eagle Client 與作品識別工具。更新共用程式時，請比對個別模組並保留本專案的設定介面。整個匯入上游歷史會連帶引入其他站點的設定與檔案。

### 本機站點與標籤設定

Web 和 Worker 啟動時讀取專案根目錄下的 `.flowinone_local/providers.json`。沒有設定檔時仍可使用內建 YouTube、一般網址與結構化資料解析。自訂站點、下載路由、作品 ID、來源別名與推薦排除標籤由本機檔案提供。它不會隨 Git 移到另一台電腦，請另行備份。變更後重新啟動兩個程序。

合成範例見 [provider_fixture.json](tests/provider_fixture.json)。同一組站點的 host、key 和別名應一起設定，既有 key 必須保持穩定，才能繼續比對既有索引。影片路徑使用帶有作品 ID 擷取群組的正規表示式。只採用可信的本機設定。

### 書籤上的下載狀態

要手動整理尚未下載到 Eagle 的書籤，在「我的收藏 → 檢視選項 → 篩選 → 收錄狀態」選「尚未收錄至 Eagle」，按「套用篩選」。來源可選「全部來源」或「書籤」。結果包含僅下載至本機的書籤。若兩邊都不想重複下載，選「本機與 Eagle 皆未收錄」。影片頁的「收錄狀態」直接放在「檢視選項」內。

篩選依最近同步的影片與圖集索引比對，包含隱藏或其他模式下的副本。剛手動匯入後請先同步來源，再重新整理清單。缺少可辨識來源網址的作品可能無法配對。

Navigator 會整批比對畫面附近的書籤與目前模式下可見的影片、相簿。卡片上的「✓ Eagle」與「✓ 本機」可直接開啟索引作品，滑鼠停留可查看說明。兩邊都有時優先開啟 Eagle，快速預覽會列出所有相符的副本。排隊、下載進度或失敗時可點狀態查看任務，失敗後能從視窗重試。Music 模式不顯示跨來源作品。網站別名和網址變體由 Core 判斷，同一批送到同一位置的重複作品只排一次。

同頁下載成功但尚無索引連結時會先顯示「下載完成」，一分鐘內自動重查。相符連結依賴 Flowinone 現有的來源同步，未納入索引的本機路徑可在下載器查閱。下載狀態查詢不會替使用者啟用同步或更換主要 Eagle 庫。

### 共用離線人臉分析

`src/allinone_core/vision` 提供 buffalo_l 校驗、CPU 推論、照片分群、代表照選擇與跨相簿配對。相簿和影片共用偵測及特徵擷取。Flowinone 保留取樣、影片追蹤、檢查點、索引和群組 ID。相同作品的網址別名會排除在跨影片獨立證據之外。既有索引不會因升級自動重算。模型檔和人臉向量不隨共用程式發布。
