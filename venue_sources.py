"""Adapters for public venue schedules and venue-supplied film credits."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from lxml import html

NYC = ZoneInfo("America/New_York")


def text(node):
    return " ".join(node.text_content().split())


def one(node, class_name):
    matches = node.find_class(class_name)
    return matches[0] if matches else None


def dates(today):
    return [today + timedelta(days=offset) for offset in range(7)]


def starts(value):
    when = datetime.fromisoformat(value)
    return when.astimezone(NYC) if when.tzinfo else when


def clock(value):
    match = re.search(r"(\d{1,2})[:.](\d{2})\s*([ap])\.?\s*m\.?", value, re.I)
    return datetime.strptime("".join(match.groups()).upper() + "M", "%I%M%p").strftime("%H:%M") if match else ""


def credit(title, year=None, directors=(), cast=()):
    return {"title": title, "year": str(year) if year else None, "directors": list(directors), "cast": list(cast)}


def year_in(value):
    match = re.search(r"\b(?:18|19|20)\d{2}\b", value or "")
    return match[0] if match else None


def names(value):
    return [part.strip() for part in re.split(r",|\s+and\s+", value or "") if part.strip()]


def secure(url, hosts, path_pattern):
    parts = urlsplit(url or "")
    return url if parts.scheme == "https" and parts.netloc in hosts and re.fullmatch(path_pattern, parts.path) else ""


def row(day, time, title, program, ticket="", *, sold=False, films=(), checkout="", details=""):
    return {"date": day.isoformat(), "time": time, "title": title, "program_url": program,
            "ticket": ticket, "sold_out": sold, "films": list(films), "checkout": checkout, "details": details}


def detail_pages(urls, load):
    urls = list(dict.fromkeys(urls))
    with ThreadPoolExecutor(max_workers=3) as pool:
        yield from zip(urls, pool.map(load, urls))


def structured(page):
    for script in page.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            value = json.loads(script)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield from value.get("@graph", value.get("graph", [value]))
        elif isinstance(value, list):
            yield from value


def flight(page):
    chunks = []
    for script in page.xpath("//script/text()"):
        if script.startswith("self.__next_f.push([1,") and script.endswith(")"):
            chunks.append(json.loads(script[len("self.__next_f.push("):-1])[1])
    return "".join(chunks)


def nitehawk(document, today, source, load):
    allowed = dates(today)
    path = urlsplit(source).path
    rows = []
    for day in allowed:
        page = document if day == today else load(urljoin(source, f"{day}/"))
        schedule = page.get_element_by_id("buy-tickets-listview")
        for listing in schedule.find_class("show-container"):
            heading, film = one(listing, "show-title"), one(listing, "overlay-link")
            if heading is None or film is None:
                continue
            program = film.get("href", "").split("?")[0]
            for link in listing.find_class("showtime"):
                raw_date = link.getparent().get("data-date")
                time = clock(text(link))
                if not raw_date or not time:
                    continue
                when = datetime.fromtimestamp(int(raw_date), NYC).date()
                if when != day:
                    continue
                ticket = secure(link.get("href"), {"nitehawkcinema.com"}, path + r"purchase/\d+/")
                sold = bool({"sold", "sold-out", "sold_out", "showtime-sold-out"} & set(link.classes))
                if ticket or sold:
                    rows.append(row(day, time, text(heading), program, ticket, sold=sold))
    return rows


def lincoln(document, today, source, load):
    data = flight(document)
    marker = '"allShowtimes":'
    position = data.index(marker) + len(marker)
    films, _ = json.JSONDecoder().raw_decode(data[position:])
    allowed = dates(today)
    rows = []
    for film in films:
        program = urljoin(source, f'/films/{film["slug"]}/')
        for show in film["showtimes"]:
            day = date.fromisoformat(show["date"])
            if day not in allowed or show["venue"] == "Pass Venue":
                continue
            ticket = secure(show.get("ticketsUrl"), {"purchase.filmlinc.org"}, r"/\d+/\d+/?")
            details = program if not ticket else ""
            rows.append(row(day, clock(show["time"]), film["title"], program, ticket, details=details))
    return rows


def bam(document, today, source, load):
    programs = {}
    last_day = dates(today)[-1]
    for card in document.xpath('//*[@data-sort-title][@data-sort-genre="Film"]'):
        if date.fromisoformat(card.get("data-sort-date")[:10]) > last_day:
            continue
        paths = card.xpath('.//a[starts-with(@href, "/film/")]/@href')
        if paths:
            programs[urljoin(source, paths[0].split("#")[0])] = card.get("data-sort-title")
    rows = []
    for url, page in detail_pages(programs, load):
        title = programs[url]
        credited = one(page, "directedByText")
        bill = []
        if credited is not None:
            lines = [text(line) for line in credited.iter("span")]
            director = next((line[12:].strip() for line in lines if line.startswith("Directed by ")), "")
            year = next((value for line in lines if (value := year_in(line))), None)
            if year or director:
                bill = [credit(title, year, names(director))]
        for event in structured(page):
            if not event.get("startDate") or "EventCancelled" in event.get("eventStatus", ""):
                continue
            when = starts(event["startDate"])
            if when.date() not in dates(today):
                continue
            offer = event.get("offers") or {}
            ticket = secure(offer.get("url"), {"commerce.bam.org"}, r"/(?:booking/)?production/\d+/?")
            rows.append(row(when.date(), when.strftime("%H:%M"), title, url, ticket,
                            sold=offer.get("availability", "").endswith("/SoldOut"), films=bill,
                            details=url if not ticket else ""))
    return rows


def roxy(document, today, source, load):
    programs = []
    allowed = dates(today)
    for card in document.find_class("screening__card"):
        when = starts(card.get("data-datetime"))
        link = one(card, "screening__cta")
        if link is not None and when.date() in allowed:
            url = secure(link.get("href"), {"www.roxycinemanewyork.com"}, r"/screenings/[^/]+/?")
            if url:
                programs.append(url)
    rows = []
    for url, page in detail_pages(programs, load):
        heading = one(page, "event-hero__title")
        if heading is None:
            raise ValueError(f"missing Roxy film title at {url}")
        title = text(heading)
        info = one(page, "event-hero__info")
        labels = {text(label): label.getnext() for label in page.find_class("event-info__header")}
        directors = names(text(labels["Director"])) if labels.get("Director") is not None else []
        cast = [item.strip() for item in labels["Cast"].itertext() if item.strip()] if labels.get("Cast") is not None else []
        bill = [credit(title, year_in(text(info)) if info is not None else None, directors, cast)]
        for link in page.xpath('//a[@data-date][@data-time]'):
            ticket = secure(link.get("href"), {"ticketing.uswest.veezi.com"}, r"/purchase/\d+/?")
            day = date.fromisoformat(link.get("data-date"))
            time = clock(link.get("data-time"))
            if ticket and day in allowed and time:
                rows.append(row(day, time, title, url, ticket, films=bill))
    return rows


def moma(document, today, source, load):
    allowed = dates(today)
    urls = document.xpath('//a[starts-with(@href,"/calendar/events/")][.//p]/@href')
    # The calendar is chronological. Its first page covers the seven-day window.
    programs = list(dict.fromkeys(urljoin(source, url) for url in urls))
    rows = []
    for url, page in detail_pages(programs, load):
        for event in structured(page):
            if event.get("@type") != "ScreeningEvent" or not event.get("startDate"):
                continue
            when = starts(event["startDate"])
            if when.date() not in allowed or event.get("eventStatus", "").endswith("/EventCancelled"):
                continue
            title = event["name"]
            bill = []
            for movie in event.get("workPresented", []):
                movie_name = movie["name"]
                year = re.search(r"\s+((?:18|19|20)\d{2})$", movie_name)
                bill.append(credit(movie_name[:year.start()] if year else movie_name,
                                   year[1] if year else None, [person["name"] for person in movie.get("director", [])]))
            if len(bill) == 1 and re.search(r"\.\s+(?:18|19|20)\d{2}\.", title):
                title = bill[0]["title"]
            offers = event.get("offers", [])
            ticket = next((offer["url"] for offer in offers if offer.get("name") == "Reserve tickets"
                           and secure(offer.get("url"), {"membership.moma.org"}, r"/tickets/film/select")
                           and parse_qs(urlsplit(offer["url"]).query).get("occ_id")), "")
            rows.append(row(when.date(), when.strftime("%H:%M"), title, url, ticket, films=bill,
                            sold=any(offer.get("availability", "").endswith("/SoldOut") for offer in offers),
                            details=url if not ticket else ""))
    return rows


def quad(document, today, source, load):
    rows = []
    allowed = dates(today)
    for listing in document.find_class("grid-item"):
        film = listing.find("h4/a")
        if film is None:
            continue
        program = secure(film.get("href"), {"quadcinema.com"}, r"/film/[^/]+/?")
        if not program:
            continue
        for group in listing.find_class("showtimes-list"):
            for link in group.iter("a"):
                raw = urlsplit(link.get("href") or "")
                day_param = parse_qs(raw.query).get("date", [])
                if raw.hostname != "www.fandango.com" or not day_param:
                    continue
                day = date.fromisoformat(day_param[0])
                time = clock(text(link))
                if day in allowed and time:
                    checkout = urlunsplit(("https", raw.netloc, raw.path, raw.query, ""))
                    rows.append(row(day, time, text(film), program, checkout=checkout))
    return rows


def noir(document, today, source, load):
    events = []
    allowed = dates(today)
    for listing in document.find_class("eventlist-event--upcoming"):
        title, day, time = [one(listing, name) for name in ("eventlist-title-link", "event-date", "event-time-24hr-start")]
        if title is None or day is None or time is None:
            continue
        date_value = date.fromisoformat(day.get("datetime"))
        if date_value not in allowed:
            continue
        url = secure(urljoin(source, title.get("href")), {"www.filmnoircinema.com"}, r"/program/[^?#]+")
        if url:
            events.append((date_value, datetime.strptime(text(time), "%H:%M").strftime("%H:%M"), text(title), url))
    rows = []
    pages = dict(detail_pages((event[3] for event in events), load))
    for day, start, title, url in events:
        tickets = {urlsplit(a.get("href")).path for a in pages[url].xpath('//main//a[@href]')
                   if secure(a.get("href"), {"www.eventbrite.com"}, r"/e/[^/]+-tickets-\d+/?")}
        ticket = f"https://www.eventbrite.com{tickets.pop()}" if len(tickets) == 1 else ""
        rows.append(row(day, start, title, url, ticket, details=url if not ticket else ""))
    return rows


def paris(document, today, source, load_json):
    cms = flight(document)
    # Match the theater's film pages to Vista's identifiers for credit and program information.
    film_records = {}
    for match in re.finditer(r'"(?:VistaIDOverride|VistaID)":"(HO\d+)"', cms):
        cursor = match.start()
        for start in reversed([m.start() for m in re.finditer(r'"attributes":\{', cms[:cursor])][-3:]):
            try:
                record, _ = json.JSONDecoder().raw_decode(cms[start + len('"attributes":'):])
            except ValueError:
                continue
            if (record.get("VistaIDOverride") or record.get("VistaID")) == match[1]:
                film_records[match[1]] = record
                break
    rows = []
    for day in dates(today):
        data = load_json(urljoin(source, f"/api/showtimes/by-date?date={day}"))
        related = data["relatedData"]
        films = {film["id"]: film for film in related.get("films", [])}
        people = {person["id"]: person["name"] for person in related.get("castAndCrew", [])}

        def people_names(ids):
            return [" ".join(part.strip() for key in ("givenName", "middleName", "familyName")
                             if (part := people[i].get(key))) for i in ids if i in people]

        for show in data["showtimes"]:
            if show.get("eventId") or not re.fullmatch(r"\d+-\d+", show["id"]):
                continue
            when = starts(show["schedule"]["startsAt"])
            if when.date() not in dates(today):
                continue
            film = films.get(show["filmId"])
            if not film or not (title := film["title"].get("text")):
                continue
            record = film_records.get(film["id"], {})
            ticket = f'https://tickets.paristheaternyc.com/order/showtimes/{show["id"]}/seats'
            slug = record.get("Slug")
            program = urljoin(source, f"/film/{slug}") if slug else source + f'#film-{film["id"]}'
            bill = [credit(title, record.get("Year") or year_in(film.get("releaseDate")),
                           names(record.get("Director")) or people_names(film.get("directors", [])),
                           names(record.get("Cast")) or people_names(film.get("actors", [])))]
            rows.append(row(when.date(), when.strftime("%H:%M"), title, program, ticket,
                            sold=bool(show.get("isSoldOut")), films=bill))
    return rows


PARSERS = {
    "bam": bam, "lincoln": lincoln, "moma": moma, "nitehawk-williamsburg": nitehawk,
    "nitehawk-prospect": nitehawk, "paris": paris, "quad": quad, "roxy": roxy, "film-noir": noir,
}
