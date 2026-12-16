# 共用頁型與路由

Flowinone 使用 **6 個正式頁面模板**，共用 Flask/Jinja 的全站骨架 `base_template.html`。

| 頁型 | 入口與內容 | 共用部分 |
| --- | --- | --- |
| `browse.html` | 我的收藏、影片與漫畫／圖集的列表、Collection 結果、本機／Chrome／Eagle 來源瀏覽 | 卡片、網格／瀑布流／連續模式、空與失敗狀態、分批載入 |
| `collection_home.html` | `/home/`、`/home/<mode>/`、`/home/collections/`、`/home/<mode>/collections/` | 首頁推薦集合與完整主題集合目錄 |
| `detail.html` | 本機／Eagle 的一般圖片詳情、`/resources/<id>/`、`/resources/<id>/versions/` | 內容、返回條件、版本差異；Resource 與預覽共用內容片段 |
| `album_detail.html` | `/albums/<item_id>/` | 單本圖集封面、作品資料、相關圖集與閱讀 |
| `video_watch.html` | `/watch/<item_id>/`、`/video/…`、`/EAGLE_video/…` | 跨來源觀看、播放導覽、進度與相關影片 |
| `manage.html` | `/library/`、`/library/sources/`、`/library/items/<id>/`、`/library/media-review/`、`/resources/`、`/item_db`、`/catalog/duplicate-review/`、`/route-guide/` | 管理導覽、來源同步、媒體確認、匯入、索引、操作結果與比對工具 |

主導覽包含首頁、我的收藏、General、Music、影片及漫畫／圖集。齒輪直達淺色的「設定與管理」，預設開啟收藏總覽。管理側欄的「系統設定」提供瀏覽模式與規則，「開發工具」提供頁面測試。

## Navigator 列表與詳情

「我的收藏」、「影片」和「漫畫／圖集」的列表都由 `/navigator/` 渲染 `browse.html`。模板依 `channel` 選擇顯示的工具列與控制項。

| 頂部入口 | 網址 | 列表呈現 |
| --- | --- | --- |
| 我的收藏 | `/navigator/?scope=all` | 混合瀑布流，單列切換全部／圖片／影片／圖集，保留搜尋、來源和模式。1280×900 預設五欄，1440×900 預設六欄 |
| 影片 | `/navigator/?channel=video` | 五欄影片縮圖，頂部搜尋，單列提供未看、最愛、來源、片長與排序 |
| 漫畫／圖集 | `/navigator/?channel=album` | 原比例封面瀑布流，頂部搜尋，單列提供未看、最愛、來源與排序 |

我的收藏與漫畫／圖集共用 `_catalog_quick_explore.html`。有可用選項時，兩者都可從「檢視選項」中的篩選開啟。「原始網站」按目前搜尋、模式與來源範圍列出可用網域。 [共用列表](../templates/browse.html)

單本圖集詳情與閱讀用 `album_detail.html`，內建圖集的「作品資料」預設收合，展開可點擊分類或原始網站等連結。影片使用 `video_watch.html`。已索引的影片卡片進入 `/watch/<item_id>/`，舊本機及 Eagle 網址沿用同一觀看頁。本機／Eagle 的一般圖片詳情與 Resource 內容和版本差異共用 `detail.html`。收藏來源紀錄則是管理頁的一部分，由 `manage.html` 顯示。

Navigator 查 Catalog；來源資料夾直接讀來源。來源離線或缺少資料時，共用頁面顯示狀態與準備入口。Grid／Slide 舊網址轉到共用瀏覽頁；`/navigator/?manage=1` 轉到 `/library/sources/`。

## 媒體瀏覽介面盤點

| 介面 | 現況 | 整併建議 |
| --- | --- | --- |
| 收藏列表與來源瀏覽 | Navigator、Eagle 資料夾及本機資料夾使用同一個 `browse.html`。Navigator 搜尋 Catalog，直接瀏覽則讀來源。Grid／Slide 舊入口已回同一個來源頁。 | 保留可看未索引作品的來源入口，繼續共用卡片與控制項。 |
| 單本 Album | `/albums/…` 與舊 Navigator 圖集閱讀入口在找到同一本時都使用 `album_detail.html`。站外圖集在同一頁型顯示封面與來源。 | 新連結集中到 `/albums/…`，舊入口保留相容。 |
| 單張圖片 | 本機 `/image/…` 和 Eagle `/EAGLE_image/…` 共用縮放、平移和翻頁操作。Navigator 混合列表依原順序跨來源翻頁，返回保留查詢與位置。 | 單張圖片操作已統一。 |
| Album 圖片視窗 | 圖集內的燈箱有自己的翻頁、頁碼進度和關閉後回縮圖。 | 和單張圖片頁共用手勢、快捷鍵與載入狀態，保留原本的圖集導覽。 |
| 影片觀看 | Catalog 和舊來源網址共用雙欄觀看頁，右側顯示播放清單，播放器下方為四欄「接著看」。 | 以 `/watch/…` 作為新入口，來源網址維持相容。 |
| Navigator 快速預覽 | 列表內的預覽視窗可檢查內容和分類，並保留列表位置。 | 保留快速預覽，需要完整播放或閱讀時導向共用觀看頁。 |
| Resource 詳情與版本 | 保留文章、來源資訊或版本比較，也可從影片觀看頁進入收藏詳情。 | 保留資料閱讀與管理入口。已確認的影片由觀看頁負責播放。 |

## 版型與檢視模式

6 個正式頁面模板共用一套導覽。

| 層級 | 選擇方式 | 現有值 | 影響 |
| --- | --- | --- | --- |
| 頁面模板 | 路由與頁面情境 | browse、collection_home、detail、album_detail、video_watch、manage | 頁面結構與操作 |
| Navigator 專區 | `channel` | 無、video、album | 固定專區內容類型，套用對應列表控制項 |
| 瀏覽資料入口 | `browse.kind` | catalog、source | Catalog 搜尋或直接瀏覽原來源 |
| 舊網址 | `ui` | baseline、workbench | 相容舊連結，不改變版面 |
| gallery 檢視 | `view` | grid、masonry、list | 網格按列排列、瀑布流依卡片高度排列，選 1 欄時逐項閱讀 |
| 縮圖比例 | `shape` | auto、landscape、portrait、square | 媒體呈現，不改查詢結果 |
| 每列項目數 | 「每列」按鈕 | 依列表提供自動及手動欄數 | 1 欄進入連續閱讀，依列表記住密度 |
| 媒體篩選 | `media`（Navigator） | 全部、video、image、album、page | SQL 分頁前篩選內容 |

`view=reader/continuous/knowledge/single/linear` 都歸入 list；不是額外模板。`ui=curator` 已退役，回到 baseline。`scope=gallery` 只是 Navigator 的舊來源範圍入口，不是另一個 gallery 頁型。

`gallery-page` 是歷史共用 CSS 類別，browse、detail、manage 都可能帶有它；判斷真正 gallery 應看 `.browse-page`／`data-page-family="browse"`。只有 Catalog 瀏覽額外帶 `.navigator-page`。

## 共用瀏覽模板的路由

`browse.html` 由 13 個路由樣式使用，其中 1 個是 Catalog 的 `/navigator/`，12 個是原來源瀏覽。以下把 Navigator 的三個主導覽入口分開列出。

| 入口 | Route | 資料入口 |
| --- | --- | --- |
| 我的收藏／跨來源搜尋 | `/navigator/?scope=all` | Catalog，涵蓋 Local、Eagle、Chrome、Resource |
| 影片列表 | `/navigator/?channel=video` | Catalog，限影片 |
| 漫畫／圖集列表 | `/navigator/?channel=album` | Catalog，限圖集 |
| 本機資料夾總覽 | `/folders/` | 原來源 |
| 本機資料夾內容 | `/both/<path:folder_path>/` | 原來源 |
| Chrome 書籤資料夾 | `/chrome/<path:folder_path>/` | 原來源 |
| Chrome YouTube 書籤 | `/chrome_youtube/` | 原來源 |
| Eagle 資料夾總覽 | `/EAGLE_folders/` | 原來源 |
| Eagle 資料夾內容 | `/EAGLE_folder/<eagle_folder_id>/` | 原來源 |
| Eagle 標籤總覽 | `/EAGLE_tags/` | 原來源 |
| Eagle 標籤內容 | `/EAGLE_tag/<target_tag>/` | 原來源 |
| Eagle 智慧資料夾總覽 | `/EAGLE_smart_folders/` | 原來源 |
| Eagle 智慧資料夾內容 | `/EAGLE_smart_folder/<smart_folder_id>/` | 原來源 |
| Eagle 串流 | `/EAGLE_stream/` | 原來源，按批次顯示 |
| Eagle 搜尋 | `/search?query=...` | 原來源 |

`/` 轉到 Collection 首頁。`/collections/<collection_key>/` 和 `/navigator/views/<id>/` 轉到 Navigator，`/chrome/`、`/grid/<path>/` 和 `/slide/<path>/` 轉到原來源瀏覽。Resource 的跨來源瀏覽在 Navigator，`/resources/` 是管理與匯入頁。

Catalog 與原來源瀏覽的差異：前者提供全庫搜尋、儲存條件、來源組合、預覽與書籤封存；後者保留來源階層，其「搜尋這批項目」與名稱排序只處理目前已載入的卡片。所有頁面共用左欄，依選取來源顯示書籤、Eagle、本機資料夾，左欄入口連到 Navigator 的對應集合。原來源頁頂部的全域搜尋也導向 Navigator。

來源頁的已索引內容現在共用 Catalog 可見性判斷，管理頁隱藏的項目、已失效的來源或已封存的 Chrome 書籤不會在來源清單重新出現；同一收藏的其他來源仍各自依規則顯示。來源 loader 保留 Chrome focus、Eagle 智慧資料夾／串流及即時資料，原有網址、批次分頁、網格／連續模式與詳情返回連結維持可用。來源批次被過濾成空頁時仍保留下一批入口，避免略過後面尚未載入的內容。

## 側欄與內容寬度

共用導覽列高 56px。[側欄](workbench.md)固定時從可用寬度扣除側欄寬度，浮動或收合時不佔版面。預設寬度下，1280／1440 的混合收藏及漫畫列表由五／六欄調整為四／五欄，影片列表由五欄調整為四／五欄。管理內容最大寬度 1440px。

## HTML 模板與主要元件

| 分組 | 檔案（位於 `templates/`） |
| --- | --- |
| 全站骨架 | `base_template.html`、`_navbar.html`、`_current_context.html` |
| 正式頁面 | `browse.html`、`collection_home.html`、`detail.html`、`album_detail.html`、`video_watch.html`、`manage.html` |
| 共用／設定元件 | `components/_page_header.html`、`_sidebar.html`、`_management_nav.html`、`_browse_sources.html` |
| Gallery 共用元件 | `components/_item_card.html`、`_gallery_names.html`、`_gallery_columns.html`、`_workbench_sidebar.html`、`_thumbnail_tools.html`、`_metadata_panel.html` |
| Navigator 元件 | `components/_catalog_filters.html`、`_catalog_quick_nav.html`、`_catalog_quick_explore.html`、`_video_browse_controls.html`、`_catalog_sort.html`、`_catalog_topics.html`、`_catalog_context.html`、`_catalog_extras.html`、`_catalog_result_options.html`、`_source_health.html` |
| 詳情與閱讀元件 | `components/_detail_content.html`、`_media_reading.html`、`_detail_resource_tools.html`、`_version_comparison.html` |
| 管理元件 | `components/_source_management.html`、`_resource_management.html`、`_local_index.html`、`_duplicate_comparison.html`、`_route_guide.html` |
| 開發測試頁 | `test_arg.html`，只有啟用 `FLOWINONE_DEV_TOOLS` 才提供 `/debug/` |

元件列的檔案都位於 `components/`。`_catalog_extras.html` 提供項目預覽、快速開啟、相似圖片與儲存條件對話框。一般圖片及影片詳情使用 `_media_reading.html`，Resource 與項目預覽共用 `_detail_content.html`。

## CSS 與 JavaScript 維護地圖

以下列出頁面骨架、瀏覽與詳情常用的 CSS 和 JavaScript。

| 功能 | CSS（位於 `static/css/`） |
| --- | --- |
| 全站基礎、導覽、共用視覺 | `main_styles.css`、`nav_styles.css`、`flowinone_os.css` |
| 頁型共用規則 | `ui_pages.css` |
| 全站側欄、導覽列與淺色管理頁 | `shell.css` |
| Gallery 基礎、緊密配置與媒體比例 | `gallery.css`、`catalog_compact.css`、`gallery_media.css` |
| 收藏範圍與資料夾樹 | `workbench.css` |
| Resource、媒體詳情、返回條件 | `resource_library.css`、`detail_reading.css`、`current_context.css` |
| 首頁、圖集詳情、影片專區 | `home_discovery.css`、`album_detail.css`、`video_browse.css` |
| 重複圖片比較 | `duplicate_review.css` |

`base_template.html` 依序載入 `main_styles → nav_styles → flowinone_os → 各頁 custom_style → ui_pages → catalog_compact → gallery_media → reading_progress → workbench → browse_modes → classification_filters → catalog_surface → 各頁 surface_style → shell`。同一元素可能同時符合多層規則，須合併考慮 selector specificity 與載入順序。

| 功能 | JavaScript（位於 `static/js/`） |
| --- | --- |
| 側欄、舊連結、選單、來源偏好 | `shell_state.js`、`shell.js`、`legacy_urls.js`、`compact_menus.js`、`browse_sources.js` |
| Gallery 檢視、已載入卡片搜尋排序、比例、密度、縮圖與媒體 | `navigator_view.js`、`browse_controls.js`、`browse_presentation.js`、`browse_thumbnails.js`、`gallery_media.js`、`gallery_columns.js` |
| Gallery 工作台資料夾展開、搜尋、本機按需載入 | `workbench_sidebar.js` |
| Navigator 搜尋條件、快速探索、預覽、快捷命令、工作台 | `navigator_controls.js`、`catalog_quick_explore.js`、`navigator_detail.js`、`navigator_commands.js`、`workbench.js` |
| 同步、偵測、相似圖片、Eagle 庫與重複比較 | `navigator_sync.js`、`navigator_watch.js`、`navigator_similarity.js`、`eagle_library.js`、`duplicate_review.js` |
| 詳情返回位置與條件 | `current_context.js` |

後端 UI 整合位於 `src/flowinone/web/ui.py`：`render_catalog_browse()`、`render_source_browse()` 都輸出 `browse.html`，資料契約不同。`ui_variants.py` 處理舊連結參數，`route_guide.py` 登錄頁面測試入口。

## 盤點發現與處理狀態

- `gallery-page`、`navigator_view.js` 等命名包含歷史沿用；閱讀程式時應以頁型、`browse.kind` 與當前 data 屬性判斷用途。

## 路由導覽與維護

`/route-guide/` 按頁型列出 route、模板與可用範例。動態連結使用現有 Resource、本機檔案與 Eagle 索引，不產生虛構 ID；維護 POST 導回原操作頁提交表單。

新增頁面時，維持頁型與元件分工，並同步更新測試導覽。媒體呈現與返回狀態見 [網格與連續模式](gallery-reading.md)。

自動測試涵蓋頁型歸屬、舊轉址、版本差異、重複群組操作與返回條件。執行方式見 [README 測試](../README.md#測試)。
