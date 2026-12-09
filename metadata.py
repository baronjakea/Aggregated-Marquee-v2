"""Match newly encountered programs to film credits in a separate job."""
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit

from lxml import html

from catalog import NYC, VENUES, fetch, job_lock, read, words, write

API = "https://www.wikidata.org/w/api.php"
PROGRAM_HOSTS = {"www.ifccenter.com", "metrograph.com"}
next_request = 0.0


def normalize(value):
    folded = "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                     if not unicodedata.combining(char))
    return " ".join(re.findall(r"\w+", folded))


def request(**parameters):
    global next_request
    sleep(max(0, next_request - monotonic()))
    next_request = monotonic() + 1.0
    body = json.loads(fetch(f"{API}?{urlencode({'format': 'json', **parameters})}"))
    if "error" in body:
        raise ValueError(body["error"].get("info", "Wikidata request failed"))
    return body


def values(claims, key, field):
    return list(dict.fromkeys(
        statement["mainsnak"].get("datavalue", {}).get("value", {}).get(field)
        for statement in claims.get(key, [])
        if statement.get("rank") != "deprecated"
    ))


def labels(ids):
    names = {}
    ids = list(dict.fromkeys(i for i in ids if i))
    for offset in range(0, len(ids), 40):
        items = request(action="wbgetentities", ids="|".join(ids[offset:offset + 40]),
                        props="labels", languages="en", languagefallback=1)["entities"]
        names.update({i: item.get("labels", {}).get("en", {}).get("value") for i, item in items.items()})
    return names


def year_hint(url):
    parts = urlsplit(url or "")
    if parts.scheme != "https" or parts.netloc not in PROGRAM_HOSTS:
        return None
    page = html.fromstring(fetch(url))
    if parts.netloc == "metrograph.com":
        years = [match.group(1) for heading in page.iter("h5")
                 if (match := re.match(r"((?:18|19|20)\d{2})\s*/", words(heading)))]
    else:
        years = [match.group(1) for item in page.xpath('//li[strong[normalize-space()="Year"]]')
                 if (match := re.fullmatch(r"Year\s+((?:18|19|20)\d{2})", words(item)))]
    return int(years[0]) if len(set(years)) == 1 else None


def match_film(title, url):
    title = re.sub(r"\s*\[(?:35mm|70mm|4K DCP)\]$|\s*\(Open Captioning\)$", "", title, flags=re.I)
    matches = request(action="wbsearchentities", search=title, language="en", type="item", limit=15)["search"]
    candidates = [item for item in matches
                  if normalize(title) in map(normalize, [item["label"], item.get("match", {}).get("text", "")])
                  and re.search(r"\bfilm\b", item.get("description", ""), re.I)]
    if not candidates:
        return None
    year = year_hint(url)
    if year:
        candidates = [item for item in candidates if str(year) in item.get("description", "")]
    if len(candidates) != 1:
        return None
    film_id = candidates[0]["id"]
    claims = request(action="wbgetentities", ids=film_id, props="claims")["entities"][film_id]["claims"]
    directors = values(claims, "P57", "id")
    cast = values(claims, "P161", "id")
    if not directors and not cast:
        return None
    dates = [value for value in values(claims, "P577", "time") if value and value.startswith("+")]
    year = year or (min(int(value[1:5]) for value in dates) if dates else None)
    names = labels(directors + cast)
    return {
        "id": film_id, "title": candidates[0]["label"], "year": year,
        "directors": [names[i] for i in directors if names.get(i)],
        "cast": [names[i] for i in cast if names.get(i)],
    }


def credit_cache():
    return read("credits", {"programs": {}, "films": {}})


def enrich():
    with job_lock("metadata"):
        cache = credit_cache()
        programs_cache = cache["programs"]
        films_cache = cache["films"]
        now = datetime.now(NYC)
        programs = {
            row["program_url"]: row["title"]
            for key in VENUES for row in read(key, {}).get("screenings", [])
            if row["program_url"] and row["date"] >= now.date().isoformat()
        }
        pending = {
            url: title for url, title in programs.items()
            if not programs_cache.get(url, {}).get("film_ids")
            and now - datetime.fromisoformat(programs_cache.get(url, {}).get("checked", "2000-01-01T00:00:00-05:00"))
            > timedelta(days=7)
        }
        blocked_until = read("metadata-retry", {}).get("after")
        if blocked_until and now < datetime.fromisoformat(blocked_until):
            return
        count = 0
        for url, title in list(pending.items())[:18]:
            try:
                film = match_film(title, url)
            except HTTPError as error:
                if error.code == 429:
                    retry_after = error.headers.get("Retry-After", "")
                    now = datetime.now(NYC)
                    if retry_after.isdigit():
                        retry = now + timedelta(seconds=max(60, int(retry_after)))
                    else:
                        try:
                            retry = max(parsedate_to_datetime(retry_after), now + timedelta(minutes=1))
                        except (TypeError, ValueError):
                            retry = now + timedelta(hours=1)
                    write("metadata-retry", {"after": retry.isoformat()})
                    print("metadata: source rate limited requests; retry deferred", file=sys.stderr, flush=True)
                    break
                print(f"metadata: {title}: {error}", file=sys.stderr, flush=True)
                continue
            except (OSError, ValueError, KeyError) as error:
                print(f"metadata: {title}: {error}", file=sys.stderr, flush=True)
                continue
            if film:
                films_cache[film["id"]] = film
            programs_cache[url] = {"checked": now.isoformat(), "film_ids": [film["id"]] if film else []}
            write("credits", cache)
            count += bool(film)
        print(f"metadata: {count} new film matches; {len(pending)} programs considered for enrichment", flush=True)
