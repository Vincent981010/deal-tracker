import json, re, hashlib, pathlib, calendar
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin

import feedparser, requests
from bs4 import BeautifulSoup

ROOT = pathlib.Path(__file__).parent
OUT = ROOT / "data" / "deals.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (personal deal tracker)"}
MAX_AGE_DAYS = 14
MAX_KEEP = 1500


def make_id(url):
    return hashlib.md5(url.encode()).hexdigest()[:12]


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def passes(title, src):
    low = title.lower()
    inc, exc = src.get("include", []), src.get("exclude", [])
    if inc and not any(k.lower() in low for k in inc):
        return False
    return not any(k.lower() in low for k in exc)


def matches(word, low):
    """英文關鍵字採整字比對（避免 Apple 命中 pineapple），中文用子字串比對。"""
    w = word.lower()
    if word.isascii():
        return re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", low) is not None
    return w in low


def classify(title, default, platforms):
    """比對標題中的平台關鍵字，回傳（分類, 平台標籤）。"""
    low, cat, tags = title.lower(), None, []
    for c, words in platforms.items():
        for w in words:
            if w not in tags and matches(w, low):
                tags.append(w)
                cat = cat or c
    return cat or default, tags[:4]


def fetch_rss(src):
    feed = feedparser.parse(src["url"], request_headers=HEADERS)
    if not feed.entries:
        raise RuntimeError("沒有取得任何項目（網址錯誤或被擋）")
    for e in feed.entries:
        t = e.get("published_parsed") or e.get("updated_parsed")
        posted = (
            datetime.fromtimestamp(calendar.timegm(t), timezone.utc).isoformat(timespec="seconds")
            if t else None
        )
        yield e.get("title", "").strip(), e.get("link", ""), posted


def fetch_html(src):
    r = requests.get(src["url"], headers=HEADERS, timeout=20)
    r.raise_for_status()
    r.encoding = r.apparent_encoding
    soup = BeautifulSoup(r.text, "html.parser")
    for el in soup.select(src["item"]):
        t = el.select_one(src["title"])
        a = el.select_one(src.get("link", "a")) or (el if el.name == "a" else None)
        if not t or not a or not a.get("href"):
            continue
        yield t.get_text(strip=True), urljoin(src["url"], a["href"]), None


def fetch_epic(src):
    r = requests.get(src["url"], headers=HEADERS, timeout=20)
    r.raise_for_status()
    for el in r.json()["data"]["Catalog"]["searchStore"]["elements"]:
        slug = (el.get("offerMappings") or [{}])[0].get("pageSlug") or el.get("productSlug")
        if not slug:
            continue
        for block in (el.get("promotions") or {}).get("promotionalOffers") or []:
            for o in block.get("promotionalOffers", []):
                if o.get("discountSetting", {}).get("discountPercentage") == 0:
                    end = (o.get("endDate") or "")[:10]
                    yield (
                        f"Epic 限時免費：{el['title']}（至 {end}）",
                        "https://store.epicgames.com/zh-Hant/p/" + slug,
                        None,
                    )
                    break


def fetch_steam_specials(src):
    r = requests.get(src["url"], headers=HEADERS, timeout=20)
    r.raise_for_status()
    for it in r.json()["specials"]["items"]:
        appid, name = it.get("id"), it.get("name")
        if not appid or not name:
            continue
        price, cur = it.get("final_price"), it.get("currency") or ""
        if price is None:
            ptxt = ""
        elif cur == "TWD":
            ptxt = f"，NT${price / 100:.0f}"
        else:
            ptxt = f"，{price / 100:.2f} {cur}"
        yield (
            f"Steam 特價：{name}（-{it.get('discount_percent', 0)}%{ptxt}）",
            f"https://store.steampowered.com/app/{appid}/",
            None,
        )


def fetch_gamerpower(src):
    r = requests.get(src["url"], headers=HEADERS, timeout=20)
    r.raise_for_status()
    for g in r.json():
        link, title = g.get("open_giveaway_url") or g.get("gamerpower_url"), g.get("title")
        if not link or not title:
            continue
        try:
            posted = datetime.strptime(g["published_date"], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc).isoformat(timespec="seconds")
        except Exception:
            posted = None
        worth = g.get("worth")
        suffix = f"，原價 {worth}" if worth and worth != "N/A" else ""
        yield f"限免：{title}{suffix}", link, posted


FETCHERS = {
    "rss": fetch_rss, "html": fetch_html, "epic": fetch_epic,
    "steam_specials": fetch_steam_specials, "gamerpower": fetch_gamerpower,
}


def main():
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    platforms = json.loads((ROOT / "platforms.json").read_text(encoding="utf-8"))
    old = {}
    if OUT.exists():
        for d in json.loads(OUT.read_text(encoding="utf-8")).get("deals", []):
            old[d["id"]] = d

    now = iso_now()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)).isoformat()
    status = []
    for src in sources:
        if src.get("enabled", True) is False:
            continue
        try:
            n, limit = 0, src.get("limit")
            for title, link, posted in FETCHERS[src["type"]](src):
                if limit and n >= limit:
                    break
                if not title or not link or not passes(title, src):
                    continue
                if posted and posted < cutoff:  # 太舊的不收
                    continue
                did = make_id(link)
                if did in old:
                    continue
                old[did] = {
                    "id": did, "platform": src["name"], "default_category": src.get("category", "其他"),
                    "region": src.get("region", "台灣"),
                    "title": title, "url": link, "posted": posted or now, "first_seen": now,
                }
                n += 1
            status.append({"name": src["name"], "ok": True, "added": n})
            print(f"[ok] {src['name']}: +{n}")
        except Exception as ex:  # 單一來源失敗不影響其他來源
            status.append({"name": src["name"], "ok": False, "error": str(ex)[:120]})
            print(f"[fail] {src['name']}: {ex}")

    deals = [d for d in old.values() if d["first_seen"] >= cutoff]
    for d in deals:  # 每次重新分類，改 platforms.json 後舊資料也會更新
        d["category"], d["tags"] = classify(d["title"], d.get("default_category", "其他"), platforms)
    deals.sort(key=lambda d: d["posted"], reverse=True)
    OUT.write_text(
        json.dumps({"updated": now, "sources": status, "deals": deals[:MAX_KEEP]}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
