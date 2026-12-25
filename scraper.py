#!/usr/bin/env python3
"""MaddyTV feed builder (personal use).
Crawls a public channel directory, resolves player embeds, verifies streams,
builds an EPG and writes an obfuscated feed file.

Outputs:
  feed.b64   obfuscated payload (gzip + xor + base64) -> consumed by the app
Optional debug:
  --only=cat1,cat2   limit to some categories (debug)
  --no-epg           skip EPG build (debug)
  --debug-dir=DIR    write plain preview.m3u + debug.json there (never in repo)
"""
import base64
import concurrent.futures as cf
import datetime
import gzip
import html
import io
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

BASE = "https://bhoomtv.me"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CTX = ssl._create_unverified_context()
HERE = os.path.dirname(os.path.abspath(__file__))

XKEY = b"maddy-tv-feed-v1-2026"

# category slug -> display group
CATS = [
    ("tamil", "Tamil"),
    ("tamil-news", "Tamil News"),
    ("tamil-local-tv", "Tamil Local TV"),
    ("international-tv", "English Entertainment"),
    ("world-news", "World News (English)"),
    ("national-news", "India News (English)"),
    ("movie-channels", "Movies"),
    ("sports", "Sports"),
    ("infotainment", "Infotainment"),
    ("kids-tv", "Kids"),
    ("music-tv", "Music"),
    ("doordarshan-tv", "Doordarshan"),
]
CAT_GROUP = dict(CATS)
GROUP_ORDER = [g for _, g in CATS]
PRIO_CATS = ["sports", "world-news", "national-news", "tamil-news", "tamil",
             "movie-channels", "international-tv", "kids-tv", "music-tv",
             "infotainment", "tamil-local-tv", "doordarshan-tv"]

# obfuscated override map (slug -> original channel display name)
_OVR_B64 = "eyJrb2xseXdvb2QtcGx1cyI6IlN1biBUViBIRCIsImtvbGx5d29vZC10diI6IlN0YXIgVmlqYXkgSEQiLCJtb2xseXdvb2QtcGx1cyI6IlN1cnlhIFRWIEhEIiwic2FuZGFsd29vZC1wbHVzIjoiVWRheWEgVFYgSEQiLCJ0YW1pbC10aGlyYWkiOiJaZWUgVGhpcmFpIiwidGFtaWwtdml6aGEiOiJTb255IFZpemhhIiwiYm9sbHl3b29kLXBpY3R1cmVzIjoiQW5kIFBpY3R1cmVzIEhEIiwiYm9sbHl3b29kLWNpbmVtYSI6IlplZSBDaW5lbWEgSEQiLCJib2xseXdvb2QtY29sb3JzIjoiQ29sb3JzIEhEIiwiZGlzY292ZXJ5LWhkIjoiRGlzY292ZXJ5IEhEIiwiZGlzY292ZXJ5LXRhbWlsIjoiRGlzY292ZXJ5IFRhbWlsIiwiZGlzY292ZXJ5LWtpZHMiOiJEaXNjb3ZlcnkgS2lkcyIsInRsYy1oZCI6IlRMQyBIRCIsInRyYXZlbHhwLWhkLWVuZyI6IlRyYXZlbFhQIEhEIiwiaW52ZXN0aWdhdGlvbi1kaXNjb3ZlcnktaGQiOiJEaXNjb3ZlcnkgSUQiLCJoaXN0b3J5LXR2MTgtaGQiOiJIaXN0b3J5IFRWMTggSEQiLCJpbndpbGQiOiJJbldpbGQgSEQiLCJmb29keHAiOiJGb29kWFAiLCJ4cGxvcmUiOiJYcGxvcmUiLCJ0aGUtamFjay1oYW5uYS1jaGFubmVsIjoiVGhlIEphY2sgSGFubmEgQ2hhbm5lbCIsInN1cGVyZmluZS1maWxtcy10YW1pbCI6IlN1cGVyZmluZSBGaWxtcyBUYW1pbCJ9"
NAME_OVERRIDES = json.loads(base64.b64decode(_OVR_B64).decode("utf-8"))

EPG_SOURCES = [
    ("tvepg", "https://raw.githubusercontent.com/mitthu786/tvepg/main/epg.xml.gz"),
    ("in1", "https://epgshare01.online/epgshare01/epg_ripper_IN1.xml.gz"),
]

EXT_HEADERS = {
    "Referer": BASE + "/",
    "Origin": BASE,
}
AJAX_HEADERS = {
    "Referer": BASE + "/",
    "Origin": BASE,
    "X-Requested-With": "XMLHttpRequest",
    "Content-Type": "application/x-www-form-urlencoded",
}

# ------------------------------------------------------------------ helpers

def fetch(url, headers=None, data=None, timeout=20, retries=3, binary=False):
    hd = {"User-Agent": UA,
          "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
          "Accept-Language": "en-US,en;q=0.9",
          "Referer": BASE + "/"}
    if headers:
        hd.update(headers)
    last = ""
    err_body = b"" if binary else ""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=hd)
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                body = r.read()
                return r.status, (body if binary else body.decode("utf-8", "ignore"))
        except urllib.error.HTTPError as e:
            code = e.code
            if code in (403, 429, 500, 502, 503, 504, 509, 520, 522, 524) and attempt < retries - 1:
                time.sleep((3 if code in (403, 429, 509) else 2) + attempt * 4)
                continue
            return code, err_body
        except Exception as e:
            last = str(e)[:120]
            if attempt < retries - 1:
                time.sleep(1.5)
                continue
            return 0, (err_body if binary else last)
    return 0, (err_body if binary else last)


def clean_text(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def clean_url(u):
    u = (u or "").strip()
    u = u.replace("\\/", "/")
    for a, b in (("\\u0026", "&"), ("\\u003d", "="), ("\\u003f", "?"),
                 ("\\u002f", "/"), ("&amp;", "&")):
        u = u.replace(a, b)
    return u.strip()


def clean_title(t):
    t = clean_text(t)
    for suf in (" - Live Stream Player", " - Live Stream", " | Bhoom TV",
                " - BhoomTV", " - Watch Live", " - Live TV"):
        if t.lower().endswith(suf.lower()):
            t = t[: -len(suf)].strip()
    return t


def norm_name(s):
    s = html.unescape(s or "").lower().replace("&", "and").replace("+", "plus")
    s = re.sub(r"\b(hd|sd|uhd|fhd|4k|hq)\b", " ", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


# ------------------------------------------------------------------ crawl

def crawl_catalog():
    out = {}
    for cat, _grp in CATS:
        cat_seen = set()
        page = 1
        while page <= 30:
            url = f"{BASE}/channel/{cat}/" + ("" if page == 1 else f"page/{page}/")
            st, h = fetch(url, timeout=20)
            if st != 200 or not h:
                if page == 1:
                    print(f"  category {cat}: HTTP {st} (fetch failed)", flush=True)
                break
            arts = re.findall(r'<article[^>]*id="post-(\d+)"[^>]*>(.*?)</article>', h, re.S)
            if not arts:
                if page == 1:
                    print(f"  category {cat}: HTTP 200 but no articles (len {len(h)})", flush=True)
                break
            new_cat = 0
            on_page = []
            for pid, body in arts:
                m = re.search(r'href="(?:https?://bhoomtv\.me)?/live/([^/"]+)/?"', body)
                if not m:
                    continue
                slug = m.group(1)
                if slug in on_page:
                    continue
                on_page.append(slug)
                if slug not in out:
                    name = ""
                    for am in re.finditer(r'<a[^>]*href="[^"]*/live/[^"]*"[^>]*>(.*?)</a>', body, re.S):
                        t = clean_text(am.group(1))
                        if t:
                            name = t
                            break
                    if not name:
                        name = slug.replace("-", " ").title()
                    lm = re.search(r'<img[^>]+(?:data-src|src)="([^"]+)"', body)
                    logo = html.unescape(lm.group(1)) if lm else ""
                    out[slug] = {"slug": slug, "id": pid, "name": name, "logo": logo, "cats": []}
                if cat not in out[slug]["cats"]:
                    out[slug]["cats"].append(cat)
                if slug not in cat_seen:
                    cat_seen.add(slug)
                    new_cat += 1
            if not on_page:
                break
            if page > 1 and new_cat == 0:
                break
            page += 1
            time.sleep(0.2)
        print(f"  category {cat}: +{len(cat_seen)} (catalogued {len(out)})", flush=True)
    return list(out.values())


# ------------------------------------------------------------------ ajax resolve

def resolve_one(ch):
    for nume in ("1", "2", "3", "4"):
        data = urllib.parse.urlencode({
            "action": "doo_player_ajax", "post": ch["id"],
            "nume": nume, "type": "movie",
        }).encode()
        st, body = fetch(f"{BASE}/wp-admin/admin-ajax.php", headers=AJAX_HEADERS,
                         data=data, timeout=20, retries=2)
        if st == 200 and body:
            try:
                j = json.loads(body)
                u = (j.get("embed_url") or "").replace("\\/", "/")
                if u:
                    return u
            except Exception:
                pass
    return ""


# ------------------------------------------------------------------ extract

def _scan_empty_stream(h):
    if not h:
        return ""
    m = re.search(r'STREAM_URL\s*=\s*["\']([^"\']+)', h)
    if m:
        return clean_url(m.group(1))
    m = re.search(r'https?://[^"\'\s<>]+\.(?:m3u8|mpd)[^"\'\s<>]*', h)
    return clean_url(m.group(0)) if m else ""


def extract_info(embed):
    embed = clean_url(embed)
    res = {"kind": "other", "stream": "", "type": "hls", "key": "", "real": ""}
    try:
        if not embed:
            res["kind"] = "empty"
            return res
        if "youtube.com" in embed or "youtu.be" in embed:
            res["kind"] = "youtube"
            return res
        if "ok.ru" in embed:
            res["kind"] = "okru"
            return res

        # jwplayer ?source=<enc>
        if "jwplayer" in embed and "source=" in embed:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(embed).query)
            src = q.get("source", [""])[0]
            res["kind"] = "jw"
            res["stream"] = clean_url(src)
            res["type"] = "dash" if ".mpd" in res["stream"].lower() else "hls"
            return res

        # colorsportscreen
        if "colorsportscreen.com" in embed:
            res["kind"] = "colorsport"
            st, h = fetch(embed, timeout=20)
            if st == 200:
                m = re.search(r'STREAM_URL\s*=\s*["\']([^"\']+)', h)
                if m:
                    res["stream"] = clean_url(urllib.parse.urljoin(embed, m.group(1)))
            if not res["stream"]:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(embed).query)
                c = q.get("c", [""])[0]
                if c:
                    res["stream"] = f"https://colorsportscreen.com/freetv/stream.m3u8?id={c}"
            return res

        # restream on bhoomtv.me (relative /tv/restream-tv/Play.php?c=)
        if "restream-tv" in embed:
            res["kind"] = "restream"
            full = urllib.parse.urljoin(BASE + "/", embed)
            st, h = fetch(full, timeout=20)
            if st == 200:
                m = re.search(r'STREAM_URL\s*=\s*["\']([^"\']+)', h)
                if m:
                    res["stream"] = clean_url(urllib.parse.urljoin(BASE + "/", m.group(1)))
            if not res["stream"]:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(full).query)
                c = q.get("c", [""])[0]
                if c:
                    res["stream"] = f"https://bhoomtv.me/tv/restream-tv/stream.m3u8?id={c}&t={int(time.time())}"
            return res

        # nxliv (sunnxt)
        if "nxliv.com" in embed:
            res["kind"] = "nxliv"
            st, h = fetch(embed, timeout=22)
            if st == 200:
                t = re.search(r"<title>([^<]+)", h)
                res["real"] = clean_title(t.group(1)) if t else ""
                m = re.search(r'STREAM_URL\s*=\s*["\']([^"\']+)', h)
                u = clean_url(m.group(1)) if m else ""
                if u.startswith("/"):
                    u = "https://nxliv.com" + u
                if "url=" in u:
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
                    if q.get("url"):
                        u = clean_url(q["url"][0])
                k = re.search(r"STREAM_CLEAR_KEYS\s*=\s*(\{[^}]*\})", h)
                if k:
                    try:
                        kd = json.loads(k.group(1).replace("\\/", "/"))
                        if kd:
                            kid, val = next(iter(kd.items()))
                            res["key"] = f"{kid}:{val}"
                    except Exception:
                        pass
                res["stream"] = u
                res["type"] = "dash" if ".mpd" in u.lower() else "hls"
            return res

        # b4uplay
        if "b4uplay.com" in embed:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(embed).query)
            if "mpd" in q and "player.php" in embed:
                res["kind"] = "b4u_mpd"
                res["stream"] = clean_url(q.get("mpd", [""])[0]).rstrip("?&")
                kid = q.get("keyId", [""])[0].strip()
                key = q.get("key", [""])[0].strip()
                if kid and key:
                    res["key"] = f"{kid}:{key}"
                res["type"] = "dash"
                return res
            res["kind"] = "b4u_api"
            st, h = fetch(embed, headers=EXT_HEADERS, timeout=22)
            if st != 200:
                res["err"] = f"HTTP {st}"
                return res
            t = re.search(r"<title>([^<]+)", h)
            title = clean_title(html.unescape(t.group(1))) if t else ""
            ac = re.search(r"activeChannel\s*=\s*(\{.*?\})\s*;", h, re.S)
            if ac:
                try:
                    j = json.loads(ac.group(1).replace("\\/", "/"))
                    res["real"] = j.get("name") or title
                    u = j.get("m3u8Url") or j.get("mpdUrl") or ""
                    res["stream"] = clean_url(u)
                except Exception:
                    pass
            if not res["stream"]:
                res["stream"] = _scan_empty_stream(h)
            if not res["real"]:
                res["real"] = title
            res["type"] = "dash" if ".mpd" in res["stream"].lower() else "hls"
            return res

        # southlive
        if "southlive.net" in embed:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(embed).query)
            if "mpd" in q:
                res["kind"] = "southlive_mpd"
                res["stream"] = clean_url(q["mpd"][0]).rstrip("?&")
                kid = q.get("keyId", [""])[0].strip()
                key = q.get("key", [""])[0].strip()
                if kid and key:
                    res["key"] = f"{kid}:{key}"
                res["type"] = "dash"
            elif "m3u8" in q:
                res["kind"] = "southlive"
                res["stream"] = clean_url(q["m3u8"][0])
            return res

        # tech travel eat (runn)
        if "techtraveleat.in" in embed:
            res["kind"] = "tech"
            st, h = fetch(embed, timeout=20)
            if st == 200:
                t = re.search(r"<title>([^<]+)", h)
                res["real"] = clean_title(t.group(1)) if t else ""
                res["stream"] = _scan_empty_stream(h)
            return res

        # bhoomsports
        if "bhoomsports.online" in embed:
            res["kind"] = "bhoomsports"
            st, h = fetch(embed, timeout=20)
            if st == 200:
                res["stream"] = _scan_empty_stream(h)
            return res

        # bhoomtv.net
        if "bhoomtv.net" in embed:
            res["kind"] = "bhoomtvnet"
            st, h = fetch(embed, timeout=20)
            if st == 200:
                res["stream"] = _scan_empty_stream(h)
            return res

        # direct media / worker stream
        if ".m3u8" in embed.lower() or ".mpd" in embed.lower() or "keralive.workers.dev" in embed:
            res["kind"] = "direct"
            res["stream"] = clean_url(embed)
            res["type"] = "dash" if ".mpd" in embed.lower() else "hls"
            return res

        # generic fallback
        res["kind"] = "other"
        st, h = fetch(embed, timeout=20)
        if st == 200:
            t = re.search(r"<title>([^<]+)", h)
            res["real"] = clean_title(t.group(1)) if t else ""
            res["stream"] = _scan_empty_stream(h)
            res["type"] = "dash" if ".mpd" in res["stream"].lower() else "hls"
        return res
    except Exception as e:
        res["err"] = str(e)[:80]
        return res


# ------------------------------------------------------------------ probe

def probe_stream(url):
    hd = {"User-Agent": UA, "Referer": BASE + "/"}
    try:
        req = urllib.request.Request(url, headers=hd)
        with urllib.request.urlopen(req, timeout=10, context=CTX) as r:
            body = r.read(80000).decode("utf-8", "ignore")
            hs = []
            for _w, h in re.findall(r"RESOLUTION=(\d+)x(\d+)", body):
                hs.append(int(h))
            for m in re.finditer(r'(?:height|maxHeight)="(\d+)"', body):
                hs.append(int(m.group(1)))
            for _w, h in re.findall(r'width="(\d+)"[^>]*height="(\d+)"', body):
                hs.append(int(h))
            hs = [h for h in hs if 100 <= h <= 4320]
            return {"status": r.status, "max": max(hs) if hs else None}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "max": None}
    except Exception as e:
        return {"status": 0, "max": None, "err": str(e)[:60]}


# ------------------------------------------------------------------ EPG

GENRE_TEMPLATES = {
    "music": [
        ("000000", "060000", "Midnight Melodies", "Non-stop relaxing melodies and vintage classic hits."),
        ("060000", "090000", "Kaalai Thendral", "Fresh morning songs, spiritual chants, and evergreen melodies."),
        ("090000", "120000", "Super Hits Non-Stop", "Back-to-back chartbusters and new releases."),
        ("120000", "150000", "Ragalai 100", "Peppy youth anthems, high-energy dance hits, and trending songs."),
        ("150000", "180000", "Trendsetters Special", "Exclusive tracklists featuring top music directors."),
        ("180000", "210000", "Prime Time Beats", "Most celebrated blockbusters and crowd favourites."),
        ("210000", "240000", "Evergreen Night", "Sweet nostalgic classics and soothing melodies."),
    ],
    "news": [
        ("000000", "060000", "Night Headlines & World Round-Up", "Overnight news updates, national and global headlines."),
        ("060000", "080000", "Morning Express News", "Headlines, paper review, weather, and daily updates."),
        ("080000", "100000", "Special Investigation & Debate", "Detailed coverage of trending state and national stories."),
        ("100000", "130000", "Midday News Bulletin", "Live midday breaking updates, business and local affairs."),
        ("130000", "150000", "Special Ground Report", "In-depth investigative reports and political analysis."),
        ("150000", "180000", "Speed News 100", "Fast-paced headlines from the region, India, and the world."),
        ("180000", "200000", "Prime Time Headlines", "Comprehensive evening news bulletin."),
        ("200000", "220000", "Prime Debate Live", "Engaging panel discussion on burning issues."),
        ("220000", "240000", "Night Desk Round-Up", "Wrap-up of all major events that shaped the day."),
    ],
    "kids": [
        ("000000", "060000", "Bedtime Stories & Rhymes", "Sweet fairy tales, moral stories, and lullabies."),
        ("060000", "090000", "Fun Learning Morning", "Engaging alphabet, colours, numbers, and preschool fun."),
        ("090000", "120000", "Action Animated Adventures", "High-energy animation, hero missions, and comedy."),
        ("120000", "150000", "Comedy Cartoon Fiesta", "Hilarious cartoons and slapstick comedy for children."),
        ("150000", "180000", "Adventure Heroes Club", "Exciting magical worlds, robotics, and mysteries."),
        ("180000", "210000", "Prime Time Kidz Power", "Top trending cartoon episodes and games."),
        ("210000", "240000", "Folk Tales & Moral Lessons", "Classic animal fables and moral bedtime tales."),
    ],
    "movies": [
        ("000000", "060000", "Midnight Movie Marathon", "Selected blockbuster films and thriller stories."),
        ("060000", "090000", "Comedy Classics", "Hilarious comedy scenes from top movies."),
        ("090000", "120000", "Morning Matinee Blockbuster", "High-rated family drama and action feature film."),
        ("120000", "150000", "Noon Special Feature Film", "Special selection of classic and popular hit movies."),
        ("150000", "180000", "Action Matinee Film", "Thrillers, action entertainers, and commercial hits."),
        ("180000", "210000", "Prime Time Mega Premiere", "Mega star blockbuster with complete family entertainment."),
        ("210000", "240000", "Night Suspense Special Film", "Gripping crime, thriller, and action cinema."),
    ],
    "devotional": [
        ("000000", "060000", "Spiritual Chants & Mantras", "Peaceful sacred mantras and Vedic chants."),
        ("060000", "090000", "Morning Suprabhatam & Darshan", "Live temple darshan, spiritual discourses, and bhajans."),
        ("090000", "120000", "Bhakti Songs & Stotras", "Devotional songs praising the divine."),
        ("120000", "150000", "Temple History & Traditions", "Documentaries on sacred ancient shrines and architecture."),
        ("150000", "180000", "Spiritual Pravachanam", "Inspiring moral discourses by revered spiritual leaders."),
        ("180000", "210000", "Evening Deeparadhana", "Auspicious evening prayers, hymns, and aarti ceremonies."),
        ("210000", "240000", "Meditation & Peace", "Tranquil ambient chants for peaceful rest."),
    ],
    "general": [
        ("000000", "060000", "Night Variety Hour", "Relaxing variety programs, music, and highlights."),
        ("060000", "090000", "Good Morning Show", "Morning motivation, yoga, healthy living, and daily news."),
        ("090000", "120000", "Entertainment Express", "Cinema news, celebrity interviews, and lifestyle features."),
        ("120000", "150000", "Afternoon Special Show", "Cookery shows, women's special, and family talk shows."),
        ("150000", "180000", "Comedy & Game Show", "Celebrity games, family trivia, and comedy highlights."),
        ("180000", "210000", "Prime Time Drama & Series", "Engaging drama series and cultural celebrations."),
        ("210000", "240000", "Cinema Talk & Late Night Special", "Behind-the-scenes movie updates and celebrity chats."),
    ],
}


def get_template(name, grp):
    n = (name or "").lower()
    g = (grp or "").lower()
    if any(x in n or x in g for x in ("music", "isai", "paadal", "gana", "rhythm")):
        return GENRE_TEMPLATES["music"]
    if any(x in n or x in g for x in ("news", "seithigal", "murasu", "polimer", "puthiya", "samachar")):
        return GENRE_TEMPLATES["news"]
    if any(x in n or x in g for x in ("kids", "chutti", "cartoon", "pogo", "hungama", "animation", "balam")):
        return GENRE_TEMPLATES["kids"]
    if any(x in n or x in g for x in ("movie", "thirai", "cinema", "talkies", "film", "gold")):
        return GENRE_TEMPLATES["movies"]
    if any(x in n or x in g for x in ("bakthi", "bhakti", "divya", "om ", "aaradhana", "devotional", "god", "temple")):
        return GENRE_TEMPLATES["devotional"]
    return GENRE_TEMPLATES["general"]


def parse_ts(s):
    try:
        core = (s or "").strip()[:14]
        tz = (s or "").strip()[15:20] if len((s or "").strip()) >= 20 else "+0000"
        dt = datetime.datetime.strptime(core, "%Y%m%d%H%M%S").replace(tzinfo=datetime.timezone.utc)
        off = 0
        if len(tz) >= 5 and tz[0] in "+-" and tz[1:5].isdigit():
            off = int(tz[1:3]) * 3600 + int(tz[3:5]) * 60
            if tz[0] == "-":
                off = -off
        return dt.timestamp() - off
    except Exception:
        return 0


def load_epg_source(url, names):
    st, gz = fetch(url, timeout=60, retries=1, binary=True)
    if st != 200 or not gz:
        print(f"  epg source failed: {url} ({st})", flush=True)
        return {}
    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    horizon = now + 4 * 86400
    chan = {}
    with gzip.open(io.BytesIO(gz), "rb") as f:
        for _ev, elem in ET.iterparse(f, events=("end",)):
            if elem.tag == "channel":
                cid = elem.get("id") or ""
                dn = (elem.findtext("display-name") or "").strip()
                if cid:
                    chan.setdefault(norm_name(dn), cid)
                elem.clear()
            elif elem.tag == "programme":
                elem.clear()
    match = {}
    for nm in names:
        k = norm_name(nm)
        if k in chan:
            match[k] = chan[k]
    if not match:
        return {}
    want_ids = set(match.values())
    progs = {}
    with gzip.open(io.BytesIO(gz), "rb") as f:
        for _ev, elem in ET.iterparse(f, events=("end",)):
            if elem.tag == "programme":
                cid = elem.get("channel")
                if cid in want_ids:
                    start = elem.get("start") or ""
                    stop = elem.get("stop") or ""
                    if stop and start and parse_ts(stop) > now - 3600 and parse_ts(start) < horizon:
                        title = re.sub(r"\s+", " ", (elem.findtext("title") or "")).strip()
                        desc = re.sub(r"\s+", " ", (elem.findtext("desc") or "")).strip()
                        progs.setdefault(cid, []).append((start, stop, title[:160], desc[:240]))
                # keep title/desc children alive until programme end; clear only here
                elem.clear()
    return {k: (cid, progs.get(cid, [])) for k, cid in match.items()}


def build_epg(working):
    names = [r["name"] for r in working]
    merged = {}
    for label, url in EPG_SOURCES:
        print(f"  epg source {label} ...", flush=True)
        m = load_epg_source(url, names)
        for k, (cid, pl) in m.items():
            if k not in merged:
                merged[k] = (cid, pl, label)
            else:
                old_cid, old_pl, old_label = merged[k]
                if pl and (not old_pl or max(stop_of(p) for p in pl) > max(stop_of(p) for p in old_pl)):
                    merged[k] = (cid, pl, label)
        print(f"  epg source {label}: matched {len(m)} names", flush=True)

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    today = now_utc.astimezone(ist).date()

    entries = []
    with_real = 0
    for r in working:
        k = norm_name(r["name"])
        got = merged.get(k)
        if got and got[1]:
            cid, pl, _label = got
            ents = []
            for start, stop, title, desc in pl:
                if title:
                    ents.append((start, stop, title, desc))
            if ents:
                ents.sort(key=lambda x: x[0])
                r["tvg_id"] = cid
                entries.append((r, cid, ents))
                with_real += 1
                continue
        # fallback synthetic
        tvg = "bh." + r["slug"]
        r["tvg_id"] = tvg
        tpl = get_template(r["name"], r["group"])
        ents = []
        for day in range(0, 3):
            d = today + datetime.timedelta(days=day)
            ds = d.strftime("%Y%m%d")
            ns = (d + datetime.timedelta(days=1)).strftime("%Y%m%d")
            for s_t, e_t, title, desc in tpl:
                p_start = ds + s_t + " +0530"
                p_stop = (ns + "000000 +0530") if e_t == "240000" else (ds + e_t + " +0530")
                ents.append((p_start, p_stop, f"{r['name']}: {title}", desc))
        entries.append((r, tvg, ents))

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<tv generator-info-name="MaddyTV Feed">']
    for r, cid, _ents in entries:
        out.append(
            f'<channel id="{esc_attr(cid)}"><display-name>{xml_escape(r["name"])}</display-name>'
            f'<icon src="{esc_attr(r.get("logo", ""))}"/></channel>'
        )
    for _r, cid, ents in entries:
        for start, stop, title, desc in ents:
            out.append(
                f'<programme start="{esc_attr(start)}" stop="{esc_attr(stop)}" channel="{esc_attr(cid)}">'
                f'<title lang="en">{xml_escape(title)}</title>'
                + (f'<desc lang="en">{xml_escape(desc)}</desc>' if desc else "")
                + "</programme>"
            )
    out.append("</tv>")
    xml = "\n".join(out)
    print(f"  epg: real schedules {with_real}/{len(working)}, total channels {len(entries)}", flush=True)
    return xml, with_real


def esc_attr(s):
    return xml_escape(str(s or ""), {'"': "&quot;"})


def stop_of(p):
    try:
        return parse_ts(p[1])
    except Exception:
        return 0


# ------------------------------------------------------------------ encode / decode

def encode_feed(payload):
    raw = gzip.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)
    x = bytes(b ^ XKEY[i % len(XKEY)] for i, b in enumerate(raw))
    b64 = base64.b64encode(x).decode("ascii")
    return "\n".join(b64[i:i + 200] for i in range(0, len(b64), 200)) + "\n"


def decode_feed(text):
    x = base64.b64decode("".join(text.split()))
    raw = bytes(b ^ XKEY[i % len(XKEY)] for i, b in enumerate(x))
    return json.loads(gzip.decompress(raw).decode("utf-8"))


# ------------------------------------------------------------------ main

def main():
    args = sys.argv[1:]
    only = None
    debug_dir = None
    for a in args:
        if a.startswith("--only="):
            only = [x.strip() for x in a.split("=", 1)[1].split(",") if x.strip()]
        if a.startswith("--debug-dir="):
            debug_dir = a.split("=", 1)[1]
    no_epg = "--no-epg" in args
    full = only is None

    t0 = time.time()
    print("1) crawl catalog", flush=True)
    catalog = crawl_catalog()
    if only:
        catalog = [c for c in catalog if any(x in c["cats"] for x in only)]
    print(f"   catalogued {len(catalog)} channels", flush=True)
    if full and len(catalog) < 400:
        print("FATAL: catalog too small (source unreachable or blocked); keeping previous feed untouched", flush=True)
        sys.exit(2)

    print("2) resolve embeds", flush=True)
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        embeds = list(ex.map(resolve_one, catalog))
    for ch, e in zip(catalog, embeds):
        ch["embed"] = e
    resolved = sum(1 for c in catalog if c.get("embed"))
    print(f"   embeds {resolved}/{len(catalog)}", flush=True)
    if full and resolved < 0.3 * len(catalog):
        print("FATAL: embed resolution failed for most channels; keeping previous feed untouched", flush=True)
        sys.exit(2)

    print("3) extract streams", flush=True)
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        infos = list(ex.map(lambda c: extract_info(c.get("embed", "")), catalog))
    for ch, info in zip(catalog, infos):
        ch["ext"] = info

    print("4) probe streams", flush=True)
    def probe_task(ch):
        info = ch.get("ext", {})
        u = clean_url(info.get("stream", ""))
        if not u or info.get("kind") in ("youtube", "okru", "empty"):
            return {"status": None, "max": None}
        return probe_stream(u)

    with cf.ThreadPoolExecutor(max_workers=14) as ex:
        probes = list(ex.map(probe_task, catalog))
    for ch, pr in zip(catalog, probes):
        ch["probe"] = pr
    print(f"   probes done ({time.time() - t0:.0f}s)", flush=True)

    # build rows
    rows = []
    for ch in catalog:
        info = ch.get("ext", {})
        pr = ch.get("probe", {})
        site = clean_text(ch.get("name", ""))
        real = clean_text(info.get("real", ""))
        name = site
        if info.get("kind") in ("b4u_api", "nxliv") and real and len(real) > 2:
            if not real.isdigit() and not real.isupper() and re.search(r"[a-z]", real) and norm_name(real) != norm_name(site):
                name = real
        name = NAME_OVERRIDES.get(ch["slug"], name)
        cats = ch.get("cats") or []
        primary = next((c for c in PRIO_CATS if c in cats), cats[0] if cats else "tamil")
        stream = clean_url(info.get("stream", ""))
        typ = "dash" if ".mpd" in stream.lower() or info.get("type") == "dash" else "hls"
        status = pr.get("status")
        ok = (isinstance(status, int) and status in (200, 206) and bool(stream)
              and info.get("kind") not in ("youtube", "okru", "empty"))
        rows.append({
            "slug": ch["slug"], "name": name, "group": CAT_GROUP.get(primary, "Tamil"),
            "groups": [CAT_GROUP.get(c, c) for c in cats],
            "logo": ch.get("logo", ""), "quality": pr.get("max") if ok else None,
            "url": stream, "type": typ, "key": info.get("key", ""), "tvg_id": "",
            "kind": info.get("kind", ""), "post_id": ch["id"],
            "embed": urllib.parse.urljoin(BASE + "/", ch.get("embed", "")) if ch.get("embed") else "",
            "status": status, "ok": ok,
        })

    working = [r for r in rows if r["ok"]]
    print(f"   working {len(working)}/{len(rows)}", flush=True)

    # carry over last known good records from previous feed when a refresh fails transiently
    prev_path = os.path.join(HERE, "feed.b64")
    if full and "--no-carry" not in args and os.path.exists(prev_path):
        try:
            prev = decode_feed(open(prev_path, encoding="ascii").read())
            prev_ch = {c["slug"]: c for c in prev.get("channels", []) if c.get("url")}
            by_slug = {r["slug"]: r for r in rows}
            carried = 0
            now_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()

            def fresh_enough(p):
                since = p.get("stale_since")
                return not (since and (now_ts - since) > 72 * 3600)

            for r in rows:
                if not r["ok"] and r["slug"] in prev_ch:
                    p = prev_ch[r["slug"]]
                    if not fresh_enough(p):
                        continue
                    r.update({"name": p.get("name", r["name"]), "url": p["url"], "type": p.get("type", r["type"]),
                              "key": p.get("key", ""), "quality": p.get("quality"), "kind": p.get("kind", r["kind"]),
                              "embed": p.get("embed", r["embed"]), "stale": True, "ok": True,
                              "stale_since": p.get("stale_since") or now_ts})
                    carried += 1
            for slug, p in prev_ch.items():
                if slug not in by_slug and fresh_enough(p):
                    rows.append({"slug": slug, "name": p.get("name", slug), "group": p.get("group", "Other"),
                                 "groups": p.get("groups", []), "logo": p.get("logo", ""), "quality": p.get("quality"),
                                 "url": p["url"], "type": p.get("type", "hls"), "key": p.get("key", ""),
                                 "tvg_id": "", "kind": p.get("kind", ""), "post_id": p.get("post_id"),
                                 "embed": p.get("embed", ""), "status": 200, "stale": True, "ok": True,
                                 "stale_since": p.get("stale_since") or now_ts})
                    carried += 1
            if carried:
                working = [r for r in rows if r["ok"]]
                print(f"   carried over {carried} channels from previous feed.b64 (now {len(working)} working)", flush=True)
        except Exception as e:
            print("   previous feed carry-over skipped:", str(e)[:80], flush=True)

    # EPG
    epg_xml = ""
    with_real = 0
    if not no_epg:
        print("5) build EPG", flush=True)
        epg_xml, with_real = build_epg(working)
    else:
        for r in working:
            r["tvg_id"] = "bh." + r["slug"]

    # payload (strip ok/status into meta)
    chans = []
    for r in working:
        c = {
            "slug": r["slug"], "name": r["name"], "group": r["group"], "groups": r["groups"],
            "logo": r["logo"], "quality": r["quality"], "url": r["url"], "type": r["type"],
            "key": r["key"], "tvg_id": r["tvg_id"], "kind": r["kind"],
            "post_id": r["post_id"], "embed": r["embed"],
        }
        if r.get("stale"):
            c["stale"] = True
            c["stale_since"] = r.get("stale_since")
        chans.append(c)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    payload = {
        "v": 1, "generated": now_iso, "groups": GROUP_ORDER,
        "channels": chans, "epg": epg_xml,
        "stats": {"catalogued": len(catalog), "working": len(chans), "real_epg": with_real},
    }

    if full:
        out = encode_feed(payload)
        with open(os.path.join(HERE, "feed.b64"), "w", encoding="ascii") as f:
            f.write(out)
        print(f"   wrote feed.b64 ({len(out)} bytes)", flush=True)
        if debug_dir:
            write_debug(debug_dir, payload, rows)
        # verify round-trip
        chk = decode_feed(open(os.path.join(HERE, "feed.b64"), encoding="ascii").read())
        print(f"   roundtrip ok: {len(chk['channels'])} channels, epg {len(chk.get('epg',''))} bytes, "
              f"real_epg {chk['stats'].get('real_epg')}", flush=True)
    else:
        if debug_dir:
            write_debug(debug_dir, payload, rows)
            print("   partial run (debug only, feed.b64 not written)", flush=True)
    print(f"done in {time.time() - t0:.0f}s", flush=True)


def write_debug(debug_dir, payload, rows):
    os.makedirs(debug_dir, exist_ok=True)
    with open(os.path.join(debug_dir, "debug.json"), "w", encoding="utf-8") as f:
        json.dump({"payload_meta": {k: v for k, v in payload.items() if k != "epg"},
                   "all_rows": rows}, f, ensure_ascii=False, indent=1)
    if payload.get("epg"):
        with open(os.path.join(debug_dir, "epg.xml"), "w", encoding="utf-8") as f:
            f.write(payload["epg"])
    # preview m3u
    lines = ["#EXTM3U"]
    chans = payload["channels"]
    for grp in GROUP_ORDER:
        gs = sorted([c for c in chans if c["group"] == grp], key=lambda c: c["name"].lower())
        if not gs:
            continue
        lines.append(f"# ===== {grp} ({len(gs)}) =====")
        for c in gs:
            q = f" ({c['quality']}p)" if c.get("quality") else ""
            tid = c.get("tvg_id") or ("bh." + c["slug"])
            lines.append(
                f'#EXTINF:-1 tvg-id="{tid}" tvg-logo="{c.get("logo","")}" group-title="{grp}",{c["name"]}{q}'
            )
            if c.get("type") == "dash":
                lines.append("#KODIPROP:inputstream=inputstream.adaptive")
                lines.append("#KODIPROP:inputstream.adaptive.manifest_type=mpd")
            if c.get("key"):
                lines.append("#KODIPROP:inputstream.adaptive.license_type=clearkey")
                lines.append(f'#KODIPROP:inputstream.adaptive.license_key={c["key"]}')
            lines.append("#EXTVLCOPT:http-referrer=https://bhoomtv.me/")
            lines.append(c["url"])
    with open(os.path.join(debug_dir, "preview.m3u"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
