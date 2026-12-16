# Flowinone

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

個人收藏的擁有者；從本機、Eagle、Chrome 書籤與 Resources 找到當下需要的內容。

## Product Purpose

先選擇使用情境與主題，再瀏覽內容，減少進入完整資料庫時的注意力負擔。

## Operating Context

- NSFW 和 General 是互斥的瀏覽模式。Music 依書籤資料夾獨立篩選。
- 履歷與求職工作流支援連續開啟、閱讀多筆資源，並返回原本位置。
- 首頁以 Collection 為主要入口。「繼續閱讀」另列最多 6 筆已有進度的作品。
- Collection 是 item 的集合；album 是一組可閱讀的作品，可以作為 Collection 裡的一筆內容。

## Capabilities and Constraints

- 沿用 Flask、Jinja、SQLite、既有 Catalog 與原生 JavaScript。
- 僅支援桌面瀏覽，以 1280×900、1440×900、滑鼠與鍵盤驗證。
- 所有 Python 指令使用既有 Conda `py3.11`。
- 第一版優先完成首頁 → General → 履歷與求職 Collection → 搜尋、開啟資源、返回原位置。
- 首頁封面、搜尋和推薦沿用瀏覽模式及來源篩選，並記住上次選擇。沒有符合分類規則的項目歸入 General。
- Eagle 可依資源庫設定瀏覽模式，切換資源庫時分開套用。管理收藏可跨模式整理。分類順序見 [瀏覽模式](docs/browse-modes.md)。
- 首頁已支援依真實標籤、分類與資料夾產生多主題候選，以及人物、圖集／圖片主題、換批、完整目錄與集合整理。主題可保存為既有智慧集合，不複製原始作品；圖集按本計數。見 docs/home-discovery-implementation.md。
- Worker 背景準備三模式與常用來源的首頁聚合；進度與內容快取分開。圖集保存頁碼、影片保存時間；同主題下一本保留原集合範圍。人物別名與同義標籤由使用者明確設定，可預覽及撤銷，不修改來源或推測人物身分。見 docs/browse-continuity-implementation.md。
- 持續專注、主題待辦、語意策展與完整音樂播放工作流仍是後續工作。
- 自訂智慧 Collection 可保存關鍵字、標籤、資料夾與搜尋篩選，指定模式首頁，預覽、編輯、移除；以 General「水彩」驗證。規則與限制見 docs/smart-collections.md。
- 頂部影片與漫畫／圖集專區共用專區設定及 Navigator，固定內容類型並與目前模式及來源交集；搜尋、探索、推薦及返回保有所屬專區。影片沿用現有播放；Album 沿用單本成員閱讀、自然頁序及返回封面。見 docs/video-channel.md。
- 發布商名稱使用一般標籤，透過標籤編輯、搜尋和推薦。

## Product Principles

- 首頁提供多種主題探索，每個分區有上限，完整集合另有分頁目錄。
- 導覽、篩選與內容各有角色，不混成同一串卡片。
- 查詢條件在搜尋、排序、分頁與返回之間保持一致。
- 沿用來源偏好，不暗中放寬搜尋範圍。
- 先驗證完整的真實工作流，再增加功能。

## Evidence on Hand

- 首頁規劃與履歷工作流見 [Collection 首頁規劃](docs/collection-home-plan.md)。
- 現有架構與操作說明：README.md、docs/architecture.md、docs/workbench.md。
