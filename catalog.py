"""Venue adapters and atomic local storage for the marquee."""
import json
import os
import re
import sys
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from fcntl import LOCK_EX, flock
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from lxml import html

NYC = ZoneInfo("America/New_York")
DATA = Path(os.environ.get("MARQUEE_DATA", Path(__file__).parent / "data"))
VENUES = {
    "ifc": {"name": "IFC Center", "area": "Greenwich Village", "source": "https://www.ifccenter.com/"},
    "metrograph": {"name": "Metrograph", "area": "Lower East Side", "source": "https://metrograph.com/nyc/"},
}


def fetch(url):
    request = Request(url, headers={"User-Agent": "NYCMarquee/0.1 (public cinema listings index)"})
    with urlopen(request, timeout=12) as response:
        return response.read()


def read(name, default):
    try:
        return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write(name, value):
    DATA.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=DATA, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False, separators=(",", ":"))
            file.flush()
            temporary.replace(DATA / f"{name}.json")
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def job_lock(name):
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / f".{name}.lock").open("a") as file:
        flock(file, LOCK_EX)
        yield


def elements(node, class_name):
    return node.find_class(class_name)


def words(node):
    return " ".join(node.text_content().split())


def local_time(raw):
    return datetime.strptime(raw.upper().replace(" ", ""), "%I:%M%p").strftime("%H:%M")


def ticket_url(raw, host, parameter):
    url = (raw or "").strip().rstrip("&")
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.netloc.lower() == host and parse_qs(parts.query).get(parameter):
        return url
    return ""


def parse_ifc(document, today):
    rows = []
    for day in elements(document.get_element_by_id("js-showtimes-widget"), "daily-schedule"):
        heading = day.find("h3")
        if heading is None or not re.fullmatch(r"[A-Za-z]{3} [A-Za-z]{3} \d{1,2}", words(heading)):
            continue
        dates = [today + timedelta(days=offset) for offset in range(7)]
        dates = [date for date in dates if f"{date:%a %b} {date.day}" == words(heading)]
        if not dates:
            continue
        for listing in elements(day, "details"):
            film = listing.find(".//h3/a")
            if film is None:
                continue
            for group in elements(listing, "times"):
                for link in group.iter("a"):
                    url = ticket_url(link.get("href"), "tickets.ifccenter.com", "evtinfo")
                    if url:
                        rows.append(screening(dates[0], film, link, url))
    return rows


def parse_metrograph(document, today):
    rows = []
    for day in elements(document, "calendar-list-day"):
        match = re.fullmatch(r"calendar-list-day-(\d{4}-\d{2}-\d{2})", day.get("id", ""))
        if not match:
            continue
        when = date.fromisoformat(match[1])
        if not today <= when < today + timedelta(days=7):
            continue
        for listing in elements(day, "film-thumbnail"):
            titles = elements(listing, "title")
            if not titles or not words(titles[0]):
                continue
            for group in elements(listing, "showtimes"):
                for link in group.iter("a"):
                    url = ticket_url(link.get("href"), "t.metrograph.com", "txtSessionId")
                    sold_out = "sold_out" in link.classes
                    if url or sold_out:
                        rows.append(screening(when, titles[0], link, url, sold_out))
    return rows


def screening(day, film, showtime, url, sold_out=False):
    return {
        "date": day.isoformat(),
        "time": local_time(words(showtime)),
        "title": words(film),
        "program_url": film.get("href"),
        "ticket": url,
        "sold_out": sold_out,
    }


PARSERS = {"ifc": parse_ifc, "metrograph": parse_metrograph}


def refresh_venue(key, today):
    source = VENUES[key]["source"]
    rows = PARSERS[key](html.fromstring(fetch(source)), today)
    if not rows:
        raise ValueError("no recognizable screenings in the next seven days")
    unique = {(r["date"], r["time"], r["program_url"], r["ticket"]): r for r in rows}
    rows = sorted(unique.values(), key=lambda row: (row["date"], row["time"], row["title"]))
    write(key, {"updated": datetime.now(NYC).isoformat(), "screenings": rows})
    return len(rows)


def refresh():
    today = datetime.now(NYC).date()
    with job_lock("showtimes"), ThreadPoolExecutor(max_workers=len(VENUES)) as executor:
        jobs = {key: executor.submit(refresh_venue, key, today) for key in VENUES}
        succeeded = True
        for key, job in jobs.items():
            try:
                print(f"{key}: {job.result()} screenings", flush=True)
            except Exception as error:
                succeeded = False
                print(f"{key}: keeping the previous snapshot ({error})", file=sys.stderr, flush=True)
        return succeeded
