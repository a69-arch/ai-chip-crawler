import csv
import sqlite3
import time
from datetime import datetime
from urllib.parse import quote
import feedparser
import requests

# ================= 設定區 =================
DB_FILE = "ai_chip_intel_v3.db"
CSV_FILE = "ai_chip_intel_v3_export.csv"
REQUEST_TIMEOUT = 15

# 1. 中英文雙軌搜尋關鍵字（Google News RSS）
KEYWORDS = [
    {"q": "中美 AI 晶片 管制", "lang": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"},
    {"q": "S.6088 Export Controls Modernization Act", "lang": "en-US", "gl": "US", "ceid": "US:en"},
    {"q": "TrendForce AI server export control", "lang": "en-US", "gl": "US", "ceid": "US:en"},
    {"q": "中國 商務部 外交部 晶片 管制", "lang": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"},
    {"q": "BIS AI chip remote access rule", "lang": "en-US", "gl": "US", "ceid": "US:en"},
]

# 2. 六大來源分類規則
CATEGORY_RULES = {
    "GOV_REPORT": [
        "bis.doc.gov", "congress.gov", "商務部", "經濟部", "國科會", "財政部",
        "Federal Register", "S.6088", "IFR", "ART協定", "Export Controls Modernization"
    ],
    "INSTITUTION_REPORT": [
        "TrendForce", "集邦", "IDC", "SemiAnalysis", "台經院", "工研院",
        "Center for Technology", "CTS", "研究報告", "研究處", "CRS", "CSIS"
    ],
    "OFFICIAL_MEDIA": [
        "新華社", "環球時報", "人民日報", "外交部發言人", "商務部發言人",
        "中國半導體行業協會", "White House", "Xinhua", "Global Times"
    ],
    "INTL_MEDIA": [
        "BBC", "Reuters", "路透", "Bloomberg", "彭博", "Financial Times",
        "Wall Street Journal", "華爾街日報", "New York Times", "紐約時報"
    ],
    "TW_MEDIA": [
        "經濟日報", "聯合新聞網", "工商時報", "自由財經", "自由時報",
        "中央社", "鉅亨網", "科技新報", "風傳媒", "北美智權報", "永豐金"
    ],
}

EXPERT_TERMS = [
    "劉佩真", "黃紹庭", "Alex Capri", "James Chai", "ISEAS",
    "盧特尼克", "Howard Lutnick", "貝森特", "Scott Bessent"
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
            category_str, has_expert, datetime.now().isoformat()
        ))
        return cursor.rowcount > 0
    except sqlite3.Error as e:
        print(f"資料庫寫入錯誤: {e}")
        return False

# ================= 分類與驗證 =================
def classify_article(title: str, source: str, summary: str):
    combined = f"{title} {source} {summary}".lower()
    matched_categories = [
        cat for cat, terms in CATEGORY_RULES.items()
        if any(t.lower() in combined for t in terms)
    ]
    has_expert = 1 if any(e.lower() in combined for e in EXPERT_TERMS) else 0
    category_str = ",".join(matched_categories) if matched_categories else "UNCLASSIFIED"
    return category_str, has_expert

# ================= 獨立模組：政府官方 API 直連 =================
def fetch_gov_direct_api():
    """
    直接呼叫美國聯邦公報（Federal Register）官方免費 JSON API，
    鎖定 BIS（美國商務部工業暨安全局）發布的半導體與出口管制文件。
    """
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 執行 fetch_gov_direct_api()...")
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
    headers = {
        "User-Agent": "AI-Chip-Intel-Monitor/3.0 (personal-research-script)"
    }

    try:
        resp = requests.get(api_url, params=params, headers=headers, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])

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
                source="U.S. Federal Register / BIS",
                published=published,
                link=link,
                query_used="BIS_DIRECT_API",
                category_str="GOV_REPORT,DIRECT_API",
                has_expert=has_expert
            ):
                new_count += 1

    except requests.RequestException as e:
        print(f"[警告] Federal Register API 連線失敗（不影響其他模組）: {e}")

    conn.commit()
    conn.close()
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 官方 API 完成！新增 {new_count} 筆一手公報。")
    return new_count

# ================= 原本 RSS 新聞與機構模組 =================
def fetch_rss_news():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 執行 Google News RSS 模組...")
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
            source = entry.get("source", {}).get("title", "未知來源")
            summary = entry.get("summary", "")

            category_str, has_expert = classify_article(title, source, summary)
            if category_str == "UNCLASSIFIED" and has_expert == 0:
                continue

            if insert_item(cursor, title, source, published, link, q, category_str, has_expert):
                new_count += 1

        time.sleep(2)

    conn.commit()
    conn.close()
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] RSS 模組完成！新增 {new_count} 筆分類情資。")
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
        writer.writerow(["發布時間", "來源分類標籤", "提及專家/高層(1/0)", "媒體/機構來源", "標題", "檢索來源", "連結", "抓取時間"])
        writer.writerows(rows)
    print(f"已更新匯出檔：{CSV_FILE}")

# ================= 主任務（GitHub Actions 單次執行） =================
def run_all_jobs():
    gov_new = fetch_gov_direct_api()
    rss_new = fetch_rss_news()
    if (gov_new + rss_new) > 0:
        export_to_csv()

if __name__ == "__main__":
    init_db()
    run_all_jobs()
