# NYC Marquee

Run the project hub and marquee from this directory.

```sh
python -m pip install -r requirements.txt
python app.py serve --port 3000
```

The hub lives at `/` and the marquee at `/marquee/`. The initial page includes the listings in HTML. Filters work as standard query parameters with optional JavaScript updates.

## Data jobs

The server refreshes showtimes on startup and about every six hours. IFC Center and Metrograph each have an importer in `catalog.py`. An unsuccessful refresh preserves the previous snapshot for that venue.

The separate enrichment job runs hourly, stores individual film credits by Wikidata ID, and maps them back to the venue program. It starts with the program title and uses the billed year when available. Ambiguous and unmatched credits are left blank. Programs made up of several films can hold several IDs, but automatic credit matching currently handles single titles.

Use `python app.py refresh` or `python app.py enrich` to run either job manually. Use `serve --no-jobs` to inspect an existing snapshot without contacting the sources. The files live in `data/` by default, or the directory set in `MARQUEE_DATA`.
