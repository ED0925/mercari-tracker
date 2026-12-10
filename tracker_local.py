import asyncio
import html
import os
import random
import re
import sqlite3
import time
import webbrowser
from datetime import datetime
from typing import List, Optional

from mercapi import Mercapi
from pydantic import BaseModel, Field

# ==========================================
# 1. 30 个品牌映射（英文原名 -> 检索关键词列表）
# ==========================================
BRANDS: dict[str, list[str]] = {
    "Leilian": ["Leilian", "レリアン"],
    "FOXEY": ["FOXEY", "フォクシー"],
    "JUN ASHIDA": ["JUN ASHIDA", "ジュンアシダ", "ジュン アシダ"],
    "Guy Laroche": ["Guy Laroche", "ギラロッシュ", "ギ・ラロッシュ"],
    "Emanuel Ungaro": ["Ungaro", "Emanuel Ungaro", "ウンガロ", "エマニュエル ウンガロ"],
    "Christian Dior": ["Christian Dior", "Dior", "ディオール", "クリスチャンディオール"],
    "Céline": ["Celine", "Céline", "セリーヌ"],
    "Aquascutum": ["Aquascutum", "アクアスキュータム"],
    "Nina Ricci": ["Nina Ricci", "ニナリッチ", "ニナ リッチ"],
    "Givenchy": ["Givenchy", "ジバンシィ", "ジバンシー"],
    "Lanvin": ["Lanvin", "ランバン"],
    "Leonard Paris": ["LEONARD", "Leonard", "レオナール"],
    "Louis Féraud": ["Louis Feraud", "Louis Féraud", "フェロー", "ルイフェロー"],
    "Yves Saint Laurent": ["Saint Laurent", "Yves Saint Laurent", "サンローラン", "イヴサンローラン"],
    "Christian Lacroix": ["Christian Lacroix", "Lacroix", "ラクロワ", "クリスチャンラクロワ"],
    "Pierre Balmain": ["BALMAIN", "Pierre Balmain", "バルマン", "ピエールバルマン"],
    "Jean-Louis Scherrer": ["Scherrer", "Jean-Louis Scherrer", "シェレル", "ジャンルイシェレル"],
    "Courrèges": ["Courreges", "Courrèges", "クレージュ"],
    "Chloé": ["Chloe", "Chloé", "クロエ"],
    "Valentino Garavani": ["VALENTINO", "Valentino Garavani", "ヴァレンティノ", "バレンチノ"],
    "Giorgio Armani": ["Giorgio Armani", "Armani", "アルマーニ", "ジョルジオアルマーニ"],
    "Max Mara": ["Max Mara", "マックスマーラ"],
    "Loro Piana": ["Loro Piana", "ロロピアーナ"],
    "Fendi": ["Fendi", "フェンディ"],
    "Schiaparelli": ["Schiaparelli", "スキャパレリ"],
    "Pierre Cardin": ["Pierre Cardin", "ピエールカルダン", "ピエール カルダン"],
    "Thierry Mugler": ["Mugler", "Thierry Mugler", "ミュグレー", "ティエリーミュグレー"],
    "Jean Patou": ["Jean Patou", "Patou", "パトゥ", "ジャンパトゥ"],
    "Mila Schön": ["Mila Schon", "Mila Schön", "ミラショーン", "ミラ ショーン"],
    "Jean Paul Gaultier": ["Jean Paul Gaultier", "Gaultier", "ゴルチエ", "ジャンポールゴルチエ"],
}


class BuyerEvaluation(BaseModel):
    keep: bool
    size_tier: str  # LL_OR_ABOVE / L_OR_EQUIVALENT / REJECT
    detected_size: str
    category: str
    flaws: List[str]
    reason: str


class CandidateItem(BaseModel):
    item_id: str
    brand: str
    keyword_used: str
    title: str
    price_jpy: int
    description: str = ""
    image_url: Optional[str] = None
    url: str


def log(msg: str) -> None:
    print(msg, flush=True)


# ==========================================
# 2. 本地 SQLite 去重存储
# ==========================================
def init_db(db_path: str = "mercari_local_seen.db") -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_items (
            item_id TEXT PRIMARY KEY,
            brand TEXT,
            title TEXT,
            price INTEGER,
            first_seen_at TEXT
        )
        """
    )
    conn.commit()
    return conn


def is_seen(conn: sqlite3.Connection, item_id: str) -> bool:
    cur = conn.execute("SELECT 1 FROM seen_items WHERE item_id = ?", (item_id,))
    return cur.fetchone() is not None


def mark_seen(conn: sqlite3.Connection, item_id: str, brand: str, title: str, price: int) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO seen_items (item_id, brand, title, price, first_seen_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (item_id, brand, title, price, datetime.now().isoformat()),
    )
    conn.commit()


# ==========================================
# 3. Mercapi 抓取封装（限定女装分类 + 新着顺 + 在售）
# ==========================================
def _extract_attr(obj: object, names: List[str], default=None):
    for name in names:
        if isinstance(obj, dict) and name in obj and obj[name] is not None:
            return obj[name]
        if hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


WOMENS_CATEGORY_IDS = [1]


async def _fetch_recent_async(brand: str, keyword: str, limit: int = 12) -> List[CandidateItem]:
    api = Mercapi()
    sort_val = getattr(getattr(api, "Sort", None), "CREATED_TIME", "created_time")
    status_val = getattr(getattr(api, "Status", None), "ON_SALE", "on_sale")

    try:
        results = await asyncio.wait_for(
            api.search(
                keyword,
                sort=sort_val,
                status=status_val,
                categories=WOMENS_CATEGORY_IDS,
            ),
            timeout=20,
        )
    except TypeError:
        try:
            results = await asyncio.wait_for(
                api.search(keyword, sort=sort_val, status=status_val),
                timeout=20,
            )
        except TypeError:
            results = await asyncio.wait_for(api.search(keyword), timeout=20)

    raw_items = _extract_attr(results, ["items", "data", "results"], results)
    if raw_items is None:
        return []

    parsed: List[CandidateItem] = []
    for raw in list(raw_items)[:limit]:
        item_id = str(_extract_attr(raw, ["id_", "id", "item_id", "itemId"], "")).strip()
        if not item_id:
            continue
        title = str(_extract_attr(raw, ["name", "title"], "")).strip()
        price = int(_extract_attr(raw, ["price", "price_jpy"], 0) or 0)
        desc = str(_extract_attr(raw, ["description"], "") or "")

        photos = _extract_attr(raw, ["photos", "thumbnails", "images"], [])
        img_url = None
        if isinstance(photos, (list, tuple)) and len(photos) > 0:
            first = photos[0]
            img_url = first if isinstance(first, str) else _extract_attr(first, ["url", "src", "uri"], None)

        if (not desc or not img_url) and hasattr(api, "item"):
            try:
                detail = await asyncio.wait_for(api.item(item_id), timeout=12)
                if not desc:
                    desc = str(_extract_attr(detail, ["description"], "") or "")
                if not img_url:
                    d_photos = _extract_attr(detail, ["photos", "thumbnails", "images"], [])
                    if isinstance(d_photos, (list, tuple)) and len(d_photos) > 0:
                        first_d = d_photos[0]
                        img_url = first_d if isinstance(first_d, str) else _extract_attr(first_d, ["url", "src", "uri"], None)
            except Exception:
                pass

        parsed.append(
            CandidateItem(
                item_id=item_id,
                brand=brand,
                keyword_used=keyword,
                title=title,
                price_jpy=price,
                description=desc,
                image_url=img_url,
                url=f"https://jp.mercari.com/item/{item_id}",
            )
        )
    return parsed


def fetch_recent_items_for_keyword(brand: str, keyword: str, limit: int = 12) -> List[CandidateItem]:
    return asyncio.run(_fetch_recent_async(brand=brand, keyword=keyword, limit=limit))


# ==========================================
# 4. 精准女装大码过滤规则（仅保留明确 L / LL / 11号+ / 40+ / 身幅≥50cm）
# ==========================================
EXCLUDE_NON_APPAREL_OR_MENS = [
    # 男装线与男装词
    "メンズ", "紳士", "男性用", "mens", "men's", "homme", "オム",
    "キッズ", "子供", "ジュニア", "ベビー",
    # 配饰/鞋包/内衣/杂物
    "スカーフ", "マフラー", "ストール", "ハンカチ", "ネクタイ", "ベルト", "手袋", "グローブ", "カフス",
    "バッグ", "ショルダー", "トート", "ハンドバッグ", "リュック", "クラッチ", "財布", "お札入れ", "小銭入れ", "ポーチ",
    "イヤリング", "ピアス", "ネックレス", "ブローチ", "指輪", "リング", "バングル", "ブレスレット", "時計", "サングラス", "メガネ",
    "靴", "パンプス", "ブーツ", "スニーカー", "サンダル", "ローファー", "ミュール",
    "帽子", "ハット", "キャップ", "ニット帽", "ベレー", "アンダーシャツ", "肌着",
    "香水", "フレグランス", "コスメ", "リップ", "タオル", "食器", "カップ",
    "空箱", "保存袋", "ショップ袋", "ハンガー", "ボタンのみ",
]

APPAREL_POSITIVE_KEYWORDS = [
    "ジャケット", "コート", "ブルゾン", "ダウン", "ベスト", "ジレ", "ライダース", "トレンチ", "マウンテンパーカー",
    "トップス", "シャツ", "ブラウス", "カットソー", "tシャツ", "ポロシャツ", "チュニック",
    "ニット", "セーター", "カーディガン", "アンサンブル", "パーカー", "スウェット", "トレーナー",
    "ワンピース", "ドレス", "ジャンパースカート", "サロペット", "オールインワン",
    "スカート", "パンツ", "スラックス", "デニム", "ジーンズ", "ワイドパンツ", "キュロット",
    "スーツ", "セットアップ", "フォーマル", "礼服",
]

FLAW_KEYWORDS = [
    "シミ", "汚れ", "黄ばみ", "毛玉", "毛羽立ち", "虫食い",
    "穴", "破れ", "ほつれ", "欠品", "カビ", "匂い", "リペア", "色褪せ", "変色",
]


def evaluate_item_local_rules(item: CandidateItem) -> BuyerEvaluation:
    full_text = f"{item.title}\n{item.description}"
    lower_text = full_text.lower()

    # 1. 排除男装及非成衣
    has_ladies_tag = "レディース" in full_text or "婦人" in full_text or "ウィメンズ" in full_text
    for kw in EXCLUDE_NON_APPAREL_OR_MENS:
        if kw in lower_text:
            if kw in ("メンズ", "紳士", "男性用", "mens", "men's") and has_ladies_tag:
                continue
            return BuyerEvaluation(keep=False, size_tier="REJECT", detected_size="-", category="-", flaws=[], reason=kw)

    # 2. 必须命中成衣品类
    matched_cat = next((c for c in APPAREL_POSITIVE_KEYWORDS if c in lower_text), None)
    if not matched_cat:
        return BuyerEvaluation(keep=False, size_tier="REJECT", detected_size="-", category="-", flaws=[], reason="非成衣")

    # 3. 兼容日文紧贴数字的尺码识别（如 "スポーツ42"、"ジャケット40"、"サイズ42"、"13号"、"LL"）
    has_ll = bool(
        re.search(
            r"(?<![a-z])(ll|xl|2l|3l|xxl)(?![a-z])|13号|13\+|15号|17号|(?<!\d)(42|44|46)(?!\d)",
            lower_text,
        )
    )
    has_l = bool(
        re.search(
            r"(?<![a-z])l(?![a-z])|11号|(?<!\d)40(?!\d)",
            lower_text,
        )
    )
    has_small = bool(
        re.search(
            r"(?<![a-z])(xs|ss|s|m)(?![a-z])|[579]号|(?<!\d)(34|36|38)(?!\d)",
            lower_text,
        )
    )

    # 平铺胸围（身幅）换算
    width_match = re.search(r"身幅[^\d]{0,8}(\d{2}(?:\.\d+)?)", full_text)
    width_val = float(width_match.group(1)) if width_match else 0.0
    if width_val >= 54:
        has_ll = True
    elif width_val >= 50:
        has_l = True

    # 仅保留明确命中 LL 或 L（含等效日码/欧码/平铺≥50cm）的款式，过滤掉未标码与纯小码
    if not has_ll and not has_l:
        return BuyerEvaluation(keep=False, size_tier="REJECT", detected_size="-", category=matched_cat, flaws=[], reason="无明确L/LL线索")

    if has_small and not has_ll and width_val < 50 and "m〜l" not in lower_text and "m~l" not in lower_text:
        # 防止同时出现 S/M/38 和干扰数字 L
        if re.search(r"(?<![a-z])(xs|ss|s|m)(?![a-z])|[579]号|(?<!\d)(34|36|38)(?!\d)", item.title.lower()):
            return BuyerEvaluation(keep=False, size_tier="REJECT", detected_size="-", category=matched_cat, flaws=[], reason="标题为小码")

    found_flaws = [f for f in FLAW_KEYWORDS if f in full_text]

    if has_ll:
        tier = "LL_OR_ABOVE"
        size_desc = f"LL / 13号 / 42+（身幅 {width_val:g}cm）" if width_val > 0 else "LL / 13号 / 42+ 相当"
    else:
        tier = "L_OR_EQUIVALENT"
        size_desc = f"L / 11号 / 40（身幅 {width_val:g}cm）" if width_val > 0 else "L / 11号 / 40 相当"

    return BuyerEvaluation(
        keep=True,
        size_tier=tier,
        detected_size=size_desc,
        category=matched_cat,
        flaws=found_flaws if found_flaws else ["未见明显瑕疵词"],
        reason="匹配女装大码成衣",
    )


# ==========================================
# 5. 生成本地可视化 HTML 看板并自动打开浏览器
# ==========================================
def render_html_report(
    ll_items: list[tuple[CandidateItem, BuyerEvaluation]],
    l_items: list[tuple[CandidateItem, BuyerEvaluation]],
    start_ts: str,
    output_path: str = "/Users/ed/mercari-tracker/report.html",
) -> str:
    def render_cards(entries: list[tuple[CandidateItem, BuyerEvaluation]], badge_color: str) -> str:
        if not entries:
            return '<p class="empty">本档位暂无新增命中商品。</p>'
        cards = []
        for item, ev in entries:
            flaws_text = "、".join(ev.flaws)
            has_flaw = flaws_text != "未见明显瑕疵词"
            flaw_cls = "flaw-warn" if has_flaw else "flaw-ok"
            img_html = (
                f'<img src="{html.escape(item.image_url)}" alt="" loading="lazy">'
                if item.image_url
                else '<div class="no-img">无预览图</div>'
            )
            cards.append(
                f"""
                <a class="card" href="{html.escape(item.url)}" target="_blank" rel="noopener">
                  <div class="thumb">{img_html}</div>
                  <div class="meta">
                    <div class="top-row">
                      <span class="brand">{html.escape(item.brand)}</span>
                      <span class="price">¥{item.price_jpy:,}</span>
                    </div>
                    <div class="title">{html.escape(item.title)}</div>
                    <div class="tags">
                      <span class="tag" style="background:{badge_color}">{html.escape(ev.detected_size)}</span>
                      <span class="tag tag-cat">{html.escape(ev.category)}</span>
                    </div>
                    <div class="flaw {flaw_cls}">瑕疵：{html.escape(flaws_text)}</div>
                  </div>
                </a>
                """
            )
        return '<div class="grid">' + "\n".join(cards) + "</div>"

    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Mercari 女装大码巡检看板 - {html.escape(start_ts)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #f6f7f9; color: #1f2328; margin: 0; padding: 24px; }}
  h1 {{ font-size: 22px; margin: 0 0 6px; }}
  .sub {{ color: #57606a; font-size: 13px; margin-bottom: 24px; }}
  h2 {{ font-size: 17px; margin: 28px 0 12px; border-left: 4px solid #d97706; padding-left: 10px; }}
  h2.l-sec {{ border-left-color: #2563eb; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 16px; }}
  .card {{ display: flex; flex-direction: column; background: #fff; border-radius: 10px; overflow: hidden; text-decoration: none; color: inherit; box-shadow: 0 1px 4px rgba(0,0,0,.08); transition: transform .15s; }}
  .card:hover {{ transform: translateY(-2px); box-shadow: 0 6px 16px rgba(0,0,0,.12); }}
  .thumb {{ width: 100%; aspect-ratio: 1 / 1; background: #eee; overflow: hidden; display: flex; align-items: center; justify-content: center; }}
  .thumb img {{ width: 100%; height: 100%; object-fit: cover; }}
  .no-img {{ color: #8c959f; font-size: 13px; }}
  .meta {{ padding: 12px; display: flex; flex-direction: column; gap: 6px; }}
  .top-row {{ display: flex; justify-content: space-between; align-items: center; }}
  .brand {{ font-weight: 700; font-size: 13px; color: #111; }}
  .price {{ font-weight: 700; font-size: 15px; color: #dc2626; }}
  .title {{ font-size: 13px; line-height: 1.4; height: 2.8em; overflow: hidden; color: #333; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 2px; }}
  .tag {{ font-size: 11px; color: #fff; padding: 2px 7px; border-radius: 4px; font-weight: 600; }}
  .tag-cat {{ background: #6b7280; }}
  .flaw {{ font-size: 12px; margin-top: 2px; }}
  .flaw-warn {{ color: #b45309; font-weight: 600; }}
  .flaw-ok {{ color: #15803d; }}
  .empty {{ color: #6e7781; font-size: 14px; }}
</style>
</head>
<body>
  <h1>Mercari 女装成衣大码巡检看板</h1>
  <div class="sub">扫描时间：{html.escape(start_ts)} ｜ 优先 LL 档：{len(ll_items)} 件 ｜ 合格 L 档：{len(l_items)} 件（点击任意卡片直接跳转煤炉商品页）</div>
  <h2>⭐ 优先关注（LL / 13号 / 42欧码及以上 / 身幅 ≥ 54cm）</h2>
  {render_cards(ll_items, "#d97706")}
  <h2 class="l-sec">✅ 符合要求（L / 11号 / 40欧码 / 身幅 ≥ 50cm）</h2>
  {render_cards(l_items, "#2563eb")}
</body>
</html>"""

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(page)
    return output_path


# ==========================================
# 6. 单轮监控与每 3 小时调度
# ==========================================
def run_once(
    conn: sqlite3.Connection,
    brands_map: dict[str, list[str]] = BRANDS,
    limit_per_kw: int = 12,
) -> None:
    start_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ll_items: list[tuple[CandidateItem, BuyerEvaluation]] = []
    l_items: list[tuple[CandidateItem, BuyerEvaluation]] = []

    total_brands = len(brands_map)
    for idx, (brand, keywords) in enumerate(brands_map.items(), start=1):
        log(f"[{idx}/{total_brands}] 正在扫描女装品牌: {brand}")
        for kw in keywords:
            try:
                items = fetch_recent_items_for_keyword(brand=brand, keyword=kw, limit=limit_per_kw)
            except Exception as exc:
                log(f"  [{brand} | {kw}] 抓取失败: {exc}")
                continue

            new_count = 0
            for item in items:
                if is_seen(conn, item.item_id):
                    continue
                new_count += 1
                mark_seen(conn, item.item_id, brand, item.title, item.price_jpy)

                ev = evaluate_item_local_rules(item)
                if ev.keep:
                    if ev.size_tier == "LL_OR_ABOVE":
                        ll_items.append((item, ev))
                    else:
                        l_items.append((item, ev))

            log(f"  [{brand} | {kw}] 抓到 {len(items)} 条，新增 {new_count} 条")
            time.sleep(random.uniform(0.8, 1.8))

    html_path = render_html_report(ll_items, l_items, start_ts)
    log(f"\n✅ 巡检完成！LL档 {len(ll_items)} 件，L档 {len(l_items)} 件。")
    log(f"📄 已生成可视化看板：{html_path}\n")
    webbrowser.open(f"file://{html_path}")


def main(run_continuous: bool = False) -> None:
    conn = init_db("mercari_local_seen.db")

    if not run_continuous:
        run_once(conn)
        return

    interval_seconds = 3 * 60 * 60  # 每 3 小时
    while True:
        run_once(conn)
        log(f"本轮完成，休眠 3 小时后再次执行... 当前时间：{datetime.now().strftime('%H:%M:%S')}")
        time.sleep(interval_seconds)


if __name__ == "__main__":
    main(run_continuous=False)