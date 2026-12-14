"""Different browsing intent, one Collection/query/organization implementation."""
HOME_MODES={
    'h':{'question':'今天，想逛哪個主題？','description':'從收藏裡重新發現。圖集、影片與圖片，都能串成一個主題。',
         'people_heading':'從人物出發','people_note':'已確認的人物合集',
         'fields':('people','topics','country','studio','publisher','series')},
    'non-h':{'question':'今天，想探索哪個主題？','description':'把閱讀、學習與創作收藏，整理成可以接著探索的主題。',
             'people_heading':'從作者與創作者出發','people_note':'依已確認的作者與人物資料',
             'fields':('people','topics','country','studio','publisher','series','author')},
    'music':{'question':'今天，想找哪段聲音？','description':'探索已索引的音樂、演出影片與相關收藏，沿用原本的開啟方式。',
             'people_heading':'從音樂創作者出發','people_note':'依已確認的創作者與人物資料',
             'fields':('people','topics','studio','publisher','series','artist','genre')},
}
