# 從作品找相似內容

卡片與 Eagle 圖集的「⋯」提供多個入口。搜尋保留目前模式與來源，跳過隱藏項目。圖片和人臉可跨媒體頻道探索。搜尋和分組不修改分類、人物關聯、偏好或來源檔案。

- 「找相似作品」沿用作品關聯與即時補足的標籤結果，最多顯示 24 筆，書籤沿用自己的排名。
- 「找相似圖片」用本機 CLIP ViT-B/32 比較圖片向量，最多顯示 48 筆。圖集預設使用可見封面，可換圖，也能從結果繼續搜尋。「重複與近似」按 SHA-256 完全相同優先，再依 dHash 差異排序，最多差 8 位元。只有舊本機雜湊時也能用這個分頁。
- 「找相似長相」使用 Eagle 照片、圖集成員與影片抽樣影格。多張臉時先選一張，預設顯示人物，點人物可查看作品並返回。「相關作品」依相似度列出項目，每個項目只出現一次。「包含同一人」可納入預設排除的結果。

人臉沿用有效的 face_observations 和 person_face_references。已排除的人臉不參與搜尋。已關聯的群組沿用可見人物名稱，已命名的群組及有效的手動參考臉也會提供名稱。優先沿用已存群組與人工拆分結果，尚未分群的臉按代表臉的餘弦相似度暫時分組，沿用 0.60 強匹配門檻。這個門檻也用於估計是否同一人，可能誤判。只保留最接近的 512 張候選臉，最多顯示 36 組、96 個作品。分組數量只反映本次搜尋結果。

## 首次建立索引

先同步 Catalog，使用專案既有環境。圖片分析需要 OpenAI CLIP 權重。以下第二行只在首次取得權重時需要網路，搜尋和分析都在本機執行。

```sh
conda run -n py3.11 python -m pip install -e '.[image-search,face-groups]'
conda run -n py3.11 python -c "import clip; clip.load('ViT-B/32', device='cpu')"
conda run -n py3.11 flask --app run catalog-refresh-visual-index --source local
conda run -n py3.11 flask --app run catalog-refresh-visual-index --source eagle
```

只需執行要搜尋的來源。權重位於 ~/.cache/clip/ViT-B-32.pt。Eagle 必須先設定並同步主要資源庫。同步新增或更換的原圖後重跑相同指令，未變更的圖片會跳過。加上 --force 可重算全部圖片。

人臉索引沿用[人物作品推薦與參考臉](smart-collections.md#人物作品推薦)的預先分析流程。依實際模式、模型目錄執行，已建立的有效索引可以直接使用。

```sh
conda run -n py3.11 flask --app run catalog-refresh-face-index --mode general --model-dir /path/to/buffalo_l
```

搜尋頁的「分析此圖片」或「分析此作品」會交給背景 worker，只補目前的搜尋基準。要取得其他候選作品仍需先建立來源索引。人臉分析預設從 ~/.insightface/models/buffalo_l 讀取模型，找不到預設資料夾時會查看同層的 EAGLE資料處理/work/face_models/buffalo_l。啟動 worker 前設定 FLOWINONE_FACE_MODEL_DIR 可優先指定目錄。影片需要 FFmpeg。人臉和向量資料保存在本機資料庫，請一併保護備份。
