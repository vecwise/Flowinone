# 分類欄位與 Eagle Album

入口：管理收藏 → 分類欄位（`/library/classification/`）。單筆收藏可從總覽名稱、或瀏覽卡片「更多 → 分類與標籤」開啟。

## 日常操作

- 內建人物、作品國家／地區、有無碼、題材。Album 與圖片／影片使用相同分類系統。
- 詳情的「編輯分類與個人標籤」可選人工覆寫；多值每行一筆。輸入值會自動切換人工覆寫；無 JavaScript 時可手動切換。
- 人工覆寫留空表示明確清空，會阻止來源與 album 補值。「還原來源值／使用 album」移除覆寫。
- 個人標籤補充來源標籤；不回寫 Eagle。同步、重解析都保留人工分類與個人標籤。
- 總覽可顯示／隱藏分類 column，瀏覽器記住設定；分類欄位置於名稱與類型之後。
- 「成員包含」範圍中的 album 國家、人物、有無碼欄另列全部直接成員的各分類筆數（例如馬來西亞 1／123、越南 1／123）及各欄未知筆數；分母包含缺值成員，不受目前篩選縮減。分布標為「成員包含」，與原有「全體共同」或自身／繼承分類分開顯示；不寫入 album 自身分類。整欄沒有分類資料時仍顯示未知筆數／直接成員總數；有無碼的明確「未知」與未提供值合併計數，沒有資料不視為無碼。人物為多值，一個成員可計入多個人物，筆數不可直接相加作為總人數。
- 總覽與我的收藏均可組合多個分類條件。「自身／共同／繼承」依有效分類篩選；「成員包含」以 album 的有效直接成員判斷，不含子資料夾、已刪除或 Eagle 來源失效的成員。精確比對欄位值，不做文字猜測。
- 國家篩選可展開勾選多個國家，並選「符合任一」或「符合全部」。新篩選預設任一：選日本、台灣即可找到其中任一國家的收藏；「自身／共同／繼承」的全部要求同一收藏同時具有這兩國。「成員包含」的全部則取成員國家聯集，可以由不同成員分別提供日本、台灣，不必同一成員具有兩國。若另選人物、有無碼等條件，每個提供國家的成員仍須同時符合這些其他條件。可按清空選擇，再按套用取消國家條件。
- 已選國家、國家規則與分類範圍會保留於網址、重新整理、排序、分頁、儲存搜尋與智慧 Collection。既有多國網址若沒有 `country_mode`，保留原本的全部符合語意；新介面明確送出 `country_mode=any/all`。分類條件上限 40 筆，足以同時選多國與其他欄位。
- 未提供的欄位是未知；沒有碼制資料不等於無碼。國家／地區保留來源的國家標記；不從 Japanese 等國籍形容詞推論作品來源或人物國籍，也不驗證實際拍攝地。

## Album 的自身、共同與包含

直接包含圖片的 Eagle 資料夾產生 album；資料夾內直接圖片及影片共同參與彙整，子資料夾另計。沒有直接圖片的純影片／空資料夾維持原本行為，不額外產生 album。

Album 自身標籤與所有直接成員都有的共同標籤，是卡片／詳情的一般標籤。任一成員擁有的標籤，另列「成員包含」與數量（例如 12／30）。既有標籤搜尋仍能找到包含該標籤的 album；卡片會標明命中的成員比例。

共同分類以成員自身有效值計算，不先從 album 補值，避免循環推論。所有成員皆有某值，該值才算共同；缺值計入分母。單值分類的來源或成員不一致時顯示混合／衝突。Album 自身明確設定優先於共同值。

成員缺少自身分類時可顯示 album 自身明確分類，標為繼承並提供 album 連結；不複製到每個成員。多個 album 對同一單值欄位意見不同時，保留衝突，不任選其一。人工清空阻止繼承。

來源中的空字串、空清單與 JSON null 視為未提供，仍可繼承 album；與人工明確清空分開處理。JSON 清單中的人物名稱保留完整文字，例如姓名本身含逗號時不切開。

## 人物別名與同義標籤

同頁的「人物別名與同義標籤」可指定舊名稱與正式顯示名稱。先預覽目前模式／來源中的作品聯集，再儲存；對應本身適用三個模式與所有來源。搜尋完整名稱、標籤篩選、人物欄位與自動主題入口共用對應，同一作品只計一次。作者／藝人欄位也使用人物名稱對應。

只合併已確認是同一人物或同義題材的寫法；不做模糊比對、同名人物推測或匿名人物合併。對應維持一層，不能建立循環或把已屬不同群組的名稱直接重接；先移除舊對應再整理。移除後原有名稱恢復，來源文字、標籤、人工欄位、最愛與作品 ID 均保留。詳情會顯示映射前的原值，人工清空與 album 分類優先順序維持原樣。

Migration `0025_catalog_aliases` 保存可撤銷的名稱對應；變更會刷新跨程序 Catalog 聚合。驗證檔案為 `tests/test_catalog_aliases.py` 與 `tests/test_alias_desktop.py`。

## 不同網站的欄位

分類設定可新增多選文字、單一文字或固定單選欄位。既有代號可重新命名，但類型／選項固定；變更語意請建立新代號。

網站對應由「網域 + 原始欄位名稱 → 分類代號」組成。指定網域優先於 `*`，`www.` 視為同一網域；其他子網域各自設定。可移除對應，保留原文。

解析支援：

- `出演者：甲、乙` 等逐行文字。
- HTML 表格、`dt/dd` 與含標記的欄位行。
- JSON 物件與巢狀欄位，例如 `metadata.celebrities`。
- 人物／題材的字串清單，以及含 `name` 的物件清單。
- 帶類型的 tagDetails，例如 `metadata.tagDetails.performer` 與 `metadata.tagDetails.tag`，分別對應人物與題材。

內建對應涵蓋目前索引中的 models、actors、celebrities、categories、tags 等格式。有無碼只接受明確值與已列出的同義詞；無法解析的值保留在「解析來源與未對應欄位」。未對應欄位可依實際 JSON 路徑新增對應。沒有原始網址時，可從 JSON 的 galleryUrl、url、metadata.url 或 metadata.page_url 判斷網域；不連線網站。

變更網站對應會立即重解析已保存的原文。首次升級後，按「從保存原文重新解析」也會從既有 Eagle 索引補建來源記錄，不必重新爬網站。

## Eagle tag 自動補值（parser 4）

來源原文明確分類優先；缺少國家／地區或有無碼時，才從 Eagle 原生 tag 及原文內明確的 tags、eagleTags、categories、tagDetails.tag 容器補值（亦支援 metadata 下的相同路徑與中英文標籤欄位）。不讀標題、敘述、人物 tag、個人標籤或 album 的成員標籤聯集。空來源值仍可補值；來源明寫「未知」則保留未知。

完整 tag 去除頭尾空白、合併空白及忽略英文大小寫後精確比對，不做包含、拼字修正或網站推測。多個同義詞算同一值：

| 欄位值 | 接受的完整 tag |
| --- | --- |
| 日本 | 日本、Japan |
| 台灣 | 台灣、臺灣、台湾、Taiwan |
| 中國 | 中國、中国、China |
| 韓國 | 韓國、韩国、South Korea、Republic of Korea |
| 香港 | 香港、Hong Kong、Hongkong |
| 美國 | 美國、美国、United States、United States of America、USA、U.S.A. |
| 英國 | 英國、英国、United Kingdom、UK |
| 俄羅斯 | 俄羅斯、俄罗斯、Russia |
| 法國 | 法國、法国、France |
| 德國 | 德國、德国、Germany |
| 馬來西亞 | 馬來西亞、马来西亚、Malaysia |
| 新加坡 | 新加坡、Singapore |
| 泰國 | 泰國、泰国、Thailand |
| 越南 | 越南、Vietnam |
| 菲律賓 | 菲律賓、菲律宾、Philippines |
| 澳洲 | 澳洲、澳大利亞、澳大利亚、Australia |
| 印尼 | 印尼、印度尼西亞、印度尼西亚、Indonesia |
| 烏克蘭 | 烏克蘭、乌克兰、Ukraine |
| 印度 | 印度、India |
| 巴西 | 巴西、Brazil |
| 有碼 | 有碼、有码、censored、モザイクあり |
| 無碼 | 無碼、无码、無码、無修正、无修正、uncensored、モザイクなし |

Japanese、Asian、Russian、Korea、America、US、網站名稱與 `japanese-uncensored` 等複合 tag 不觸發規則；不明值維持缺值（未知）。國家／地區是多值標籤：同時命中不同國家時全部保留，同義詞去重，例如 `Japan`、`日本`、`Taiwan` 會得到「日本、台灣」。多個國家不視為衝突；人工編輯時每行填一個值，各國篩選均可命中。Album 仍以全部直接成員皆有的國家作為共同分類。

有無碼維持單選：同時有有碼／無碼 tag 時填「未知」，阻止 album 繼承掩蓋不確定性。沒有明確 tag 時仍可正常繼承 album 的明確分類。

每次 Eagle 來源變動或重解析都重新計算；移除所有對應 tag 會撤回其自動分類。人工覆寫（包含人工清空）完全保留；還原來源值後才顯示自動結果。所有直接成員都有同一分類時，album 顯示共同分類；只有部分成員符合時僅列成員統計，不能當成 album 自身值。

## 資料與維護

主結構是 `catalog_fields`、`catalog_field_mappings`、`catalog_field_values`、`catalog_metadata_inputs` 與 `catalog_album_members`。值的來源與解析原文分開保存；原本的 `catalog_items.description` 不改。既有自由標籤維持 `catalog_tags`／`catalog_item_tags`。

Migration `0016_catalog_classification` 從既有有效 Eagle 來源建立成員關聯，保留收藏 ID、來源、最愛與觀看狀態。升級與本機重解析：

```bash
conda run -n py3.11 flask --app run resources-db-upgrade
conda run -n py3.11 flask --app run catalog-classification-reparse
```

升級指令先建立 SQLite 備份。新資料與來源變更也會在 Eagle 同步時解析。瀏覽與總覽讀取不觸發同步／爬蟲；人工編輯會刷新跨程序瀏覽快取。

驗證：

```bash
conda run -n py3.11 pytest -q tests/test_eagle_tag_classification.py tests/test_catalog_classification.py tests/test_classification_ui.py tests/test_eagle_albums.py tests/test_collection_inventory.py
node --test tests/browser/*.mjs
```

桌面驗收使用 baseline／workbench 兩種外觀，1280×900 與 1440×900；包含新增網站對應、編輯、篩選、欄位顯示設定、鍵盤關閉與重新開啟側欄。
