"""Photo and hover card of each guest (Khách mời page).

Where a photo comes from, best first:
- manual: a link pasted in "Sửa nhóm" (never replaced by a run);
- wiki: the lead image of the English Wikipedia page titled exactly like the guest (redirects followed, disambiguation
  pages skipped); its one-line description is kept so a wrong person is easy to spot;
- youtube: the thumbnail of the guest's newest episode on YouTube (episodes.youtube_id, Link queue, Downloader history:
  yt_views.find_video_id), when Wikipedia has nothing.
Only the image LINK is stored (guests.photo_url); the browser loads it. Wikipedia answers 50 names per request, so a full
run over a few hundred guests takes seconds.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Optional
from urllib.parse import unquote

import requests

from . import db
from .util import now_iso, strip_diacritics

log = logging.getLogger("studio.guest_photos")

WIKI_API = "https://en.wikipedia.org/w/api.php"
UA = "HoBaoStudio/1.0 (guest photos; python-requests)"
THUMB = 400                                   # px, longest side of the Wikipedia thumbnail
BATCH = 20                                    # names per request (the API takes 50; smaller batches are refused less)
PAUSE = 1.5                                   # seconds between requests
CARD_FIELDS = ("identity", "archetypes", "expertise_tier1", "expertise_tier2", "low_authority_zones",
               "speaking_style", "audience_wants", "audience_ignores", "confidence")


_NOT_PERSON = re.compile(r"\b(band|duo|trio|group|dumplings?|food|dish|film|album|song|single|company|city|town|village|"
                         r"river|mountain|video game|television series|tv series|novel|species|genus|ship|"
                         r"magazine|newspaper|brand|website)\b", re.I)


def _looks_like_guest(desc: str) -> bool:
    """A page titled like the guest is often someone else with the same name: drop pages that are not a person
    (a band, a dish) and people who died long before podcasts or were born too early to be on one."""
    if _NOT_PERSON.search(desc) and "born" not in desc.lower():
        return False
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\s*[–-]\s*(1[5-9]\d\d|20\d\d)\b", desc)
    if m and int(m.group(2)) < 2010:
        return False
    m = re.search(r"\bborn\s+(?:c\.\s*)?(\d{4})\b", desc)
    return not (m and int(m.group(1)) < 1925)


def _is_portrait(url: str, *names: str) -> bool:
    """The lead image of a page is not always the person (Bob Lazar's is Groom Lake). Commons files of a person are
    nearly always named after them, so keep the image only when its file name holds a part of the name."""
    file = re.sub(r"[^a-z]", "", strip_diacritics(unquote(url.split("?", 1)[0].rsplit("/", 1)[-1])).lower())
    tokens = {t for n in names for t in re.findall(r"[a-z]{3,}", strip_diacritics(n).lower())} - {"the", "and", "dr"}
    return any(t in file for t in tokens)


def _get(s: requests.Session, params: dict) -> dict:
    """One API call; HTTP 429 waits (Retry-After, else 5 s, 15 s, 45 s) and tries again."""
    for wait in (5, 15, 45, None):
        r = s.get(WIKI_API, params=params, timeout=30)
        if r.status_code == 429 and wait is not None:
            try:
                wait = max(wait, min(int(r.headers.get("Retry-After", 0)), 120))
            except ValueError:
                pass
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("unreachable")


def _wiki_lookup(names: list[str]) -> tuple[dict[str, dict], set[str], Optional[str]]:
    """({name: {"url", "note", "page"}} of names whose Wikipedia page has a lead image, names checked, error).

    Small batches with a pause in between: Wikipedia answers HTTP 429 to fast anonymous clients. An error stops the
    lookup but keeps what was found; the names not checked are looked up again on the next run.
    """
    out: dict[str, dict] = {}
    checked: set[str] = set()
    s = requests.Session()
    s.headers["User-Agent"] = UA
    for i in range(0, len(names), BATCH):
        batch = names[i:i + BATCH]
        if i:
            time.sleep(PAUSE)
        try:
            data = _get(s, {
                "action": "query", "format": "json", "formatversion": "2", "redirects": "1", "maxlag": "5",
                "titles": "|".join(batch), "prop": "pageimages|description|pageprops|info", "inprop": "url",
                "piprop": "thumbnail", "pithumbsize": str(THUMB), "pilimit": str(BATCH), "ppprop": "disambiguation"})
        except (requests.RequestException, ValueError) as e:
            log.warning("Wikipedia lookup stopped: %s", e)
            return out, checked, f"Wikipedia ngừng trả lời ({type(e).__name__}: {str(e)[:80]})"
        checked.update(batch)
        q = data.get("query", {})
        back: dict[str, str] = {}                        # final title -> the name we asked for
        for step in ("normalized", "redirects"):
            for m in q.get(step, []):
                back[m["to"]] = back.get(m["from"], m["from"])
        for p in q.get("pages", []):
            if p.get("missing") or "disambiguation" in (p.get("pageprops") or {}) or not p.get("thumbnail"):
                continue
            if not _looks_like_guest(p.get("description") or ""):
                continue
            asked = back.get(p["title"], p["title"])
            if not _is_portrait(p["thumbnail"]["source"], asked, p["title"]):
                continue
            out[asked] = {"url": p["thumbnail"]["source"], "note": p.get("description") or "",
                          "page": p.get("fullurl") or ""}
    return out, checked, None


def _youtube_thumb(episodes: list[dict]) -> Optional[str]:
    from . import yt_views
    for e in episodes:                                   # newest episode first
        full = db.row("SELECT * FROM episodes WHERE id=?", (e["id"],))
        vid, _ = yt_views.find_video_id(full or {})
        if vid:
            return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
    return None


def fetch(force: bool = False) -> dict:
    """Find a photo for every guest without one (force: every guest not set by hand)."""
    from . import guests
    guests.sync_guests()
    eps = guests.episodes_by_guest()
    # photo_note NULL = Wikipedia not asked yet (a YouTube fallback saved while Wikipedia refused is asked again)
    rows = [g for g in db.rows("SELECT id, name, name_norm, photo_url, photo_source, photo_note FROM guests ORDER BY name")
            if eps.get(g["name_norm"]) and g["photo_source"] != "manual"
            and (force or not g["photo_url"] or not g["photo_note"])]
    if not rows:
        return {"asked": 0, "wiki": 0, "youtube": 0, "none": 0, "message": "mọi khách đã có ảnh"}
    wiki, checked, err = _wiki_lookup([g["name"] for g in rows])
    stats = {"asked": len(rows), "wiki": 0, "youtube": 0, "none": 0}
    with db.tx() as c:
        for g in rows:
            w = wiki.get(g["name"])
            if w:
                url, src, note = w["url"], "wiki", json.dumps({"desc": w["note"], "page": w["page"]}, ensure_ascii=False)
            else:
                url, src = _youtube_thumb(eps[g["name_norm"]]), "youtube"
                note = json.dumps({"wiki": "none"}) if g["name"] in checked else None
                if not url:
                    src = None
            stats[src or "none"] += 1
            c.execute("UPDATE guests SET photo_url=?, photo_source=?, photo_note=?, photo_at=? WHERE id=?",
                      (url, src, note, now_iso(), g["id"]))
    if err:
        stats["message"] = f"{err}: {len(rows) - len(checked)} khách chưa tra Wikipedia, bấm lại sau ít phút để tra tiếp"
    return stats


def set_manual(guest_id: int, url: Optional[str]) -> None:
    """A pasted link wins over every run; an empty link hands the guest back to the automatic lookup."""
    url = (url or "").strip()
    if url == "-":                                       # "not this Wikipedia person": keep the episode's YouTube thumb
        from . import guests
        g = db.row("SELECT name_norm FROM guests WHERE id=?", (guest_id,))
        url = _youtube_thumb(guests.episodes_by_guest().get(g["name_norm"], []) if g else [])
        if not url:
            raise ValueError("không tìm được video YouTube của tập nào có khách này: dán link ảnh thay cho dấu -")
    if url and not url.lower().startswith(("http://", "https://")):
        raise ValueError("link ảnh phải bắt đầu bằng http:// hoặc https://")
    with db.tx() as c:
        if url:
            c.execute("UPDATE guests SET photo_url=?, photo_source='manual', photo_note=NULL, photo_at=? WHERE id=?",
                      (url, now_iso(), guest_id))
        else:
            c.execute("UPDATE guests SET photo_url=NULL, photo_source=NULL, photo_note=NULL, photo_at=NULL "
                      "WHERE id=? AND photo_source='manual'", (guest_id,))


def card(guest_id: int) -> Optional[dict]:
    """Everything the hover card shows: photo, group, expertise and the Guest Card of the newest profiled episode."""
    from . import guests
    g = db.row("SELECT * FROM guests WHERE id=?", (guest_id,))
    if not g:
        return None
    eps = guests.episodes_by_guest().get(g["name_norm"], [])
    names = {x["slug"]: x["name_vi"] for x in guests.groups()}
    try:
        note = json.loads(g.get("photo_note") or "{}")
    except ValueError:
        note = {}
    out = {"id": g["id"], "name": g["name"], "photo": g.get("photo_url"), "photo_source": g.get("photo_source"),
           "wiki_desc": note.get("desc") or "", "wiki_page": note.get("page") or "",
           "group": names.get(g["group_slug"] or ""), "also": [names[s] for s in guests._list(g["also_json"])
                                                              if s in names],
           "expertise": g["expertise"], "yt_trend": g.get("yt_trend"),
           "episodes": [{"id": e["id"], "highlights": e["highlights"]} for e in eps], "profile": None,
           "profile_episode": None, "card_md": None}
    for e in eps:
        try:
            prof = json.loads(e["guest_profile_json"]) if e.get("guest_profile_json") else None
        except ValueError:
            prof = None
        if isinstance(prof, dict) and any(prof.get(k) for k in CARD_FIELDS):
            out["profile"] = [[k, prof[k]] for k in CARD_FIELDS if prof.get(k)]     # list: JSON keeps the order
            out["profile_episode"] = e["id"]
            break
    if not out["profile"]:
        e = next((e for e in eps if e.get("guest_card_md")), None)
        if e:
            out["card_md"], out["profile_episode"] = e["guest_card_md"], e["id"]
    return out
