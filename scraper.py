import json, hashlib, pathlib, calendar
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin

import feedparser, requests
from bs4 import BeautifulSoup

ROOT = pathlib.Path(__file__).parent
OUT = ROOT / "data" / "deals.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (personal deal tracker)"}
MAX_AGE_DAYS = 14
MAX_KEEP = 800


def make_id(url):
    return hashlib.md5(url.encode()).hexdigest()[:12]


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def passes(title, src):
    inc, exc = src.get("include", []), src.get("exclude", [])
    if inc and not any(k.lower() in title.lower() for k in inc):
        return False
    return not any(k.lower() in title.lower() for k in exc)


def classify(title, default, platforms):
    """比對標題中的平台關鍵字，回傳（分類, 平台標籤）。"""
    low, cat, tags = title.lower(), None, []
    for c, words in platforms.items():
        for w in words:
            if w.lower() in low and w not in tags:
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


FETCHERS = {"rss": fetch_rss, "html": fetch_html, "epic": fetch_epic}


def main():
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    platforms = json.loads((ROOT / "platforms.json").read_text(encoding="utf-8"))
    old = {}
    if OUT.exists():
        for d in json.loads(OUT.read_text(encoding="utf-8")).get("deals", []):
            old[d["id"]] = d

    now, status = iso_now(), []
    for src in sources:
        if src.get("enabled", True) is False:
            continue
        try:
            n = 0
            for title, link, posted in FETCHERS[src["type"]](src):
                if not title or not link or not passes(title, src):
                    continue
                did = make_id(link)
                if did in old:
                    continue
                old[did] = {
                    "id": did, "platform": src["name"], "default_category": src.get("category", "其他"),
                    "title": title, "url": link, "posted": posted or now, "first_seen": now,
                }
                n += 1
            status.append({"name": src["name"], "ok": True, "added": n})
            print(f"[ok] {src['name']}: +{n}")
        except Exception as ex:  # 單一來源失敗不影響其他來源
            status.append({"name": src["name"], "ok": False, "error": str(ex)[:120]})
            print(f"[fail] {src['name']}: {ex}")

    cutoff = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)).isoformat()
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
