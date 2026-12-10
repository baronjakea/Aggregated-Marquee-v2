"""Match newly encountered programs to film credits in a separate job."""
import json
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit

from catalog import NYC, VENUES, fetch, job_lock, load_page, read, words, write
from venue_sources import credit, names, one, structured, year_in

API = "https://www.wikidata.org/w/api.php"
CREDIT_HOSTS = {"www.ifccenter.com", "metrograph.com", "www.filmlinc.org",
                "nitehawkcinema.com", "quadcinema.com", "www.filmnoircinema.com"}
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


def venue_credit(title, url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in CREDIT_HOSTS:
        return None
    page = load_page(url)
    host = parts.netloc
    year = None
    directors = []
    cast = []
    if host == "www.ifccenter.com":
        facts = {words(label): (label.tail or "").strip() for label in page.xpath("//li/strong")}
        year, directors, cast = year_in(facts.get("Year")), names(facts.get("Director")), names(facts.get("Cast"))
    elif host == "metrograph.com":
        headings = [words(heading) for heading in page.iter("h5")]
        years = {match[1] for line in headings if (match := re.match(r"((?:18|19|20)\d{2})\s*/", line))}
        year = next(iter(years)) if len(years) == 1 else None
        directors = names(next((line.split(":", 1)[1] for line in headings if line.startswith("Director:")), ""))
    elif host == "www.filmlinc.org":
        facts = {words(label): words(label.getnext()) for label in
                 page.xpath('//*[normalize-space(text())="DIRECTOR" or normalize-space(text())="YEAR" or normalize-space(text())="CAST"]')
                 if label.getnext() is not None}
        year, directors, cast = year_in(facts.get("YEAR")), names(facts.get("DIRECTOR")), names(facts.get("CAST"))
    elif host in {"nitehawkcinema.com", "quadcinema.com"}:
        movie = next((item for item in structured(page) if item.get("@type") == "Movie"), {})
        year = year_in(movie.get("dateCreated") or movie.get("datePublished"))
        credits = movie.get("director") or []
        directors = [person["name"] for person in ([credits] if isinstance(credits, dict) else credits) if person.get("name")]
        if host == "quadcinema.com":
            for item in page.find_class("credit-item"):
                label = one(item, "credit-label")
                if label is not None and words(label).casefold() == "starring":
                    cast = [words(person) for person in item.find_class("credit-name")]
            specs = page.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " film-title ")]/following-sibling::p[1]')
            if specs:
                year = year_in(words(specs[0])) or year
    else:
        first_paragraph = page.find(".//article//p")
        if first_paragraph is not None:
            lead = words(first_paragraph)
            if len(lead) < 100:
                year = year_in(lead)
                director = re.search(r"\b(?:Dir\.|Directed by)\s+([^.;]+)", lead, re.I)
                directors = names(director[1]) if director else []
    return credit(title, year, directors, cast) if year or directors or cast else None


def safely_read_credit(url, title):
    try:
        return venue_credit(title, url)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"venue credits: {title}: {error}", file=sys.stderr, flush=True)
        return None


def match_film(title, hint=None):
    title = re.sub(r"\s*\[(?:35mm|70mm|4K DCP)\]$|\s*\(Open Captioning\)$", "", title, flags=re.I)
    matches = request(action="wbsearchentities", search=title, language="en", type="item", limit=15)["search"]
    candidates = [item for item in matches
                  if normalize(title) in map(normalize, [item["label"], item.get("match", {}).get("text", "")])
                  and re.search(r"\bfilm\b", item.get("description", ""), re.I)]
    if not candidates:
        return None
    year = (hint or {}).get("year")
    if year:
        candidates = [item for item in candidates if str(year) in item.get("description", "")]
    directors = (hint or {}).get("directors", [])
    if len(candidates) > 1 and directors:
        matched = [item for item in candidates if any(normalize(director) in normalize(item["description"])
                                                      for director in directors)]
        if matched:
            candidates = matched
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
        programs = {}
        for key in VENUES:
            for row in read(key, {}).get("screenings", []):
                if row["program_url"] and row["date"] >= now.date().isoformat():
                    programs[row["program_url"]] = (row["title"], row.get("films", []))

        pending_source = {
            url: title for url, (title, billed) in programs.items()
            if urlsplit(url).netloc in CREDIT_HOSTS and not billed
            and now - datetime.fromisoformat(programs_cache.get(url, {}).get("venue_checked", "2000-01-01T00:00:00-05:00"))
            > timedelta(days=2)
        }
        if pending_source:
            with ThreadPoolExecutor(max_workers=4) as executor:
                jobs = {url: executor.submit(safely_read_credit, url, title) for url, title in pending_source.items()}
                for url, job in jobs.items():
                    entry = programs_cache.setdefault(url, {})
                    entry["venue_checked"] = now.isoformat()
                    if film := job.result():
                        entry["venue_film"] = film
                    write("credits", cache)
            print(f"venue credits: {len(pending_source)} film pages checked", flush=True)

        pending = {}
        for url, (title, billed) in programs.items():
            entry = programs_cache.get(url, {})
            if len(billed) > 1 or entry.get("film_ids"):
                continue
            checked = datetime.fromisoformat(entry.get("checked", "2000-01-01T00:00:00-05:00"))
            if now - checked > timedelta(days=7):
                hint = billed[0] if billed else entry.get("venue_film")
                pending[url] = (title, hint)
        blocked_until = read("metadata-retry", {}).get("after")
        if blocked_until and now < datetime.fromisoformat(blocked_until):
            return
        count = 0
        for url, (title, hint) in list(pending.items())[:18]:
            try:
                film = match_film(title, hint)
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
            programs_cache.setdefault(url, {}).update(checked=now.isoformat(), film_ids=[film["id"]] if film else [])
            write("credits", cache)
            count += bool(film)
        print(f"metadata: {count} new film matches; {len(pending)} programs considered for enrichment", flush=True)
