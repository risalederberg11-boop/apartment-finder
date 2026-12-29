"""Apartment watcher.

Checks each site in config.json, keeps listings that pass the hard filters
(max rent, min beds, area), tags nice-to-haves (outdoor space, storage,
house, parking), and reports only listings not seen on earlier runs.

Usage:
    python apartment_watch.py            # normal run, shows only new matches
    python apartment_watch.py --all      # show every current match, new or not
    python apartment_watch.py --debug    # also print how many listings each site returned

Needs:  pip install requests beautifulsoup4
Optional (for sites that load listings with JavaScript):
        pip install playwright && playwright install chromium
"""
import csv
import json
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).parent
SEEN_FILE = HERE / "seen_listings.json"
MATCHES_CSV = HERE / "matches.csv"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
}
PRICE_RE = re.compile(r"\$\s?(\d{1,2},?\d{3})(?!\d)")
RENT_LABEL_RE = re.compile(r"\brent\b\D{0,15}?(\d{1,2},?\d{3})(?:\.\d\d)?(?!\d)", re.I)
BEDS_RE = re.compile(r"(?<![\d\-.])(\d(?:\.\d)?)\s*(?:bd|bed|beds|bedroom|bedrooms|br)\b", re.I)
BEDS_LABEL_RE = re.compile(r"\b(?:bedrooms?|beds?)\b\s*:?\s*(\d(?:\.\d)?)(?![\d,])", re.I)
BATHS_RE = re.compile(r"(?i:(?<!bedrooms )(?<!bedroom ))(?<![\d\-.])(\d(?:\.\d)?)\s*(?:ba|bath|baths|bathroom|bathrooms)\b", re.I)
BATHS_LABEL_RE = re.compile(r"\b(?:bathrooms?|baths?)\b\s*:?\s*(\d(?:\.\d{1,2})?)(?![\d,])", re.I)
SQFT_RE = re.compile(r"(?<![\d,.$])(\d,\d{3}|\d{3,4})\s*(?:sq\.?\s*ft\.?|sqft|square\s*feet|sf)(?!\w)", re.I)
SQFT_LABEL_RE = re.compile(r"\b(?:sq\.?\s*ft\.?|sqft|square\s*(?:feet|footage))(?!\w)\s*:?\s*(\d,\d{3}|\d{3,4})(?![\d,])", re.I)
MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
AVAIL_RE = re.compile(
    r"\b(?:available|avail\.?|move[\s-]*in(?:\s*date)?|date\s*available)\b\s*(?:on|from|starting)?\s*:?\s*"
    r"(now|immediately|today|"
    r"\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
    r"" + MONTHS + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*\d{4})?)",
    re.I,
)
STUDIO_RE = re.compile(r"\bstudio\b", re.I)


# ---------- fetching ----------

def fetch_html(url, use_browser=False):
    if not use_browser:
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.text
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("needs Playwright: pip install playwright && playwright install chromium")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(user_agent=HEADERS["User-Agent"])
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)  # let listing widgets finish rendering
        html = page.content()
        browser.close()
        return html


# ---------- parsing ----------

def parse_numbers(text):
    """Handles both '$2,450 / 2 Beds' and 'Bedrooms 2 ... Rent 2450.00' styles."""
    price = PRICE_RE.search(text) or RENT_LABEL_RE.search(text)
    beds = BEDS_RE.search(text) or BEDS_LABEL_RE.search(text)
    baths = BATHS_LABEL_RE.search(text) or BATHS_RE.search(text)
    sqft = SQFT_RE.search(text) or SQFT_LABEL_RE.search(text)
    avail = AVAIL_RE.search(text)
    return {
        "rent": int(price.group(1).replace(",", "")) if price else None,
        "beds": 0.0 if (not beds and STUDIO_RE.search(text)) else (float(beds.group(1)) if beds else None),
        "baths": float(baths.group(1)) if baths else None,
        "sqft": int(sqft.group(1).replace(",", "")) if sqft else None,
        "available": avail.group(1).strip().capitalize() if avail else "",
    }


def parse_appfolio(html, url):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for item in soup.select(".listing-item"):
        text = item.get_text(" ", strip=True)
        link_el = item.select_one("a[href*='/listings/detail/']")
        addr_el = item.select_one(".js-listing-address, .listing-item__address")
        out.append({
            "link": urljoin(url, link_el["href"]) if link_el else url,
            "summary": addr_el.get_text(" ", strip=True) if addr_el else text[:120],
            "text": text,
            **parse_numbers(text),
        })
    return out


def parse_generic(html, url):
    """Heuristic: a listing is the smallest page block whose text has both a
    rent and a bed count (or 'studio'). Works when labels and numbers sit in
    separate elements, e.g. <span>Rent</span><span>2150.00</span>."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header"]):
        tag.decompose()
    root = soup.body or soup

    def looks_like_listing(text):
        n = parse_numbers(text)
        return n["rent"] is not None and (n["beds"] is not None)

    candidates = []
    for el in root.find_all(True):
        text = el.get_text(" ", strip=True)
        if len(text) <= 1500 and looks_like_listing(text):
            candidates.append(el)
    cand_ids = {id(e) for e in candidates}
    # keep only the innermost blocks (no candidate inside them)
    blocks = [e for e in candidates if not any(id(d) in cand_ids for d in e.find_all(True))]

    out = []
    for b in blocks:
        text = b.get_text(" ", strip=True)
        a = (b if b.name == "a" and b.get("href") else None) \
            or b.find("a", href=re.compile(r"^(?!#|tel:|mailto:|javascript:)")) \
            or b.find_parent("a", href=True)
        link = urljoin(url, a["href"]) if a else url
        out.append({"link": link, "summary": text[:140], "text": text, **parse_numbers(text)})
    return out


# ---------- filtering ----------

def in_area(text, c):
    t = text.lower()
    return any(a in t for a in c["areas"]) or any(z in t for z in c["area_zip_codes"])


def passes_hard_filters(l, c, site):
    if l["rent"] is None or l["rent"] > c["max_rent"]:
        return False
    if l["beds"] is not None and l["beds"] < c["min_beds"]:
        return False
    if l["beds"] is None and l["rent"] is not None:
        pass  # bed count unknown: keep it so a human can check
    area_text = l["text"] + " " + site.get("assume_area", "")
    return in_area(area_text, c)


def nice_to_have_tags(text, c):
    t = text.lower()
    return [name for name, words in c["nice_to_have"].items() if any(w in t for w in words)]


def detail_text(link, use_browser):
    try:
        html = fetch_html(link, use_browser)
        return BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    except Exception:
        return ""


# ---------- main ----------

def main():
    show_all = "--all" in sys.argv
    debug = "--debug" in sys.argv
    config = json.loads((HERE / "config.json").read_text())
    c = config["criteria"]
    seen = set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()
    first_run = not SEEN_FILE.exists()

    results, problems = [], []
    for site in config["sites"]:
        parser = parse_appfolio if site["type"] == "appfolio" else parse_generic
        use_browser = site.get("browser", False)
        try:
            listings = parser(fetch_html(site["url"], use_browser), site["url"])
            if not listings and not use_browser:
                # page may build its listings with JavaScript; try a real browser
                try:
                    use_browser = True
                    listings = parser(fetch_html(site["url"], True), site["url"])
                except RuntimeError as e:
                    problems.append(f"{site['name']}: found 0 listings without a browser; {e}")
                    continue
        except Exception as e:
            problems.append(f"{site['name']}: {e}")
            continue

        if debug:
            print(f"[debug] {site['name']}: {len(listings)} listings parsed")
        if not listings:
            problems.append(f"{site['name']}: 0 listings found (page layout may have changed; check by hand)")

        for l in listings:
            key = f"{l['link']}|{l['rent']}|{l['summary'][:60]}"
            is_new = key not in seen
            seen.add(key)
            if not passes_hard_filters(l, c, site) or not (is_new or show_all):
                continue
            text = l["text"]
            if config.get("check_detail_pages") and l["link"] != site["url"]:
                dtext = detail_text(l["link"], use_browser)
                text += " " + dtext
                extra = parse_numbers(dtext)
                l["sqft"] = l.get("sqft") or extra["sqft"]
                l["available"] = l.get("available") or extra["available"]
                time.sleep(1)
            l["tags"] = nice_to_have_tags(text, c)
            l["site"] = site["name"]
            results.append(l)
        time.sleep(2)

    SEEN_FILE.write_text(json.dumps(sorted(seen)))

    # rank: outdoor/storage first, then house, then parking, then price
    def score(l):
        t = l["tags"]
        return (-(("outdoor space" in t) or ("storage" in t)), -("house" in t), -("parking" in t), l["rent"] or 0)
    results.sort(key=score)

    if first_run and not show_all:
        print("First run: current listings saved as a baseline.")
        print("Matches that exist right now are shown below; after today, only new ones appear.\n")

    if results:
        print(f"{len(results)} match(es):\n")
        for l in results:
            beds = "?" if l["beds"] is None else ("studio" if l["beds"] == 0 else f"{l['beds']:g} bd")
            tags = ", ".join(l["tags"]) or "none found (check listing)"
            sq = f" | {l['sqft']:,} sq ft" if l.get("sqft") else ""
            sq += f" | available {l['available']}" if l.get("available") else ""
            print(f"- {l['site']}: ${l['rent']:,} | {beds}{sq}\n  {l['summary']}\n  Has: {tags}\n  {l['link']}\n")
        new_file = not MATCHES_CSV.exists()
        with MATCHES_CSV.open("a", newline="") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(["date", "site", "rent", "beds", "baths", "sqft", "available", "has", "summary", "link"])
            for l in results:
                w.writerow([date.today(), l["site"], l["rent"], l["beds"], l["baths"], l.get("sqft"), l.get("available"),
                            "; ".join(l["tags"]), l["summary"], l["link"]])
    else:
        print("No new matches today.")

    if problems:
        print("\nSites to check by hand:")
        for p in problems:
            print(f"- {p}")
    print("\nAlso check Zillow and HotPads saved-search email alerts.")


if __name__ == "__main__":
    main()
