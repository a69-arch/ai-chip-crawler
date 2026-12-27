import csv
import html
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import feedparser
import requests

# ================= 設定區 =================
DB_FILE = "ai_chip_intel_v3.db"
CSV_FILE = "ai_chip_intel_v3_export.csv"
HTML_FILE = "index.html"
REQUEST_TIMEOUT = 15
TW_TZ = timezone(timedelta(hours=8))

# 1. 中英文雙軌搜尋關鍵字（Google News RSS）—— 雙主題擴充
KEYWORDS = [
    # --- 主題 A：中美 AI 晶片貿易 ---
    {"q": "中美 AI 晶片 管制", "lang": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant", "topic": "中美 AI 晶片貿易"},
    {"q": "S.6088 Export Controls Modernization Act", "lang": "en-US", "gl": "US", "ceid": "US:en", "topic": "中美 AI 晶片貿易"},
    {"q": "TrendForce AI server export control", "lang": "en-US", "gl": "US", "ceid": "US:en", "topic": "中美 AI 晶片貿易"},
    {"q": "中國 商務部 外交部 晶片 管制", "lang": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant", "topic": "中美 AI 晶片貿易"},
    {"q": "BIS AI chip remote access rule", "lang": "en-US", "gl": "US", "ceid": "US:en", "topic": "中美 AI 晶片貿易"},
    # --- 主題 B：AI 伺服器與光通訊財經 ---
    {"q": "AI伺服器 光通訊 CPO 股市", "lang": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant", "topic": "AI 伺服器與光通訊"},
    {"q": "矽光子 商業應用 財經", "lang": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant", "topic": "AI 伺服器與光通訊"},
    {"q": "AI server optical transceiver market", "lang": "en-US", "gl": "US", "ceid": "US:en", "topic": "AI 伺服器與光通訊"},
    {"q": "CPO co-packaged optics AI server", "lang": "en-US", "gl": "US", "ceid": "US:en", "topic": "AI 伺服器與光通訊"},
]

# 2. 資料類別分類規則（編號對應分布統計）
CATEGORY_RULES = {
    "1_政府研究與法規": [
        "bis.doc.gov", "congress.gov", "商務部", "經濟部", "國科會", "財政部",
        "Federal Register", "S.6088", "IFR", "ART協定", "Export Controls Modernization"
    ],
    "2_機構研究報告": [
        "TrendForce", "集邦", "IDC", "SemiAnalysis", "台經院", "工研院",
        "Center for Technology", "CTS", "研究報告", "研究處", "CRS", "CSIS"
    ],
    "3_官方媒體與文宣": [
        "新華社", "環球時報", "人民日報", "外交部發言人", "商務部發言人",
        "中國半導體行業協會", "White House", "Xinhua", "Global Times"
    ],
    "4_國際主流媒體": [
        "BBC", "Reuters", "路透", "Bloomberg", "彭博", "Financial Times",
        "Wall Street Journal", "華爾街日報", "New York Times", "紐約時報"
    ],
    "5_台灣本土財經媒體": [
        "經濟日報", "聯合新聞網", "工商時報", "自由財經", "自由時報",
        "中央社", "鉅亨網", "科技新報", "風傳媒", "北美智權報", "永豐金", "財訊", "今周刊"
    ],
}

# 3. 命中維度規則（對應你的研究架構，用於自動計分）
DIMENSION_RULES = {
    "科技前沿競爭力": ["AI 代理", "實體 AI", "算力", "光刻機", "HBM", "先進製程", "先進封裝", "GPU", "semiconductor", "advanced computing", "model"],
    "晶片管制與地緣政治": ["管制", "BIS", "S.6088", "MATCH", "稀土", "走私", "遠端算力", "休戰", "制裁", "export control", "remote access", "tariff"],
    "台廠供應鏈成本價格": ["台積電", "台廠", "供應鏈", "庫存", "記憶體", "代工", "伺服器", "出貨", "成本", "資本支出", "TrendForce", "AI server"],
    "AI伺服器與光通訊財經": ["光通訊", "矽光子", "CPO", "co-packaged optics", "optical transceiver", "800G", "1.6T", "交換器", "光收發", "聯亞", "華星光", "波若威", "上詮", "光聖", "股市", "財報", "營收"],
    "具名專家與高層": ["劉佩真", "黃紹庭", "Alex Capri", "James Chai", "ISEAS", "盧特尼克", "Howard Lutnick", "貝森特", "Scott Bessent"],
}

EXPERT_TERMS = DIMENSION_RULES["具名專家與高層"]

# 用於判斷舊資料與新資料屬於哪個主軸（雙主題自動分類）
OPTICAL_TOPIC_TERMS = [
    "光通訊", "矽光子", "cpo", "co-packaged optics", "optical transceiver",
    "800g", "1.6t", "交換器", "光收發", "聯亞", "華星光", "波若威", "上詮", "光聖"
]

# ================= 資料庫初始化 =================
def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS intel_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            source TEXT,
            published TEXT,
            link TEXT UNIQUE,
            query_used TEXT,
            source_category TEXT,
            has_expert_mention INTEGER,
            fetched_at TEXT
        )
    """)
    conn.commit()
    conn.close()

# ================= 共用寫入工具 =================
def insert_item(cursor, title, source, published, link, query_used, category_str, has_expert):
    try:
        cursor.execute("""
            INSERT OR IGNORE INTO intel_items
            (title, source, published, link, query_used, source_category, has_expert_mention, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            title, source, published, link, query_used,
            category_str, has_expert, datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S")
        ))
        return cursor.rowcount > 0
    except sqlite3.Error as e:
        print(f"資料庫寫入錯誤: {e}")
        return False

# ================= 分類、雙主題判斷與自動審查計分 =================
def classify_article(title: str, source: str, summary: str):
    combined = f"{title} {source} {summary}".lower()
    matched_categories = [
        cat for cat, terms in CATEGORY_RULES.items()
        if any(t.lower() in combined for t in terms)
    ]
    has_expert = 1 if any(e.lower() in combined for e in EXPERT_TERMS) else 0
    category_str = ",".join(matched_categories) if matched_categories else "6_其他未分類"
    return category_str, has_expert

def detect_topic(title: str, query_used: str) -> str:
    """自動判斷文章屬於「中美 AI 晶片貿易」還是「AI 伺服器與光通訊」"""
    combined = f"{title} {query_used}".lower()
    if any(term in combined for term in OPTICAL_TOPIC_TERMS):
        return "AI 伺服器與光通訊"
    return "中美 AI 晶片貿易"

def evaluate_item(title: str, source: str, category_str: str, has_expert: int):
    """計算需求審查分數（0-100）與命中維度（已相容舊版英文標籤）"""
    combined = f"{title} {source}".lower()
    hit_dims = []
    score = 0

    if "0_官方一手公報(API)" in category_str or "DIRECT_API" in category_str:
        score += 50
    elif any(k in category_str for k in [
        "1_政府研究與法規", "2_機構研究報告", "3_官方媒體與文宣", "4_國際主流媒體", "5_台灣本土財經媒體",
        "GOV_REPORT", "INSTITUTION_REPORT", "OFFICIAL_MEDIA", "INTL_MEDIA", "TW_MEDIA"
    ]):
        score += 40
    else:
        score += 10

    for dim_name, keywords in DIMENSION_RULES.items():
        if dim_name == "具名專家與高層":
            if has_expert or any(k.lower() in combined for k in keywords):
                hit_dims.append(dim_name)
                score += 20
        elif any(k.lower() in combined for k in keywords):
            hit_dims.append(dim_name)
            score += 20

    score = min(100, score)
    dims_str = " / ".join(hit_dims) if hit_dims else "一般關聯"
    is_qualified = score >= 60
    return score, is_qualified, dims_str

def parse_timestamp(pub_str: str) -> int:
    """將各類日期格式統一轉成 Unix Timestamp，供前端精準排序"""
    if not pub_str:
        return 0
    try:
        if len(pub_str) == 10 and pub_str[4] == "-" and pub_str[7] == "-":
            return int(datetime.strptime(pub_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        from email.utils import parsedate_to_datetime
        return int(parsedate_to_datetime(pub_str).timestamp())
    except Exception:
        return 0

# ================= 獨立模組：政府官方 API 直連 =================
def fetch_gov_direct_api():
    print(f"[{datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')}] 執行 fetch_gov_direct_api()...")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    new_count = 0

    api_url = "https://www.federalregister.gov/api/v1/documents.json"
    params = {
        "conditions[agencies][]": "industry-and-security-bureau",
        "conditions[term]": "semiconductor OR \"export control\" OR \"advanced computing\"",
        "per_page": 20,
        "order": "newest",
    }
    headers = {"User-Agent": "AI-Chip-Intel-Monitor/4.0 (personal-research-script)"}

    try:
        resp = requests.get(api_url, params=params, headers=headers, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        results = resp.json().get("results", [])

        for doc in results:
            title = doc.get("title", "").strip()
            doc_type = doc.get("type", "Notice")
            published = doc.get("publication_date", "")
            link = doc.get("html_url", "")
            abstract = doc.get("abstract") or ""
            full_title = f"[{doc_type}] {title}"
            if not link:
                continue

            _, has_expert = classify_article(full_title, "Federal Register (BIS)", abstract)
            if insert_item(
                cursor=cursor,
                title=full_title,
                source="美國聯邦公報 / BIS",
                published=published,
                link=link,
                query_used="BIS_DIRECT_API",
                category_str="0_官方一手公報(API)",
                has_expert=has_expert
            ):
                new_count += 1

    except requests.RequestException as e:
        print(f"[警告] Federal Register API 連線失敗: {e}")

    conn.commit()
    conn.close()
    print(f"官方 API 完成！新增 {new_count} 筆一手公報。")
    return new_count

# ================= Google News RSS 模組 =================
def fetch_rss_news():
    print(f"[{datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')}] 執行 Google News RSS 雙主題模組...")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    new_count = 0

    for item in KEYWORDS:
        q = item["q"]
        rss_url = (
            f"https://news.google.com/rss/search?q={quote(q)}"
            f"&hl={item['lang']}&gl={item['gl']}&ceid={item['ceid']}"
        )
        feed = feedparser.parse(rss_url)

        for entry in feed.entries:
            title = entry.get("title", "")
            link = entry.get("link", "")
            published = entry.get("published", "")
            source = entry.get("source", {}).get("title", "—")
            summary = entry.get("summary", "")

            category_str, has_expert = classify_article(title, source, summary)
            if category_str == "6_其他未分類" and has_expert == 0:
                continue

            if insert_item(cursor, title, source, published, link, q, category_str, has_expert):
                new_count += 1

        time.sleep(2)

    conn.commit()
    conn.close()
    print(f"RSS 雙主題模組完成！新增 {new_count} 筆分類情資。")
    return new_count

# ================= 匯出 CSV =================
def export_to_csv():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT published, source_category, has_expert_mention, source, title, query_used, link, fetched_at
        FROM intel_items ORDER BY id DESC
    """)
    rows = cursor.fetchall()
    conn.close()

    with open(CSV_FILE, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["主題主軸", "發布時間", "資料類別", "提及專家(1/0)", "來源", "標題", "檢索來源", "連結", "抓取時間"])
        for published, source_category, has_expert, source, title, query_used, link, fetched_at in rows:
            topic = detect_topic(title or "", query_used or "")
            writer.writerow([topic, published, source_category, has_expert, source, title, query_used, link, fetched_at])
    print(f"已更新匯出檔：{CSV_FILE}")

# ================= 匯出雙主題 + 可點分類 + 搜尋 + 排序 + 一鍵匯出 CSV 網頁 =================
def export_to_html():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT published, source_category, has_expert_mention, source, title, query_used, link
        FROM intel_items ORDER BY id DESC LIMIT 600
    """)
    rows = cursor.fetchall()
    conn.close()

    total_count = len(rows)
    qualified_count = 0
    cat_counts = {}
    topic_counts = {"中美 AI 晶片貿易": 0, "AI 伺服器與光通訊": 0}
    tbody_rows = []

    for published, cat_str, expert, source, title, query_used, link in rows:
        primary_cat = (cat_str or "6_其他未分類").split(",")[0]
        cat_counts[primary_cat] = cat_counts.get(primary_cat, 0) + 1

        topic = detect_topic(title or "", query_used or "")
        topic_counts[topic] = topic_counts.get(topic, 0) + 1
        topic_class = "topic-optical" if topic == "AI 伺服器與光通訊" else "topic-chip"

        score, is_qualified, dims_str = evaluate_item(title or "", source or "", cat_str or "", expert or 0)
        ts = parse_timestamp(published or "")

        if is_qualified:
            qualified_count += 1
            review_html = f'<span class="ok">✅ 符合需求({score}分)</span>'
        else:
            review_html = f'<span class="pending">⚠️ 待覆核({score}分)</span>'

        safe_topic = html.escape(topic)
        safe_cat = html.escape(primary_cat)
        safe_title = html.escape(title or "")
        safe_source = html.escape(source or "—")
        safe_dims = html.escape(dims_str)
        safe_pub = html.escape(published or "—")
        safe_link = html.escape(link or "#")

        tbody_rows.append(f"""
        <tr data-topic="{safe_topic}" data-qualified="{'1' if is_qualified else '0'}" data-cat="{safe_cat}" data-score="{score}" data-ts="{ts}">
          <td class="col-topic"><span class="topic-badge {topic_class}">{safe_topic}</span></td>
          <td class="col-cat"><a href="#cat-{safe_cat}" class="cat-link" onclick="selectCategory('{safe_cat}'); return false;"><strong>{safe_cat}</strong></a></td>
          <td class="col-review">{review_html}</td>
          <td class="col-title">{safe_title}</td>
          <td class="col-source">{safe_source}</td>
          <td class="col-dims">{safe_dims}</td>
          <td class="col-date">{safe_pub}</td>
          <td class="col-link"><a href="{safe_link}" target="_blank" rel="noopener">點此驗證 🔗</a></td>
        </tr>
        """)

    dist_links = [
        f'<a href="#ALL" class="dist-link active" data-cat="ALL" onclick="selectCategory(\'ALL\'); return false;">全部 ({total_count})</a>'
    ]
    for k, v in sorted(cat_counts.items()):
        safe_k = html.escape(k)
        dist_links.append(
            f'<a href="#cat-{safe_k}" class="dist-link" data-cat="{safe_k}" onclick="selectCategory(\'{safe_k}\'); return false;">{safe_k}：{v}</a>'
        )
    dist_html = " ｜ ".join(dist_links)
    updated_time = datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S")

    page_html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>AI 晶片貿易與光通訊財經：雙主題自動搜爬驗證清單</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", sans-serif; background: #ffffff; color: #1f2937; margin: 0; padding: 24px 28px; line-height: 1.5; }}
    h1 {{ font-size: 24px; margin: 0 0 10px; color: #111827; }}
    .meta-line {{ font-size: 13.5px; color: #4b5563; margin-bottom: 8px; }}
    .topic-bar {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }}
    .topic-btn {{ padding: 8px 16px; border: 1px solid #cbd5e1; background: #f8fafc; border-radius: 999px; cursor: pointer; font-size: 13.5px; font-weight: 600; color: #1e293b; }}
    .topic-btn.active {{ background: #0f172a; color: #ffffff; border-color: #0f172a; }}
    .topic-badge {{ display: inline-block; padding: 3px 8px; border-radius: 6px; font-size: 12px; font-weight: 600; white-space: nowrap; }}
    .topic-chip {{ background: #dbeafe; color: #1e40af; }}
    .topic-optical {{ background: #ccfbf1; color: #0f766e; }}
    .dist-bar {{ line-height: 1.9; }}
    .dist-link {{ color: #2563eb; text-decoration: none; font-weight: 500; padding: 2px 6px; border-radius: 4px; }}
    .dist-link:hover {{ background: #eff6ff; text-decoration: underline; }}
    .dist-link.active {{ background: #1e293b; color: #ffffff; text-decoration: none; font-weight: 600; }}
    .controls {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 14px 0 12px; }}
    .controls input {{ flex: 1; min-width: 220px; padding: 8px 12px; border: 1px solid #d1d5db; border-radius: 6px; font-size: 13.5px; }}
    .controls select {{ padding: 7px 10px; border: 1px solid #d1d5db; border-radius: 6px; font-size: 13px; background: #ffffff; color: #1f2937; cursor: pointer; }}
    .controls button {{ padding: 7px 14px; border: 1px solid #d1d5db; background: #f9fafb; border-radius: 6px; cursor: pointer; font-size: 13px; color: #1f2937; }}
    .controls button.active {{ background: #1e293b; color: #fff; border-color: #1e293b; }}
    .controls button.export-btn {{ background: #15803d; color: #ffffff; border-color: #15803d; font-weight: 600; }}
    .controls button.export-btn:hover {{ background: #166534; }}
    .status-bar {{ font-size: 13px; color: #374151; margin-bottom: 10px; }}
    .table-wrap {{ overflow-x: auto; border: 1px solid #e5e7eb; border-radius: 6px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13.5px; }}
    thead th {{ background: #1e293b; color: #ffffff; text-align: left; padding: 12px 10px; font-weight: 600; border-right: 1px solid #334155; white-space: nowrap; }}
    thead th:last-child {{ border-right: none; }}
    tbody td {{ padding: 12px 10px; border-bottom: 1px solid #e5e7eb; border-right: 1px solid #e5e7eb; vertical-align: top; }}
    tbody td:last-child {{ border-right: none; }}
    tbody tr:hover {{ background: #f8fafc; }}
    .col-topic {{ width: 145px; }}
    .col-cat {{ width: 150px; }}
    .cat-link {{ color: #1d4ed8; text-decoration: none; }}
    .cat-link:hover {{ text-decoration: underline; }}
    .col-review {{ width: 115px; }}
    .col-title {{ min-width: 240px; }}
    .col-source {{ width: 140px; }}
    .col-dims {{ width: 190px; color: #374151; }}
    .col-date {{ width: 145px; color: #4b5563; font-size: 12.5px; }}
    .col-link {{ width: 95px; white-space: nowrap; }}
    .ok {{ color: #166534; font-weight: 600; }}
    .pending {{ color: #9a3412; font-weight: 500; }}
    a {{ color: #2563eb; text-decoration: none; font-weight: 600; }}
    a:hover {{ text-decoration: underline; }}
  </style>
</head>
<body>
  <h1>AI 晶片貿易與光通訊財經：雙主題自動搜爬驗證清單</h1>
  <div class="meta-line">最後更新：{updated_time} (台灣時間) ｜ 累計資料：{total_count} 筆 ｜ 符合需求：{qualified_count} 筆</div>

  <div class="topic-bar">
    <button class="topic-btn active" onclick="setTopic('ALL', this)">全部主題 ({total_count})</button>
    <button class="topic-btn" onclick="setTopic('中美 AI 晶片貿易', this)">中美 AI 晶片貿易 ({topic_counts.get('中美 AI 晶片貿易', 0)})</button>
    <button class="topic-btn" onclick="setTopic('AI 伺服器與光通訊', this)">AI 伺服器與光通訊 ({topic_counts.get('AI 伺服器與光通訊', 0)})</button>
  </div>

  <div class="meta-line dist-bar">各類分布（點擊分類只看該區塊）：{dist_html}</div>

  <div class="controls">
    <input type="text" id="search" placeholder="搜尋標題、來源或命中維度（例如：BIS、CPO、矽光子、台積電）..." oninput="applyFilter()">
    <select id="sort-select" onchange="applySort()" aria-label="排序方式">
      <option value="TIME">🕒 按時間排序（最新優先）</option>
      <option value="SCORE">⭐ 按關聯度排序（分數高優先）</option>
    </select>
    <button class="active" id="btn-all" onclick="setMode('ALL', this)">顯示全部</button>
    <button id="btn-qual" onclick="setMode('QUALIFIED', this)">只看符合需求（≥60分）</button>
    <button class="export-btn" onclick="exportVisibleToCSV()">📥 一鍵匯出 CSV（Excel）</button>
  </div>

  <div class="status-bar" id="status-bar">目前檢視：<strong>全部主題 / 全部資料</strong>｜排序：按時間排序（共 {total_count} 筆）</div>

  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>主題主軸</th>
          <th>資料類別</th>
          <th>需求審查</th>
          <th>標題</th>
          <th>來源</th>
          <th>命中維度</th>
          <th>發布時間</th>
          <th>人工驗證</th>
        </tr>
      </thead>
      <tbody id="tbody">
        {''.join(tbody_rows)}
      </tbody>
    </table>
  </div>

  <script>
    let mode = 'ALL';
    let currentCat = 'ALL';
    let currentTopic = 'ALL';

    function setTopic(newTopic, btn) {{
      currentTopic = newTopic;
      document.querySelectorAll('.topic-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      applyFilter();
    }}

    function setMode(newMode, btn) {{
      mode = newMode;
      document.querySelectorAll('#btn-all, #btn-qual').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      applyFilter();
    }}

    function selectCategory(cat) {{
      currentCat = cat;
      document.querySelectorAll('.dist-link').forEach(link => {{
        link.classList.toggle('active', link.getAttribute('data-cat') === cat);
      }});
      applyFilter();
      document.querySelector('.table-wrap').scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    }}

    function applySort() {{
      const sortBy = document.getElementById('sort-select').value;
      const tbody = document.getElementById('tbody');
      const rows = Array.from(tbody.querySelectorAll('tr'));

      rows.sort((a, b) => {{
        const tsA = parseInt(a.getAttribute('data-ts') || '0', 10);
        const tsB = parseInt(b.getAttribute('data-ts') || '0', 10);
        const scoreA = parseInt(a.getAttribute('data-score') || '0', 10);
        const scoreB = parseInt(b.getAttribute('data-score') || '0', 10);

        if (sortBy === 'SCORE') {{
          if (scoreB !== scoreA) return scoreB - scoreA;
          return tsB - tsA;
        }} else {{
          if (tsB !== tsA) return tsB - tsA;
          return scoreB - scoreA;
        }}
      }});

      rows.forEach(tr => tbody.appendChild(tr));
      applyFilter();
    }}

    function applyFilter() {{
      const q = document.getElementById('search').value.toLowerCase();
      const sortBy = document.getElementById('sort-select').value;
      let visibleCount = 0;

      document.querySelectorAll('#tbody tr').forEach(tr => {{
        const topic = tr.getAttribute('data-topic');
        const qual = tr.getAttribute('data-qualified');
        const cat = tr.getAttribute('data-cat');
        const text = tr.innerText.toLowerCase();

        const matchTopic = (currentTopic === 'ALL') || (topic === currentTopic);
        const matchMode = (mode === 'ALL') || (mode === 'QUALIFIED' && qual === '1');
        const matchCat = (currentCat === 'ALL') || (cat === currentCat);
        const matchText = !q || text.includes(q);

        const show = matchTopic && matchMode && matchCat && matchText;
        tr.style.display = show ? '' : 'none';
        if (show) visibleCount++;
      }});

      const topicLabel = (currentTopic === 'ALL') ? '全部主題' : currentTopic;
      const catLabel = (currentCat === 'ALL') ? '全部資料' : currentCat;
      const sortLabel = (sortBy === 'SCORE') ? '按關聯度排序' : '按時間排序';
      const modeLabel = (mode === 'QUALIFIED') ? '（僅符合需求 ≥60分）' : '';
      const qLabel = q ? `｜搜尋：「${{q}}」` : '';
      document.getElementById('status-bar').innerHTML =
        `目前檢視：<strong>${{topicLabel}} / ${{catLabel}}</strong>｜排序：${{sortLabel}} ${{modeLabel}}${{qLabel}}（顯示 ${{visibleCount}} 筆）`;
    }}

    function csvEscape(str) {{
      const s = (str || '').replace(/\\r?\\n/g, ' ').replace(/"/g, '""');
      return `"${{s}}"`;
    }}

    function exportVisibleToCSV() {{
      const rows = [["主題主軸", "資料類別", "需求審查", "標題", "來源", "命中維度", "發布時間", "原始連結"]];
      let count = 0;

      document.querySelectorAll('#tbody tr').forEach(tr => {{
        if (tr.style.display === 'none') return;
        const tds = tr.querySelectorAll('td');
        const linkEl = tds[7].querySelector('a');
        rows.push([
          tds[0].innerText.trim(),
          tds[1].innerText.trim(),
          tds[2].innerText.trim(),
          tds[3].innerText.trim(),
          tds[4].innerText.trim(),
          tds[5].innerText.trim(),
          tds[6].innerText.trim(),
          linkEl ? linkEl.href : ''
        ]);
        count++;
      }});

      if (count === 0) {{
        alert('目前畫面沒有可匯出的資料，請先調整搜尋或分類條件。');
        return;
      }}

      const csvContent = '\\uFEFF' + rows.map(r => r.map(csvEscape).join(',')).join('\\r\\n');
      const blob = new Blob([csvContent], {{ type: 'text/csv;charset=utf-8;' }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      const dateStr = new Date().toISOString().slice(0, 10);
      const topicTag = (currentTopic === 'ALL') ? '雙主題' : currentTopic;
      const catTag = (currentCat === 'ALL') ? '全部' : currentCat;
      const sortTag = (document.getElementById('sort-select').value === 'SCORE') ? '關聯度' : '時間';
      a.href = url;
      a.download = `AI情報_${{topicTag}}_${{catTag}}_${{sortTag}}_${{dateStr}}.csv`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }}

    applySort();
  </script>
</body>
</html>"""

    with open(HTML_FILE, "w", encoding="utf-8") as f:
        f.write(page_html)
    print(f"已更新驗證清單網頁：{HTML_FILE}")

# ================= 主任務（GitHub Actions 單次執行） =================
def run_all_jobs():
    gov_new = fetch_gov_direct_api()
    rss_new = fetch_rss_news()
    if (gov_new + rss_new) > 0:
        export_to_csv()
    export_to_html()

if __name__ == "__main__":
    init_db()
    run_all_jobs()
