# 手動回報與 CI 回歸測試

收到新的手動測試回報時，在修復的同一批變更新增或擴充測試，並更新下表。先重做出錯的操作，再檢查使用者看得到的結果。已有測試能重現時就沿用，避免同一個流程跑兩次。

[GitHub Actions](../.github/workflows/thumbnail-regression.yml) 在 push 和 pull request 自動收集 `tests/test_*.py` 與 `tests/browser/*.mjs`。Linux 的兩組 pytest 以 `-k desktop` 和 `-k "not desktop"` 互補，兩組都安裝 Chrome 與 FFmpeg。桌面操作使用滑鼠和鍵盤，視窗為 1280×900、1440×900。macOS 和 Windows 另跑原生路徑與平台相關案例。

## Eagle 搜尋、推薦與站內連結

- [搜尋結果與閱讀器](../tests/test_eagle_navigation.py) 的 `test_eagle_search_destinations` 從來源搜尋、動態牆、收藏關鍵字、標籤與影片頻道點開結果。合成影片分別省略 `ext` 或提供 `.MP4`，測試會檢查閱讀器類型及原始媒體回應。
- `test_eagle_navigation_desktop` 在兩種桌面尺寸從含斜線、中文、井號、加號和百分號的標籤及收藏搜尋開啟影片和圖片。確認瀏覽器能解碼、返回時保留查詢、非同步還原不會搶走下一張卡片的鍵盤焦點，並檢查 HTTP 與 JavaScript 錯誤。
- `test_follow_internal_links` 逐一請求各模式首頁、目錄、搜尋、閱讀器、相關推薦與導覽頁產生的站內連結，跟隨重新導向並檢查最終狀態。導覽頁只取可測試的 GET 連結。[導覽測試](../tests/test_route_guide.py) 另驗證本機圖片與續看範例可實際開啟，Eagle 離線時會改連到準備資料的頁面。

CI 使用隔離的模擬 Eagle API 和臨時媒體，無法驗證私人素材庫的檔案是否仍在原處。若曾遇到分類錯誤，在原素材庫重新同步後，以檔名搜尋該影片，確認可從影片頻道播放並返回原結果。

## 圖集圖片選單與 Eagle 跨頁導覽

以下案例使用合成 Eagle 資料，在 1280×900 和 1440×900 以滑鼠及鍵盤操作。push 和 pull request 的 Linux 工作流程分別收集下列測試。

| CI | 測試 | 驗證內容 |
| --- | --- | --- |
| core | [test_album_cover_menu_preserves_reading_position](../tests/test_album_covers.py) | 網格與連續閱讀的圖片選單常駐。開啟大圖、翻頁、指定封面後，核對目前頁碼、列表縮圖、Esc 關閉順序與恢復自動封面。 |
| desktop | [test_single_page_reader_saves_loaded_pages_and_returns_to_appended_cover](../tests/test_reading_desktop.py) | 直式圖片的選單位於圖片內。指定封面後進度不變，重整仍顯示「目前封面」，換頁後可選另一張。 |
| desktop | [test_eagle_management_desktop](../tests/test_reading_desktop.py) | 隱藏名稱時仍能從根目錄與子資料夾卡片開啟對應圖集。從頁首進入後保留分頁，返回卡片時保留位置，空資料夾無入口。 |
| core | [test_eagle_folder_paths_always_open_source_folders](../tests/test_eagle_albums.py) | Eagle 影片與播放頁可互相切換。兩個同名資料夾的路徑各自通往來源，只有對應圖集的路徑提供圖集入口，返回時回到該影片。 |

## Eagle 每日探索

收藏沒有新增時，開啟入口仍應每日輪替。[桌面測試](../tests/test_home_discovery_desktop.py) 的 `test_daily_eagle_desktop` 和 `test_home_layouts_persist_and_follow_sources` 使用合成 Eagle 資料，於 1280×900、1440×900 驗證每日探索預設值、重整、換一批及首頁主題輪替。[排序與快取測試](../tests/test_daily_discovery.py) 固定日期，驗證跨日、主題及人物數量失衡、置頂與重疊集合、游標及閱讀順序。push 與 pull request 分別由 desktop 和 core 收集。

## 收藏工具與設定管理

[桌面操作測試](../tests/test_catalog_sort.py) 的 `test_desktop_catalog_workspace` 在 1280×900 與 1440×900 從收藏列表操作來源選項、欄數、恢復預設、儲存與重開常用條件。確認檢視寬度不超過 300px、沒有橫向捲動、篩選位置不變，原結果容器仍在同一份文件。從卡片選單開啟分類側欄，輸入個人標籤、儲存並重新開啟確認。從即時篩選結果建立智慧集合，核對預覽筆數與儲存結果。從齒輪搜尋四組管理功能，進入偏好管理後返回，確認原頁保留。

[導覽列測試](../tests/test_navigation_settings.py) 在管理視窗內新增入口、拖曳、還原預設並驗證原頁連結同步。[圖集與來源測試](../tests/test_reading_desktop.py) 使用模擬 Eagle 資料檢查管理工具可開啟。[集合測試](../tests/test_collection_home.py) 檢查搜尋後緊接著排序仍保留搜尋條件、追加批次及閱讀返回位置。[混合媒體測試](../tests/test_media_browse.py) 檢查切換來源後立即搜尋，接著切換媒體分頁仍只顯示所選來源。[常用條件測試](../tests/browser/test_navigator_commands.mjs) 確認儲存時保留原網址與檢視，分享連結指向已儲存的條件。以上測試由 push 和 pull request 的 pytest 與 Node 工作流程收集。

## 收藏篩選面板

[桌面分類測試](../tests/test_classification_ui.py) 的 `test_country_multiselect_desktop_inventory_and_navigator` 從工具列直接開啟篩選，檢查面板寬度不超過 420px、沒有水平捲動，展開更多條件並捲動後底列仍在原位。兩種桌面尺寸都會多選國家、切換規則、清空國家、輸入標籤、勾選最愛和清除篩選，驗證結果自動更新、面板保持開啟、焦點還原和 Esc 關閉。[書籤測試](../tests/test_bookmark_media.py) 模擬請求失敗、重試和連續切換收錄狀態，驗證使用背景請求、原面板節點和座標不變，失敗時保留原清單。[集合測試](../tests/test_collection_home.py) 將結果篩到空白再清除，確認仍能載入下一批並開啟預覽。[圖集測試](../tests/test_quick_explore.py) 驗證進階分類即時生效。

## 書籤收錄狀態

[書籤測試](../tests/test_bookmark_media.py) 的 `test_desktop_copy_status` 在兩種桌面尺寸套用、切換、清除收錄狀態，並驗證影片頁的本機副本。`test_copy_status_before_pagination` 驗證五個選項的總數與逐頁結果，`test_copy_status_saved_search_tracks_eagle_sync` 驗證模擬 Eagle 索引更新後，已儲存的待收錄清單會排除新副本。實機可用保留原始網址的影片手動匯入 Eagle，同步後重新整理待收錄清單。CI 使用合成索引，未連線到真實 Eagle 庫。

## 下載進度與批次清單

[書籤下載測試](../tests/test_bookmark_media.py) 的 `test_desktop_bookmark_download_queue` 在兩種桌面尺寸從三點選單加入批次，切到首頁移除單筆並預覽，返回搜尋頁確認剩餘數量。送出後從全站下載管理取消一筆、查歷史、重試並點擊面板外關閉。`test_download_center_tracks_visible_receipts_once` 驗證網址經正規化後可追蹤、跨模式和失效來源不可見，成功後只排一次索引同步。

下載器專案的 downloads 工作流程用暫存資料庫、模擬 Eagle 和合成檔案驗證佇列升級、同站限制、閒置重試、隱藏歷史、重複圖片及兩種桌面尺寸。實機仍需在測試庫以不同網址匯入相同圖片，確認兩個資料夾共用項目，原網址和標籤保留，且 Flowinone 在同步後顯示已收錄。這需要真正的 Eagle 去重行為與索引服務，CI 不連線到使用者資料庫。

## Eagle 五星回填與手動移出最愛

Linux core 的 [圖集測試](../tests/test_eagle_albums.py) 驗證既有五星圖片、影片回填，保留瀏覽次數，排除圖集及低星項目，並確認手動取消後降星、重新評五星與完整重掃都不會加回。[同步測試](../tests/test_eagle_catalog_sync.py) 涵蓋同步中斷後續傳與影片原站失效。Linux desktop 的 `test_five_star_image_removal_desktop` 在兩種桌面尺寸從最愛列表移除五星圖片，同步並重新載入後確認圖片不再出現。測試使用模擬 Eagle 來源。

## Chrome 書籤依資料夾或網域歸入 NSFW

Linux core 的 [test_bookmark_domain_or_folder_tracks_rules_and_active_origins](../tests/test_browse_modes.py) 以合成網址驗證清單增刪、未索引書籤、完整主機名稱、重複來源與失效來源，並檢查 General 和 NSFW 詳情 API。[test_existing_bookmarks_reclassified_by_domain_on_upgrade](../tests/test_mode_migration.py) 從 0048 升級既有書籤，驗證資料夾與網域各自命中，以及兩者皆未命中與來源失效時的結果。

## 本機檔案一律歸入 NSFW

Linux core 的 [瀏覽模式測試](../tests/test_browse_modes.py) 驗證單筆 General 指定、未索引記錄與來源失效。[升級測試](../tests/test_mode_migration.py) 檢查既有本機項目的回填範圍。[本機刷新測試](../tests/test_local_source_refresh.py) 從網頁、CLI 與 API 匯入新圖片並在 NSFW 搜尋。Linux desktop 在兩種視窗尺寸檢查分流後的搜尋結果。[本機資料夾連結測試](../tests/test_cover_thumbnails.py) 逐一開啟名稱含 # 的資料夾、圖片及影片，確認 NSFW 模式能沿用。

## 圖集瀏覽頁缺少原站連結

Linux desktop 的 [test_large_album_original_link_loads_after_gallery](../tests/test_reading_desktop.py) 在兩種桌面尺寸點擊 Eagle 圖集卡片的「開啟原站」，確認新分頁網址、更多選單的原站與複製結果、隱藏名稱時的封面連結、缺少連結的提示、延後載入的詳情頁和單頁閱讀工具列。Linux core 的 [test_album_photo_pages_require_one_work](../tests/test_eagle_albums.py) 檢查同一作品的照片頁能合併，跨網站、作品或帶不同查詢參數時維持無連結。[test_album_detail_metadata_recommendations_and_resume_keep_scope](../tests/test_quick_explore.py) 比對網頁圖集卡片與詳情頁的網址。測試使用合成資料與攔截的站外回應。實站可能需要登入或更改路徑，需在有權限的瀏覽器點開推導連結確認作品內容。

## General 與 NSFW 改名相容性

Linux core 的 [升降版測試](../tests/test_mode_migration.py) 使用含自訂資料的 0046 暫存資料庫，檢查升級、降版、再次升級後的集合關聯、分類、偏好、搜尋與續逛資料。[導覽升級測試](../tests/test_navigation_settings.py) 從 0045 驗證最愛與播放位置。兩組都使用合成資料。

[瀏覽模式測試](../tests/test_browse_modes.py) 的 `test_legacy_browse_links_keep_filters_and_membership` 檢查舊網址轉向、篩選及作品集合。desktop 的 `test_mode_desktop_selection_reload_sources_search_and_recommendations` 以 1280×900、1440×900 開啟舊首頁，檢查新網址、名稱、集合、搜尋、推薦和跨分頁切換。Node 的 [網址測試](../tests/browser/test_legacy_urls.mjs) 驗證新舊路徑都保留介面偏好。

## Eagle 啟用監看前更換圖集封面

主要庫已固定時，首次監看曾把尚未同步的新封面當成基準，無版本號的資源庫也會漏掉變更。Linux core 在 [test_album_covers.py](../tests/test_album_covers.py) 執行 `test_eagle_watcher_updates_the_automatic_cover_without_a_library_version`，驗證開啟監看後更新封面、保留手動封面、改回舊封面與移除封面。`test_first_cover_observation_uses_completed_sync` 另驗證封面沒變時不排程、監看前的變更會排程、沿用已排程的啟動同步，以及等待期間已同步完成時不重複排程。

CI 使用合成 Eagle 回應。實機確認時，先同步主要庫並關閉來源監看，在 Eagle 更換資料夾封面後啟用監看，等待輪詢及同步完成，確認圖集封面更新、工作佇列沒有重複同步。若曾手動指定封面，清除手動設定後才會看到新自動封面。

## 大型 Eagle 資源庫開啟圖集緩慢

透過 SSH 使用 Windows 上的 Flowinone 時，開啟一本圖集曾等待約 8 秒。Linux performance 工作執行 [test_open_album_in_large_library](../tests/test_album_performance.py)，用同一本 100 張圖片、1 部影片的圖集，加入 5 萬筆無關資料前後比較圖片集合與 SQLite 指令量。測試另開啟圖集六次，檢查 HTML、成員及來源查詢範圍，避免重查 ID、列舉所有資料夾、統計書籤或同步推斷作品網址。用 `conda run -n py3.11 python -m pytest -qs tests/test_album_performance.py` 可查看首次與後五次回應時間。CI 以查詢工作量判定，避免主機速度影響結果。

Linux desktop 工作執行 [test_large_album_original_link_loads_after_gallery](../tests/test_reading_desktop.py)，在 1280×900 和 1440×900 暫停原站 API，確認縮圖先顯示，放行後連結指向正確作品。[test_eagle_albums.py](../tests/test_eagle_albums.py) 另驗證圖集網格的圖片和影片、逐頁順序、重新同步及來源限制。

CI 無法重現個人資料庫、背景同步與 SSH 通道。實機複測時，在同一 Windows 主機、相同資料快照和同步狀態下分別啟動前後版本。透過同一 SSH 通道開啟同一本圖集，在瀏覽器網路面板分別記錄首次與後五次 HTML 等待時間、原站 API 時間及縮圖可操作時間，另測連續切換不同圖集。

## Windows 控制台與 SSH

Windows 停止後 Mac 本機啟動仍提示 5894 被占用。macOS 與 Windows CI 的 `tests/test_host_launcher.py::test_occupied_port_leaves_other_services_alone` 模擬本機埠已占用，確認不啟動第二組服務，Mac 顯示 lsof 與 SSH 轉發提示。實機需兩台電腦與 SSH 登入權限。讓 Mac 轉發本機 5894 至 Windows 5894，執行遠端 `flow.cmd stop` 後保持 SSH 連線，在 Mac 啟動本機服務並確認提示。用 `lsof -nP -iTCP:5894 -sTCP:LISTEN` 確認 ssh 仍在監聽，結束原轉發並改用本機 15894 重連，確認本機服務可在 5894 啟動。

SSH 的 Windows PowerShell 若只找到 `conda.bat`，執行 `conda activate py3.11` 可能回傳成功，原視窗卻仍使用其他 Python。Windows CI 的 [test_powershell_activation_without_profile](../tests/test_windows_control.py) 在沒有個人設定檔的 PowerShell 載入 Conda hook，重新啟用環境，檢查 `CONDA_PREFIX`、Python 路徑及 `win32com.client`。CI 無法驗證個人 SSH 登入設定。實機可執行 `conda init powershell` 後重新登入，在新視窗用 `Get-Command conda` 確認已載入 `Invoke-Conda`，再執行 `conda activate py3.11` 和 `python --version`。

SSH 連線後執行 `flow.cmd all start` 時找不到 `win32com`。Windows CI 的 [test_all_start_uses_active_conda_when_path_is_shadowed](../tests/test_windows_control.py) 模擬 PATH 優先找到其他 Python，驗證啟動器使用已啟用的 Conda 環境，載入實際控制模組並依序呼叫模擬的 Eagle 和 Flowinone。實機需在原 SSH 視窗用 `cmd /d /c "set CONDA_PREFIX & where python"` 確認環境，CI 無法重現個人登入設定。

Windows CI 執行 `tests/test_windows_control.py`，涵蓋不同目錄名稱與目前 Python、排程啟停順序、停止請求隔離、Eagle API 就緒與重複啟動、跨帳戶及工作階段拒絕操作、縮到系統匣、原生控制台狀態與按鈕事件。表單測試使用模擬後端，檢查視窗能放進 1280×900、1440×900。`tests/test_host_launcher.py` 另驗證 Windows Job Object 清理。

以下測試需要登入中的 Windows 桌面或實體裝置，CI 無法提供相同的互動式帳戶。

1. 執行 `python scripts/check_windows_control.py`。它會在臨時目錄建立獨立排程和測試 HTTP 服務，驗證重複啟動、重新啟動、停止，結束時清掉測試排程。
2. 在兩種桌面尺寸以滑鼠和鍵盤操作控制台。在測試帳戶和空白 Eagle 庫執行 `all start`，確認 API、Web、Worker 就緒。關閉控制台、中斷 SSH、重新連線，確認狀態仍正常。執行 `all stop`，若 Eagle 留在系統匣，應回報失敗並保留程序。依提示從系統匣選「關閉 Eagle」，再用 `status` 確認兩者已停止。實際系統匣選單與確認視窗需要安裝 Eagle 的互動桌面。

   Windows CI 的 `tests/test_windows_control.py::test_tray_process_is_not_reported_as_stopped` 模擬可見視窗關閉後程序仍在及原本已隱藏兩種情況。執行 `all stop` 後，應顯示 Flowinone 已停止與 Eagle 的退出指引，避免只顯示「close 排程失敗 (1)」。

3. 切換到第二個 Windows 帳戶並保留原桌面登入，確認只操作原帳戶的 Eagle。若第二個帳戶占用 41595，應拒絕操作。共用原帳戶時，確認 Eagle 視窗在該桌面可見。
4. SSH 執行 `all start` 曾因找不到本人桌面而失敗。Windows push 和 pull request 工作流程執行 [test_windows_control.py](../tests/test_windows_control.py) 的 `test_ssh_all_without_own_desktop`，模擬無桌面與只有其他帳戶桌面，驗證啟動、狀態及重複啟動。`test_rebind_interactive_task_when_ssh_needs_s4u` 驗證舊排程切換登入模式。`test_background_stop_after_reconnect`、`test_background_supervisor_closes_hidden_eagle`、`test_force_restart_only_own_background_tree` 驗證停止訊號、隱藏視窗、常駐回報與強制重啟的程序歸屬。

   CI 沒有已設定的 Eagle 和 SSH 帳戶。實機使用允許批次登入的測試帳戶、空白本機 Eagle 庫和隔離資料庫。重開機後不登入該帳戶的桌面，從 SSH 執行 `all start`，中斷後重連，以 `status` 確認相同 Eagle PID、API、Web、Worker 均正常。重複啟動不得新增實例。執行 `all stop`，若 Eagle 常駐應回傳非零並保留程序。僅在測試庫閒置時驗證 `all restart --force` 和 `all stop --force`，確認 41595 和 5894 均釋放。另測只有其他帳戶登入桌面的情況。

## 發布前隱私檢查

Linux core 工作在 push 與 pull request 取得完整歷史，執行 `conda run -n py3.11 python scripts/check_privacy.py`。本機提交後、推送前可先執行相同指令。掃描範圍為 HEAD 可達的提交與檔案，包含先前提交後刪除的版本，排除未提交檔案及其他本機分支。CI 在資料已傳送到 GitHub 後才執行。

[隱私回歸測試](../tests/test_publication_privacy.py) 在隔離倉庫提交合成的私人設定、改名的資料庫、個人路徑及資源庫分類敘述，還原後仍須攔截，日誌只列物件 ID 和原因。可用 `git log --all --find-object=<物件ID> --oneline` 在本機定位檔案版本。規則只能辨識特定路徑和文字格式，公開前仍需人工檢查文件、壓縮檔與截圖。

## 過去的回報

同一原因的多次回報合併為一列。表內檔名均相對於 [tests](../tests/)，連結和檔案使用合成資料。

| 先前遇到的問題 | 回歸檢查 | 測試檔 |
| --- | --- | --- |
| Windows 雙擊啟動後只有書籤，Eagle 可連線但沒有索引。 | Linux desktop 用兩種桌面尺寸從首頁確認模擬庫，檢查排隊、同步完成、圖集與圖片、影片。Windows、macOS 和 Linux 測試首次排程、切庫、斷線、重啟去重及中斷後接續。實機需在 Eagle 開啟預期的庫，核對首頁名稱與路徑後確認，完成後點「瀏覽 Eagle」抽查內容。CI 沒有使用者的 Eagle 應用程式與私人素材。 | [test_eagle_startup.py](../tests/test_eagle_startup.py)、[test_host_launcher.py](../tests/test_host_launcher.py) |
| Windows 執行 macOS 與 Linux 的 Chrome 書籤案例時，回傳路徑混用兩種分隔符號。 | Windows 與 Linux core 模擬三種系統的設定檔目錄，逐字比對帳戶書籤、本機書籤優先與僅有備份時的路徑。 | [test_chrome_bookmark_path.py](../tests/test_chrome_bookmark_path.py) |
| 同系列候選按 Enter 搜尋時，測試偶爾讀到上一頁的「星海」。 | Linux desktop 在兩種桌面尺寸用鍵盤搜尋 Field Notes，等待網址帶入查詢，確認保留介面模式、只顯示符合的系列，再清除搜尋並確認「星海」恢復。 | [test_series_preview.py](../tests/test_series_preview.py) 的 test_series_preview_desktop |
| 我的收藏切換資訊清單後，圖片與影音縮圖大小不一 | 在兩種桌面尺寸點選資訊清單，確認網頁、圖片、影片與圖集每列一筆，縮圖均為 112×68，標題在右側，原始媒體不載入。 | [test_shell_desktop.py](../tests/test_shell_desktop.py) 的 `test_mixed_info_list_has_uniform_thumbnail_rows` |
| 我的收藏切到單欄時，沒有縮圖的書籤只剩網域，標題消失。 | 兩種桌面尺寸點選單欄，驗證標題、原站、最愛、操作選單和資訊清單切換。另驗證單筆、批次重複與錯誤行、TXT、HTML 與合成 Chrome 書籤。 | [test_shell_desktop.py](../tests/test_shell_desktop.py) 的 bookmark_list 與 quick_add |
| 影片和圖集從其他入口繼承模式，Music 書籤從 General 消失。 | 在 1280×900 與 1440×900 驗證入口預設、儲存目前檢視、換頁後再進入、拖曳排序及還原。以合成資料比對 hin、Music、Eagle 與升級前後的收藏和進度。 | [導覽列設定](../tests/test_navigation_settings.py)、[書籤分類](../tests/test_browse_modes.py)、[媒體入口](../tests/test_video_channel.py) |
| 從 NSFW 或 General 進入管理頁時，另一類 Eagle 資料會消失。 | 在兩種桌面尺寸從 NSFW 首頁側欄及設定開啟 Eagle 管理，檢查兩類資料並列、舊網址不再篩選、設定沒有全域模式切換，並確認作品連結帶入自己的模式。 | [管理入口](../tests/test_reading_desktop.py)、[設定導覽](../tests/test_shell_desktop.py)、[來源與分頁](../tests/test_source_catalog_browse.py)、[圖集](../tests/test_eagle_albums.py) |
| 各頁設定按鈕行為不一、部分列表缺少資料夾側欄 | 兩種桌面尺寸首次收合與展開檢查卡片位置、欄數、搜尋草稿、資料夾釘選、跨頁狀態、快捷鍵、齒輪、管理分組與頁面測試。影片浮動側欄按 Esc 先收起，再返回列表。 | [全站導覽](../tests/test_shell_desktop.py)、[影片返回](../tests/test_video_grid_desktop.py)、[舊網址](../tests/test_ui_variants.py) |
| NSFW 首頁的主題和作品入口難以辨認 | 在兩種桌面尺寸確認首頁顯示主題、影片與圖集。切換四種版面，驗證搜尋、五欄排列、瀑布流暫存與預覽，離開後返回確認版面偏好及整理主題入口。 | [首頁版面](../tests/test_home_discovery_desktop.py) |
| 書籤快捷下載與副本狀態 | 兩種尺寸檢查本機與 Eagle 優先順序、免確認入列、重新整理後進度、失敗重試、完成與索引連結。API 測試拒絕預留來源、非圖集影片、庫別變更和重複排程。 | [test_bookmark_media.py](../tests/test_bookmark_media.py) 的 `test_desktop_quick_eagle_and_badge`、`test_desktop_opens_video_and_album_from_both_bookmark_surfaces`、`test_quick_guards_and_reuse` |
| 單筆移除須等待整庫同步 | 禁止前景掃描，連續兩次寫入只排一筆待執行同步。另比對增加五萬筆無關資料前後的 SQLite 指令數。 | [操作測試](../tests/test_eagle_card_actions.py) 和 [效能測試](../tests/test_album_performance.py) 的 `test_single_video_removal_does_not_scan_unrelated_assets` |
| 圖集管理入口與點擊背景關閉 | 兩種桌面尺寸分別操作整本、右鍵、單頁和總覽。點背景關閉相似作品與確認窗，移出頁面後核對下一張的操作對象。 | [test_eagle_card_actions_desktop](../tests/test_eagle_card_actions.py) |
| 圖集移除時誤刪共用素材 | 模擬 API 測試三種處理方式、內容變動拒絕、子資料夾保留、操作紀錄與重送。 | [test_direct_membership_policies](../tests/test_eagle_card_actions.py) |
| 移出資料夾與移至垃圾桶的影響範圍 | 兩種尺寸先從一般資料夾移出，再於 Navigator 移至垃圾桶，檢查其他關聯、來源保留及復原後重新同步。交換確認操作或跨範圍使用票證時拒絕寫入。 | [test_eagle_card_actions.py](../tests/test_eagle_card_actions.py) 的 `test_desktop_detach_then_catalog_trash_and_restore`、`test_trash_checks_scope_confirmation_and_sync_failure` |
| Eagle 管理頁的單一素材移除與選單 | 用模擬 API 和隔離資料庫驗證兩個桌面尺寸的預覽、複製網址、相似作品、隱藏與復原、取消及確認。核對跨資料夾影響、封面與張數，拒絕庫別或資料夾變更，區分寫入失敗與同步失敗 | [test_eagle_card_actions.py](../tests/test_eagle_card_actions.py) |
| 書籤與 Eagle 管理頁開啟三點選單後，右鍵點外部仍展開 | 兩種桌面尺寸分別重新開啟選單，用左鍵及右鍵點頁面空白處，確認操作列表消失。 | [共用檢查](../tests/card_menu_checks.py) 由 Linux desktop 的 [test_desktop_bookmark_download_queue](../tests/test_bookmark_media.py) 和 [test_eagle_card_actions_desktop](../tests/test_eagle_card_actions.py) 執行 |
| 卡片三點展開後移到左側、點外面無法關閉 | 比對按鈕開關前後座標，點選單內容保持展開、點空白處收合、Esc 收合並回焦。涵蓋混合收藏各類型、影片追加批次、圖集封面與單圖、Eagle 管理兩種模式、子資料夾與檔案、集合網頁 | [共用檢查](../tests/card_menu_checks.py) 由 [收藏](../tests/test_media_browse.py)、[影片](../tests/test_video_grid_desktop.py)、[圖集](../tests/test_album_browse_desktop.py)、[閱讀與 Eagle](../tests/test_reading_desktop.py)、[集合](../tests/test_collection_home.py) 的桌面測試執行 |
| 已下載圖集缺少原站連結，閱讀操作難以辨識 | 驗證原站網址、下載註記與衝突時隱藏連結，兩種尺寸點擊後檢查新分頁、原頁保留、收藏、讀完與續讀 | [test_eagle_albums.py](../tests/test_eagle_albums.py) 的 `test_downloaded_album_original_link_uses_only_a_known_work_page`、[test_reading_desktop.py](../tests/test_reading_desktop.py) 的 `test_album_start_preload_continue_and_focus_last_thumbnail` |
| 瀑布流首次切換仍重疊，第二次才正常 | 在漫畫／圖集、我的收藏、影片、圖集內頁和 Eagle 資料夾預先解碼圖片，模擬列距延遲改變。只點一次，逐幀檢查同欄卡片與封面，另驗證追加批次、換欄和後續列距改變，檢查尺寸觀察器沒有循環錯誤 | [test_album_browse_desktop.py](../tests/test_album_browse_desktop.py) 的 `test_first_masonry_switch_with_loaded_covers_and_changing_tracks` |
| 漫畫／圖集第一次從網格切到瀑布流時封面重疊 | 36 本圖集只點一次瀑布流，分段傳送不同長寬比的 JPEG，檢查載入期間和解碼完成後同欄卡片不重疊，並確認五欄與六欄配置 | [test_album_browse_desktop.py](../tests/test_album_browse_desktop.py) 的 `test_album_first_masonry_click_keeps_covers_separate` |
| Eagle 管理無法從第一層回到根目錄，深層路徑及後續批次的子資料夾消失 | 在兩種桌面尺寸以鍵盤回到根目錄，直達後續批次，確認祖先順序、上一層、模式及來源，從圖集返回原始資料夾 | [test_reading_desktop.py](../tests/test_reading_desktop.py) 的 `test_eagle_management_desktop`、[test_cover_thumbnails.py](../tests/test_cover_thumbnails.py) 的 `test_eagle_folder_covers_respect_custom_cover_visibility_and_descendants` |
| Eagle 直式資料夾封面上下被裁掉，單檔與資料夾難以辨識 | 解碼 320×480 合成封面並確認完整等比例顯示，檢查資料夾與檔案分區、搜尋、影片篩選及圖集捷徑的庫別和可見性 | [test_reading_desktop.py](../tests/test_reading_desktop.py) 的 `test_eagle_management_desktop`、[test_eagle_albums.py](../tests/test_eagle_albums.py) 的 `test_management_album_shortcuts_respect_library_mode_and_visibility` |
| 圖集內頁太寬，縮圖間隔過大 | 開啟圖集、四欄切到五欄、重新載入再切回，量測置中、欄距及寬度，點圖後才保存進度 | [test_reading_desktop.py](../tests/test_reading_desktop.py) 的 `test_single_page_reader_saves_loaded_pages_and_returns_to_appended_cover` |
| 影片右側播放清單攔截滾輪，無法原地展開 | 在兩種桌面尺寸將滑鼠移到縮圖上捲動，確認整頁移動且清單無內部捲軸。用滑鼠及 Enter 操作無框 Show more，驗證失敗重試、依序展開 6 → 12 → 14 部及選片 | [test_video_watch_desktop.py](../tests/test_video_watch_desktop.py) 的 `test_watch_playlist_page_scroll_and_show_more` |
| 影片推薦縮圖太小，標題擠在右側 | 驗證窄欄播放清單的封面寬度、播放器下方四欄、標題位置及選片導覽 | [test_series_confirmation.py](../tests/test_series_confirmation.py) 的 `test_confirmed_series_desktop_collection_and_both_readers` |
| Eagle 資料夾首開只有佔位圖，重整後才出現 | 第一次請求就能取到封面，包含改名、原生縮圖及替代來源 | [test_cover_thumbnails.py](../tests/test_cover_thumbnails.py) |
| 大圖背景產生縮圖後，總覽沒有更新 | 等兩筆工作入列後執行 Worker，檢查圖集預設頁、網格和總覽原地換圖、既有圖片及捲動位置不變 | [test_reading_desktop.py](../tests/test_reading_desktop.py) |
| 圖集封面與 Eagle 選擇不一致，重新同步後改變 | 驗證手選封面、Eagle 封面與失效時的替補順序 | [test_album_covers.py](../tests/test_album_covers.py) |
| macOS 與 Windows 輪流破圖，標記資料夾裡的影片只有預設圖 | 從外部資料夾跟隨實際連結，逐一比對縮圖、海報、原圖及影片位元組 | [test_cover_thumbnails.py](../tests/test_cover_thumbnails.py) 的 `test_external_folder_links_reach_native_files_and_posters` |
| 書籤搜尋把直式縮圖壓成橫式 | 比對直圖、橫圖、影片及無封面時的比例，切換比例後還原 | [test_card_opening.py](../tests/test_card_opening.py) |
| 縮圖文字粗細不一致、圖集兩欄讀圖留白 | 檢查圖集標題、張數與推薦的字重，兩欄使用原圖填滿欄寬 | [test_album_browse_desktop.py](../tests/test_album_browse_desktop.py)、[test_reading_desktop.py](../tests/test_reading_desktop.py) |
| 搜不到已收藏項目，也找不到切換 NSFW／General 的入口 | 空結果顯示當前模式，換模式搜尋保留關鍵字、來源、標籤與影片或圖集範圍 | [test_catalog_search.py](../tests/test_catalog_search.py)、[test_browse_modes.py](../tests/test_browse_modes.py) |
| 分頁間來源或模式互相影響 | 兩個分頁各自搜尋、重新整理、換頁、前進及返回，檢查網址和實際結果 | [test_browse_sources.py](../tests/test_browse_sources.py)、[test_browse_modes.py](../tests/test_browse_modes.py) |
| General 混入 NSFW 影片、Music 混入非書籤來源 | 比對結果、筆數和模式切換，確認不同模式的偏好互不影響 | [test_video_channel.py](../tests/test_video_channel.py)、[test_catalog_preferences.py](../tests/test_catalog_preferences.py) |
| 在圖集內點標籤或搜尋，結果被限於原本那一本 | 進入圖集搜尋，只帶點選條件，按本計數，返回後焦點及位置復原 | [test_quick_explore.py](../tests/test_quick_explore.py) |
| 已下載的作品在書籤詳情或預覽沒有入口 | 用原始作品網址、影片和圖集來源 ID 配對，排除錯配及不可用檔案 | [test_bookmark_media.py](../tests/test_bookmark_media.py) |
| 本機及 Eagle 影片點進去不能播放 | 從詳情頁取得串流，驗證 HTTP Range、回傳內容與 Chrome 播放 | [test_video_playback.py](../tests/test_video_playback.py)、[test_video_watch_desktop.py](../tests/test_video_watch_desktop.py) |
| 切換焦點或使用注音時 J/K/L 失效，時間軸預覽逾時 | 操作播放器、試按實體鍵碼和輸入法事件，確認搜尋框不被攔截、預覽能更新 | [test_video_watch_desktop.py](../tests/test_video_watch_desktop.py) |
| 看完影片或圖集返回列表遺失原位置 | 載入多批後進入詳情，檢查返回卡片、搜尋、焦點及捲動位置 | [test_video_grid_desktop.py](../tests/test_video_grid_desktop.py)、[test_reading_desktop.py](../tests/test_reading_desktop.py) |
| 推薦只因共用書籤根目錄、站名或整理標籤而配對，或跨模式重複 | 排除無意義的共同線索、跨來源鏡像與其他模式項目 | [test_browse_modes.py](../tests/test_browse_modes.py)、[test_recommendation_activity.py](../tests/test_recommendation_activity.py) |
| 管理收藏或資源版本比較出現伺服器錯誤 | 從首頁的「管理收藏」連結進入總覽，檢查離線來源、明細和各版型版本比較頁 | [test_collection_inventory.py](../tests/test_collection_inventory.py)、[test_ui_variants.py](../tests/test_ui_variants.py) |
| Chrome 匯入找錯檔案或看不到書籤列 | 檢查三平台路徑、AccountBookmarks 匯入、預設書籤列及多層資料夾 | [test_chrome_bookmark_path.py](../tests/test_chrome_bookmark_path.py)、[test_chrome_no_network.py](../tests/test_chrome_no_network.py)、[test_bookmark_archives.py](../tests/test_bookmark_archives.py) |
| 終端機啟動失敗、連接埠已使用、書籤讀取被拒 | 驗證啟動失敗時收回子程序、權限警告、關閉終端機時停止服務 | [test_host_launcher.py](../tests/test_host_launcher.py)、[test_thumbnail_worker.py](../tests/test_thumbnail_worker.py) |
| 書籤更新、移動或刪除後殘留舊項目與縮圖 | 對照同步前後的來源、收藏、標籤、搜尋索引及共用縮圖 | [test_bookmark_bindings.py](../tests/test_bookmark_bindings.py) |
| 網站封面抓取失敗、重爬後遺失原圖 | 檢查離線解析、批次範圍、失敗重試和保留既有封面 | [test_thumbnail_providers.py](../tests/test_thumbnail_providers.py)、[test_thumbnail_retry.py](../tests/test_thumbnail_retry.py)、[test_thumbnail_worker.py](../tests/test_thumbnail_worker.py) |
| 本機根目錄漏掃、刪除及搬移後索引沒更新 | 檢查初次掃描、增量更新、失敗保留與 macOS 檔案事件 | [test_local_source_refresh.py](../tests/test_local_source_refresh.py)、[test_catalog_source_watch.py](../tests/test_catalog_source_watch.py) |
| 同步或 Worker 遇 SQLite 鎖定後卡住 | 由另一個連線持鎖，驗證恢復、停止及單一來源重試 | [test_worker_sqlite_contention.py](../tests/test_worker_sqlite_contention.py)、[test_navigator_sync_retry.mjs](../tests/browser/test_navigator_sync_retry.mjs) |
| 冷啟動及切換模式反覆讀寫資料 | 檢查快取重用、索引未變不重寫、瀏覽時不再重新分類網址。獨立的 performance 工作另測十萬筆查詢及書籤同步 | [test_startup_cache_reuse.py](../tests/test_startup_cache_reuse.py)、[test_catalog_write_io.py](../tests/test_catalog_write_io.py)、[test_media_review.py](../tests/test_media_review.py)、[test_catalog_performance.py](../tests/test_catalog_performance.py) |

## 架構調整的回歸測試

| 操作 | CI 驗證結果 | 測試檔 |
| --- | --- | --- |
| 匯入途中更新檔案或遇到 Catalog 寫入失敗 | 頁面和 CLI 顯示失敗，相同檔案可補齊收藏，不會重排相同工作。換檔後會處理新內容。 | [Resource 核心](../tests/test_resource_library_core.py)、[頁面和 CLI](../tests/test_resource_routes.py) |
| 工作過期後被接手，原工作才結束 | 確認續租、同程序重領、舊成功和失敗回報均不影響接手者，過期失敗不會標錯資源。 | [Worker 競爭](../tests/test_worker_sqlite_contention.py)、[執行環境](../tests/test_security_and_runtime.py) |
| 編輯共用資源和重建全文搜尋 | 單筆投影使用既有索引，保留別名和其他資料。重建指令可恢復搜尋文件。 | [Resource 核心](../tests/test_resource_library_core.py)、[書籤綁定](../tests/test_bookmark_bindings.py)、[CLI](../tests/test_resource_routes.py) |
| 覆寫資料目錄、切換版面和封面比例 | 空白設定和路徑解析一致，保留來源、重複參數與返回錨點。 | [設定](../tests/test_app_architecture.py)、[版面](../tests/browser/test_navigator_view.mjs)、[封面比例](../tests/browser/test_browse_presentation.mjs) |
| 進入搜尋、局部載入及讀取圖集後返回 | 儲存搜尋與瀏覽進度分開，側欄、排序、來源篩選和返回位置維持一致。 | [Catalog](../tests/test_catalog_next_phase.py)、[Navigator](../tests/test_navigator_compatibility.py)、[圖集](../tests/test_album_browse_desktop.py)、[閱讀](../tests/test_reading_desktop.py) |
| 篩選已確認的圖集署名，再清除原人物 ID | 等待篩選導覽完成，確認先前的 ID 已載入。以鍵盤清除並檢查欄位為空，再驗證寫入成功。 | [圖集署名](../tests/test_album_credit_review.py) |
| 多分頁快速搜尋、翻頁、返回與前進 | 共用路徑判斷隨 HTML 提供。每次導覽檢查路徑判斷、模式和來源，兩個視窗尺寸都不能有 JavaScript 例外。 | [瀏覽模式](../tests/test_browse_modes.py) |
| 從集合目錄返回推薦首頁，接著切換模式 | 等待首頁導覽完成後核對網址與選單值，再選下一個模式，驗證原有來源與 UI 設定。 | [首頁導覽](../tests/test_home_discovery_desktop.py) |

## 仍需實機核對

- 在 macOS 切換到注音，點擊影片和其他控制項後按 J、K、L，再到搜尋框輸入。CI 可模擬組字事件，無法代替作業系統的輸入法。
- CI 使用真實 Chrome 操作 F、Esc 和播放控制，模擬瀏覽器接受全螢幕請求。在允許原生全螢幕的桌面上，執行 `FLOWINONE_REVIEW_HEADED=1 conda run -n py3.11 python -m pytest -q tests/test_video_watch_desktop.py::test_watch_player_fullscreen -k native`，確認 Chrome 實際進出全螢幕。
- 從 Finder 雙擊啟動，確認終端機能讀取已授權的 Chrome 檔案、資料目錄及外接磁碟。CI 使用臨時目錄與模擬拒絕存取，無法重現個人隱私權設定。
- 實際網站拒絕抓圖、私人提供者規則及個人資料庫的延遲需另驗。公開網站連線與合成效能量測方式見 [README](../README.md#測試)。

- CI 以合成回應隔離下載器及網站。實機需使用獨立測試庫與有權下載的測試作品，啟動下載器，分別將一部影片和一本圖集排入主要庫，核對完成後的素材、來源網址、同步後的卡片與重複點擊。切換到不同庫時應拒絕快捷下載。
- 在獨立 Eagle 測試庫用合成影片量測確認到卡片消失的時間，並核對背景同步後的結果。分別確認直接成員、共用成員及子資料夾內容。CI 的模擬 API 無法量測 Eagle 原生寫入時間，也無法驗證用戶端對空資料夾的處理。
- 在測試庫把同一張圖片加到兩個一般資料夾，從其中一個移出，確認另一個仍保留。再從 Navigator 移至垃圾桶、到 Eagle 復原並同步，檢查原圖重新出現。CI 無法驗證原生 Eagle 的資料夾和垃圾桶行為。
- Eagle 原生連結僅檢查網址。實機驗收需在獨立測試庫用合成圖片開啟 Eagle，核對跳轉、移至垃圾桶及復原後重新同步。CI 不啟動 Eagle，所有寫入只送至模擬 API。

## 集合目錄與人物封面

[集合目錄測試](../tests/test_directories.py) 的 `test_directory_desktop` 在 1280×900 與 1440×900 從首頁開啟人物目錄，收藏只有一件作品的人物、在集合內搜尋、裁切封面，再將圖集、影片與圖片加入同一手動集合並調整順序。其他案例檢查同名與別名、來源範圍、隱藏作品、收藏、重複加入與刪除後保留原作。[相簿掃描測試](../tests/test_album_face_groups.py) 用合成模型驗證照片選擇、裁切位置、掃描暫存及寫入。

真實 Eagle 庫與模型不進 CI。實機驗證時在已同步的測試庫中執行相簿人臉分群，檢查只有一名已署名人物的圖集，確認目錄臉部位置正確。手動更換封面後重新分群，確認手動選擇仍在。取消該來源後確認不再顯示其照片。

### 從人物集合開啟 Eagle 影片

[目錄桌面測試](../tests/test_directories.py) 的 `test_directory_desktop` 在 1280×900 與 1440×900 從 NSFW 人物目錄進入合成人物集合，直接點首批影片卡。確認開啟對應的 `/watch/` 播放頁、播放器保留 NSFW 模式，並能返回同一人物。修正前首次進入集合會走缺少模式的 Eagle 舊網址並顯示 404。實機影片解碼需本機 Eagle 原檔，CI 以合成索引驗證路由及播放頁。

### 未分群的人物封面

[人物封面測試](../tests/test_directories.py) 的 `test_solo_portrait_without_group` 重現未配對圖集的裁切被忽略，`test_offline_portrait_refresh_without_groups` 用合成畫面驗證離線掃描、快取和人物卡片。`test_best_portrait_follows_visible_credits_and_source_revision` 會隱藏作品、調整署名及替換來源，確認不會沿用失效的人臉。`test_person_portraits_desktop` 在兩種桌面尺寸檢查自動封面、多人候選、手動指定及恢復自動封面。[相簿測試](../tests/test_album_face_groups.py) 另驗證僅一張照片也可產生裁切。

實機另執行 `catalog-refresh-person-portraits` 和 `--retry-missing`，逐頁檢查人物縮圖可解碼，並比對人物詳情與候選封面。實際模型及私人作品不進 CI，人物身分仍需使用者確認。

### 人物推薦與審核

[人物推薦測試](../tests/test_person_suggestions.py) 在兩種桌面尺寸確認從目錄進入推薦、排除、恢復、批次加入、保留人物網址與撤銷單筆。合成資料也涵蓋影片時間點、不同模式、來源限制、隱藏及來源版本變更後拒絕過期操作。

### 跨媒體參考臉

[人物封面比對測試](../tests/test_portrait_references.py) 使用合成臉部向量驗證四層優先順序、邊界補白、過期來源與封面快取。兩種桌面尺寸驗證比對來源標示、並排人臉、設定封面時停用與啟用比對，以及署名和審核紀錄保持不變。

[跨媒體測試](../tests/test_person_suggestions.py) 的 `test_person_references_desktop` 在 1280×900 與 1440×900 指定多張參考、同步選封面、解碼左右人臉並移除參考。其餘合成案例驗證跨媒體配對、跳到影片時間點、內頁歸入圖集、隱藏與替換來源、增量更新保留人工參考，以及 GIF 首幀解碼。實際 buffalo_l 模型和私人媒體不進 CI。實機可用 `catalog-refresh-face-index` 後在「待確認」開啟配對照片或影片比對，確認來源與時間點。

## 相似搜尋結果開啟單件閱讀頁

- [單件路由](../tests/test_video_channel.py) 的 `test_single_readers_ignore_list_mode` 覆蓋 Eagle 圖片及影片舊網址、站內閱讀連結、未指定或指定不同模式、影片進度和清單模式隔離。[圖集測試](../tests/test_reading_progress.py) 另外確認模式不同仍能看到該本的頁面。
- [相似作品](../tests/test_card_opening.py) 的 `test_desktop_eagle_related_readers_restore_results` 從選單依序開啟圖片、影片，檢查閱讀頁返回與瀏覽器上一頁、結果內容及捲動位置。[相似圖片](../tests/test_catalog_similarity.py) 的 `test_visual_explore_desktop` 驗證以圖再搜尋、返回分頁及上一層搜尋。
- Push 和 pull request 的 pytest 工作分別以 `-k desktop` 和 `-k "not desktop"` 執行。桌面測試使用 1280×900、1440×900 與合成素材，不需要連接個人 Eagle 圖庫。

## 相簿閱讀頁的作品資訊與同群入口

[相簿桌面測試](../tests/test_album_browse_desktop.py) 的 `test_album_face_group_chip_browses_only_group_albums` 在 1280×900 和 1440×900 驗證首次進頁預設畫板版、直接顯示標籤、沒有折疊編輯器、三種版面不溢出且重新整理後保留選擇。用合成資料檢查圓形頭像的來源、裁切位置與同群備用頭像，再用滑鼠點頭像或按 Enter 確認只列同群相簿。[快速探索測試](../tests/test_quick_explore.py) 的 `test_album_detail_desktop_from_appended_cover` 驗證標籤、人物、題材、同站連結和返回焦點，並從更多選單使用既有分類工具。兩項均由 push 和 pull request 的 desktop 工作執行。

### 作品頁與人臉探索的群組一致性

原本相簿只開啟舊主角配對。現在以同一個持久群組為準。CI 的
`test_sync_indexes_new_face_pages_and_opens_reader` 從群組開啟相簿並核對回鏈，
`test_face_library_desktop` 在 1280×900 和 1440×900 核對圖集、圖片、影片的群組連結及管理流程。

### 人臉增量工作遇到未完整寫入的 JPEG

CI 的 `test_truncated_jpeg_is_read_in_memory` 使用合成 JPEG，驗證解碼成功並逐位元組核對原檔。
`test_manual_update_retries_one_delayed_job` 驗證一般同步遵守重試延遲，手動立即更新會提前同一筆重試，沒有新增工作。

### 手動套用與還原相簿分群

push 和 pull request 的 desktop 工作執行 [test_album_rollout_collection_and_search_desktop](../tests/test_person_suggestions.py)。測試使用暫存資料庫、合成人臉與固定的分群提案，在 1280×900 和 1440×900 先開啟人物 Collection 的「人臉群組」並搜尋人物，再依序執行 `catalog-tune-albums --apply` 和 `--rollback`。每次都在下一次讀取前核對 Catalog 版本，並確認兩個入口的群組從一組拆為兩組再合回原組，包含原始群組 ID 和人臉成員。

core 工作的 `test_album_rollout_preserves_manual_groups_and_reverses` 另核對無移動、提案過期或人工保護阻止還原時版本不變。手動操作由 `user_state_transaction` 在同一筆交易更新版本。

### 篩選面板跳動與影片列表重試焦點

push 和 pull request 的 desktop 工作在 1280×900 與 1440×900 執行以下案例。

- [test_desktop_catalog_workspace](../tests/test_catalog_sort.py) 的 view 情境讓篩選內容超出面板，核對開啟當下、版面調整後及切換 Eagle 來源後的高度與位置，避免下一幀覆蓋原本的高度限制。
- [test_video_grid_replays_loaded_batches](../tests/test_video_grid_desktop.py) 從第 19 張影片卡片返回，分別驗證直接載入與首次回傳 503 後按 Enter 重試。兩條路徑都必須還原三批卡片、原卡片焦點、觀看進度與捲動位置。
