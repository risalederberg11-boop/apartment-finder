"""Apartment Finder: a shareable web app.

Each friend enters their own sites and filters, clicks Search, and gets
matching listings. Settings are saved in the page link, so bookmarking
the page keeps them.

Run locally:   streamlit run streamlit_app.py
"""
import hashlib
import time

import pandas as pd
import streamlit as st
from bs4 import BeautifulSoup

from apartment_watch import fetch_html, parse_appfolio, parse_generic, parse_numbers

AMENITIES = {
    "Outdoor space": ["patio", "balcony", "yard", "deck", "outdoor", "porch", "garden", "rooftop"],
    "Storage": ["storage", "walk-in closet", "walk in closet", "garage", "shed"],
    "Parking": ["parking", "garage", "carport", "off-street", "off street", "driveway"],
    "House": ["house", "single family", "single-family", "duplex", "cottage", "townhouse", "townhome"],
    "Pets OK": ["pets allowed", "pet friendly", "pet-friendly", "cats ok", "dogs ok", "cats allowed", "dogs allowed"],
    "In-unit laundry": ["in-unit laundry", "in unit laundry", "washer/dryer", "washer and dryer", "w/d in unit"],
}

DEFAULT_SITES = """https://hobanmanagement.appfolio.com/listings
https://torreypinestemp.appfolio.com/listings
https://diamondapts.appfolio.com/listings
https://listings.cal-prop.com/RMOXtraListing/Listing
https://showmojo.com/eaf9bf40ad/l
https://delsolpm.managebuilding.com/Resident/public/rentals
https://goodlifepm.appfolio.com/listings
https://www.pennyrealty.com/san-diego-homes-for-rent
https://sunsetgold.appfolio.com/listings"""

st.set_page_config(page_title="Apartment Finder", page_icon="🏠", layout="wide")


# ---------- settings saved in the link ----------
qp = st.query_params

def qp_get(key, default):
    return qp.get(key, default)

def qp_list(key, default):
    v = qp.get(key)
    return v.split("|") if v else default


# ---------- scraping (cached so repeat searches are fast) ----------
@st.cache_data(ttl=3600, show_spinner=False)
def scrape_site(url):
    parser = parse_appfolio if "appfolio.com" in url else parse_generic
    html = fetch_html(url)
    listings = parser(html, url)
    if not listings:
        try:  # page may need a real browser (only works where Playwright is installed)
            listings = parser(fetch_html(url, use_browser=True), url)
        except Exception:
            pass
    return listings


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def page_text(url):
    try:
        return BeautifulSoup(fetch_html(url), "html.parser").get_text(" ", strip=True).lower()
    except Exception:
        return ""


def amenity_tags(text):
    t = text.lower()
    return [name for name, words in AMENITIES.items() if any(w in t for w in words)]


# ---------- sidebar: settings ----------
with st.sidebar:
    st.header("Your search")
    sites_text = st.text_area(
        "Sites to check (one link per line)",
        value=qp_get("sites", DEFAULT_SITES.replace("\n", "|")).replace("|", "\n"),
        height=180,
        help="Paste the listings page of a property manager or apartment building. "
             "AppFolio pages (name.appfolio.com/listings) work best.",
    )
    max_rent = st.number_input("Max rent ($)", min_value=0, step=50, value=int(qp_get("max_rent", 2600)))
    min_beds = st.selectbox("Min bedrooms", [0, 1, 2, 3, 4], index=int(qp_get("min_beds", 1)),
                            format_func=lambda b: "Studio+" if b == 0 else f"{b}+")
    zips = st.text_input("Zip codes (comma separated)", value=qp_get("zips", "92109, 92117, 92110, 92111"))
    areas = st.text_input("Neighborhoods (comma separated)",
                          value=qp_get("areas", "Pacific Beach, Clairemont, Bay Ho, Bay Park"),
                          help="A listing matches if it mentions any of these zip codes or neighborhoods. "
                               "Leave both blank to see everything.")
    must_have = st.multiselect("Must have", list(AMENITIES), default=qp_list("must", []),
                               help="Based on words in the listing, so double-check the listing itself.")
    check_details = st.checkbox("Look inside each listing for amenities (slower, more accurate)",
                                value=qp_get("details", "1") == "1")
    search = st.button("Search", type="primary", use_container_width=True)

    # save settings in the link so a bookmark keeps them
    st.query_params.update({
        "sites": "|".join(u.strip() for u in sites_text.splitlines() if u.strip()),
        "max_rent": str(max_rent), "min_beds": str(min_beds), "zips": zips, "areas": areas,
        "must": "|".join(must_have), "details": "1" if check_details else "0",
    })
    st.caption("Tip: bookmark this page after searching. Your settings are saved in the link.")


# ---------- main ----------
st.title("🏠 Apartment Finder")
st.write("Enter your sites and filters on the left, then click **Search**.")

if search:
    sites = [u.strip() for u in sites_text.splitlines() if u.strip()]
    all_listings, problems = [], []
    progress = st.progress(0.0, text="Checking sites…")
    for i, url in enumerate(sites):
        progress.progress(i / len(sites), text=f"Checking {url}")
        try:
            found = scrape_site(url)
            if not found:
                problems.append(f"{url}: no listings found (the site may load listings in a way this app can't read)")
            for l in found:
                l = dict(l, site=url)
                all_listings.append(l)
        except Exception as e:
            problems.append(f"{url}: couldn't load ({e})")
    progress.empty()
    st.session_state["listings"] = all_listings
    st.session_state["problems"] = problems

listings = st.session_state.get("listings")
if listings is None:
    st.stop()

zip_list = [z.strip() for z in zips.split(",") if z.strip()]
area_list = [a.strip().lower() for a in areas.split(",") if a.strip()]

def in_area(text):
    if not zip_list and not area_list:
        return True
    t = text.lower()
    return any(z in t for z in zip_list) or any(a in t for a in area_list)

base = [
    l for l in listings
    if l["rent"] is not None and l["rent"] <= max_rent
    and (l["beds"] is None or l["beds"] >= min_beds)
    and in_area(l["text"])
]

rows = []
detail_bar = st.progress(0.0, text="Checking listing details…") if (check_details and base) else None
for i, l in enumerate(base):
    text = l["text"]
    if check_details and l["link"] != l["site"]:
        dtext = page_text(l["link"])
        text += " " + dtext
        extra = parse_numbers(dtext)
        l = dict(l, sqft=l.get("sqft") or extra["sqft"], available=l.get("available") or extra["available"])
        if detail_bar:
            detail_bar.progress((i + 1) / len(base), text="Checking listing details…")
    tags = amenity_tags(text)
    if all(m in tags for m in must_have):
        key_src = l["link"] if l["link"] != l["site"] else l["site"] + l["summary"]
        rows.append({
            "id": hashlib.md5(key_src.encode()).hexdigest()[:8],
            "Rent": l["rent"],
            "Beds": "?" if l["beds"] is None else ("Studio" if l["beds"] == 0 else f"{l['beds']:g}"),
            "Baths": "" if l["baths"] is None else f"{l['baths']:g}",
            "Sq ft": l.get("sqft"),
            "Available": l.get("available", ""),
            "Has": ", ".join(tags),
            "Listing": l["summary"],
            "Link": l["link"],
            "Source": l["site"].split("/")[2],
        })
if detail_bar:
    detail_bar.empty()

# ---------- Yes / No marks (saved in the page link, like the other settings) ----------
yes_ids = set(qp_list("yes", []))
no_ids = set(qp_list("no", []))
maybe_ids = set(qp_list("maybe", []))
show_no = st.toggle("Show listings marked No", value=False)

for r in rows:
    r["Decision"] = ("Yes" if r["id"] in yes_ids else "Maybe" if r["id"] in maybe_ids
                     else "No" if r["id"] in no_ids else "")
visible = [r for r in rows if show_no or r["Decision"] != "No"]
hidden_count = len(rows) - len(visible)

st.subheader(f"{len(visible)} match{'es' if len(visible) != 1 else ''}")
st.caption(
    f"Out of {len(listings)} listings found across your sites"
    + (f"; {hidden_count} marked No and hidden" if hidden_count else "")
    + ". Mark a listing Yes, Maybe or No in the Decision column. No hides it from future searches. "
    "Amenities are based on words in each listing, so confirm on the listing page."
)

if visible:
    df = pd.DataFrame(visible)
    # Yes first, then unmarked, then No; cheapest first within each group
    df["_order"] = df["Decision"].map({"Yes": 0, "Maybe": 1, "": 2, "No": 3})
    df = df.sort_values(["_order", "Rent"]).drop(columns="_order").reset_index(drop=True)
    columns = ["Decision", "Rent", "Beds", "Baths", "Sq ft", "Available", "Has", "Listing", "Link", "Source"]
    edited = st.data_editor(
        df, key="results_table", hide_index=True, use_container_width=True,
        column_order=columns,
        disabled=[c for c in df.columns if c != "Decision"],
        column_config={
            "Decision": st.column_config.SelectboxColumn("Decision", options=["", "Yes", "Maybe", "No"], width="small"),
            "Rent": st.column_config.NumberColumn(format="$%d"),
            "Sq ft": st.column_config.NumberColumn(format="%d"),
            "Link": st.column_config.LinkColumn("Link", display_text="Open"),
            "Listing": st.column_config.TextColumn(width="large"),
        },
    )

    changed = False
    for before, after in zip(df.itertuples(), edited.itertuples()):
        if before.Decision != after.Decision:
            changed = True
            yes_ids.discard(after.id)
            no_ids.discard(after.id)
            maybe_ids.discard(after.id)
            if after.Decision == "Yes":
                yes_ids.add(after.id)
            elif after.Decision == "Maybe":
                maybe_ids.add(after.id)
            elif after.Decision == "No":
                no_ids.add(after.id)
    if changed:
        st.query_params.update({"yes": "|".join(sorted(yes_ids)), "no": "|".join(sorted(no_ids)),
                                "maybe": "|".join(sorted(maybe_ids))})
        st.session_state.pop("results_table", None)  # clear table edits so rows don't shift after rerun
        st.rerun()

    st.download_button("Download as spreadsheet (CSV)", df[columns].to_csv(index=False),
                       "apartment_matches.csv", "text/csv")

if yes_ids or no_ids or maybe_ids:
    if st.button("Clear all Yes/Maybe/No marks"):
        st.query_params.update({"yes": "", "no": "", "maybe": ""})
        st.session_state.pop("results_table", None)
        st.rerun()
st.caption("Your Yes/Maybe/No marks are saved in this page's link. Bookmark the page again after marking "
           "so the bookmark keeps them.")

problems = st.session_state.get("problems", [])
if problems:
    with st.expander(f"{len(problems)} site(s) to check by hand"):
        for p in problems:
            st.write("- " + p)

st.caption("Zillow and HotPads aren't searchable here. Use their saved-search email alerts.")
