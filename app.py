"""Serve a fast, server-rendered project hub and cached theater marquee."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from threading import Event, Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from catalog import NYC, VENUES, read, refresh
from geo import locate
from metadata import credit_cache, enrich, normalize

ROOT = Path(__file__).parent
MARQUEE = "/marquee/"


def clock(value):
    return datetime.strptime(value, "%H:%M").strftime("%-I:%M %p")


def option(value, label, selected):
    marker = " selected" if value == selected else ""
    return f'<option value="{escape(value)}"{marker}>{escape(label)}</option>'


def layout(title, content, on_marquee=False):
    project_link = '<a href="/marquee/" aria-current="page">NYC Marquee</a>' if on_marquee else '<a href="/marquee/">NYC Marquee</a>'
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><link rel="stylesheet" href="/static/style.css">
<link rel="icon" href="/static/icon.svg" type="image/svg+xml">
{'<script defer src="/static/filter.js"></script>' if on_marquee else ''}
</head>
<body>
<header class="site-header"><nav class="wrap top-nav" aria-label="Projects">
<a class="brand" href="/"><span class="brand-mark" aria-hidden="true">+</span> Project Shelf</a>
{project_link}
</nav></header>
{content}
</body>
</html>"""


def home():
    return layout("Project Shelf", """<main class="wrap home">
<h1>Projects</h1>
<a href="/marquee/" class="project-row">
  <span class="project-icon" aria-hidden="true">M</span>
  <span><strong>NYC Marquee</strong><span class="project-description">Showtimes at New York’s independent cinemas.</span></span>
  <span class="project-arrow" aria-hidden="true">↗</span>
</a>
</main>""")


def selected_time(value):
    return value if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) else ""


def marquee(query, now):
    args = {key: values[-1] for key, values in parse_qs(query).items()}
    today = now.date()
    week = [today + timedelta(days=offset) for offset in range(7)]
    days = {date.isoformat(): date for date in week}
    period = args.get("date", today.isoformat())
    if period not in {*days, "week"}:
        period = today.isoformat()
    theater = args.get("theater", "")
    if theater not in VENUES:
        theater = ""
    term = args.get("q", "")[:160]
    lower, upper = (selected_time(args.get(key, "")) for key in ("from", "until"))
    invalid_time = bool(lower and upper and lower > upper)
    filters = {key: value for key, value in (
        ("q", term), ("theater", theater), ("from", lower), ("until", upper)
    ) if value}
    tokens = normalize(term).split()
    metadata = credit_cache()
    panels = []
    show_count = 0
    any_data = False

    for key, venue in VENUES.items():
        snapshot = read(key, {})
        any_data |= bool(snapshot)
        if theater and theater != key:
            continue
        grouped = defaultdict(list)
        for row in snapshot.get("screenings", []):
            if row["date"] not in days or (period != "week" and period != row["date"]):
                continue
            if invalid_time or (lower and row["time"] < lower) or (upper and row["time"] > upper):
                continue
            program = metadata["programs"].get(row["program_url"], {})
            films = [metadata["films"][film_id] for film_id in program.get("film_ids", [])]
            venue_films = row.get("films") or ([program["venue_film"]] if program.get("venue_film") else [])
            if len(venue_films) == 1 and len(films) == 1:
                enriched, billed = films[0], venue_films[0]
                cast = dict.fromkeys([*billed.get("cast", []), *enriched.get("cast", [])])
                films = [{**enriched, **{key: value for key, value in billed.items() if value},
                          "cast": list(cast)}]
            elif venue_films:
                films = venue_films
            searchable = normalize(" ".join(
                [row["title"]] + [value for film in films
                                  for value in [film["title"], str(film.get("year") or ""), *film.get("directors", []), *film.get("cast", [])]]
            ))
            if all(token in searchable for token in tokens):
                grouped[row["date"]].append((row, films))
                show_count += 1
        if grouped:
            panels.append(panel(venue, grouped, days, period, snapshot["updated"], now))

    theater_options = option("", "All theaters", theater) + "".join(
        option(key, venue["name"], theater) for key, venue in VENUES.items()
    )
    tabs = []
    for value, date in [("week", None), *days.items()]:
        selected = ' aria-current="date"' if value == period else ""
        href = escape(MARQUEE + "?" + urlencode({**filters, "date": value}))
        if date is None:
            label = '<strong>Week</strong><small>7 days</small>'
        else:
            label = f'<strong>{"Today" if date == today else date.strftime("%a")}</strong><small>{date:%b} {date.day}</small>'
        tabs.append(f'<a href="{href}" data-date="{value}"{selected}>{label}</a>')
    date_label = "Next 7 days" if period == "week" else f"{days[period]:%A, %B} {days[period].day}"
    status = f"{show_count} {'screening' if show_count == 1 else 'screenings'} · {len(panels)} {'theater' if len(panels) == 1 else 'theaters'}"
    if invalid_time:
        empty = "Choose an end time at or after the start time."
    else:
        empty = "No screenings match these filters." if any_data else "Showtimes will appear after the first successful refresh."
    reset = f'<a href="{MARQUEE}">Clear filters</a>' if filters or period != today.isoformat() else ""
    listing = "".join(panels) or f'<div class="empty"><p>{empty}</p>{reset}</div>'
    return layout("NYC Marquee · Project Shelf", f"""
<main class="wrap">
<section class="hero"><div><h1>NYC Marquee<span>.</span></h1><p>Showtimes at New York’s independent cinemas.</p></div>
<span class="hero-mark" aria-hidden="true"><i></i><i></i><i></i></span></section>
<section class="browse" aria-label="Find screenings">
<nav class="date-rail" aria-label="Screening date">{''.join(tabs)}</nav>
<form id="filters" action="{MARQUEE}" method="get" class="filters">
<input type="hidden" name="date" value="{period}">
<label class="search"><span>Search</span><input name="q" type="search" placeholder="Film, director, or actor" value="{escape(term)}" maxlength="160" autocomplete="off"></label>
<label><span>Theater</span><select name="theater">{theater_options}</select></label>
<label><span>From</span><input type="time" name="from" value="{lower}"></label>
<label><span>Until</span><input type="time" name="until" value="{upper}"></label>
<button type="submit">Apply</button>
</form>
<form id="proximity" class="proximity" hidden>
  <label for="near">Sort by distance</label>
  <input id="near" name="near" type="search" placeholder="NYC address or ZIP code" maxlength="160" autocomplete="off" required>
  <button type="submit">Find nearest</button>
  <button type="reset" hidden>Clear</button>
  <p id="proximity-status" role="status"></p>
</form>
</section>
<section id="results" aria-label="Showtimes">
<div class="results-head"><h2>{date_label}</h2><span id="result-count" role="status" aria-live="polite">{status}</span></div>
<div id="theater-results">{listing}</div>
</section>
<footer class="page-footer">All times are New York local time.</footer>
</main>""", on_marquee=True)


def panel(venue, grouped, days, period, updated, now):
    content = []
    for day, entries in grouped.items():
        if period == "week":
            content.append(f'<h4 class="day-heading">{days[day]:%A, %B} {days[day].day}</h4>')
        programs = defaultdict(list)
        for row, films in entries:
            programs[(row["program_url"], row["title"])].append((row, films))
        content.append('<ul class="films">')
        for (_, title), screenings in programs.items():
            films = screenings[0][1]
            title_html = film_title(title, films)
            times = "".join(showtime(row, days[day]) for row, _ in screenings)
            content.append(f'<li class="film"><div>{title_html}</div><div class="times">{times}</div></li>')
        content.append('</ul>')
    stamp = datetime.fromisoformat(updated)
    stale = ' · Update overdue' if now - stamp > timedelta(hours=8) else ''
    freshness = f'<span class="freshness">Updated {stamp:%b %d}, {stamp:%-I:%M %p}{stale}</span>'
    lat, lon = venue["location"]
    return f"""
<article class="theater" data-lat="{lat}" data-lon="{lon}">
<header class="theater-head"><div><h3>{escape(venue["name"])}</h3><span>{escape(venue["area"])}<span class="distance"></span></span></div>{freshness}</header>
{''.join(content)}
</article>"""


def film_title(title, films):
    def description(film):
        year = film.get("year")
        director = ", ".join(film.get("directors", []))
        return " · ".join(part for part in (str(year) if year else "", director) if part)

    name = f'<span class="film-name">{escape(title)}</span>'
    if len(films) == 1 and (credit := description(films[0])):
        return f'{name} <span class="credits">({escape(credit)})</span>'
    if len(films) > 1:
        parts = [" · ".join(filter(None, (film["title"], description(film)))) for film in films]
        return f'{name}<span class="credits program-credits">{escape("; ".join(parts))}</span>'
    return name


def showtime(row, day):
    time = clock(row["time"])
    if row["sold_out"]:
        return f'<span class="ticket sold">{time} <small>Sold out</small></span>'
    ticket = row["ticket"]
    if ticket:
        label = escape(f'Buy tickets for {row["title"]}, {day:%B} {day.day} at {time}')
        return f'<a class="ticket" href="{escape(ticket)}" aria-label="{label}">{time}<span aria-hidden="true">↗</span></a>'
    if checkout := row.get("checkout"):
        label = escape(f'Find tickets for {row["title"]}, {day:%B} {day.day} at {time} in the theater schedule')
        return f'<a class="ticket" href="{escape(checkout)}" aria-label="{label}">{time}<small>Ticket listings</small></a>'
    if details := row.get("details"):
        label = escape(f'Event details for {row["title"]}, {day:%B} {day.day} at {time}')
        return f'<a class="ticket" href="{escape(details)}" aria-label="{label}">{time}<small>Event details</small></a>'
    return f'<span class="ticket unticketed">{time}</span>'



FILES = {
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/filter.js": ("filter.js", "text/javascript; charset=utf-8"),
    "/static/icon.svg": ("icon.svg", "image/svg+xml"),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in FILES:
            filename, media_type = FILES[url.path]
            self.respond((ROOT / "static" / filename).read_bytes(), media_type, "public, max-age=3600")
            return
        if url.path == "/":
            body = home()
        elif url.path in {"/marquee", MARQUEE}:
            body = marquee(url.query, datetime.now(NYC))
        else:
            self.send_error(404)
            return
        self.respond(body.encode("utf-8"), "text/html; charset=utf-8", "no-cache")

    def do_POST(self):
        if self.path != "/marquee/location":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 2048:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            address = payload["query"].strip()
            if not 3 <= len(address) <= 160:
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            self.send_error(400)
            return
        try:
            match = locate(address)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            self.respond(b'{"error":"Location lookup is temporarily unavailable."}', "application/json", "no-store", 503)
            return
        self.respond(json.dumps(match).encode("utf-8"), "application/json", "no-store")

    def respond(self, body, media_type, cache_control, status=200):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)


def run_job(job, interval, stop, initial_delay=0):
    if stop.wait(initial_delay):
        return
    while not stop.is_set():
        try:
            job()
        except Exception as error:
            print(f"{job.__name__}: {error}", flush=True)
        stop.wait(interval)


def serve(port, schedule):
    with ThreadingHTTPServer(("0.0.0.0", port), Handler) as server:
        stop = Event()
        if schedule:
            Thread(target=run_job, args=(refresh, 6 * 3600, stop), daemon=True).start()
            Thread(target=run_job, args=(enrich, 3600, stop, 20), daemon=True).start()
        print(f"NYC Marquee listening on port {port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=("serve", "refresh", "enrich"))
    cli.add_argument("--port", type=int, default=3000)
    cli.add_argument("--no-jobs", action="store_true", help="serve the snapshot without background jobs")
    args = cli.parse_args()
    if args.command == "serve":
        serve(args.port, not args.no_jobs)
    elif args.command == "refresh":
        raise SystemExit(0 if refresh() else 1)
    else:
        enrich()
