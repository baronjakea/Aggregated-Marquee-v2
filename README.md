# NYC Marquee

Run the project hub and marquee from this directory.

```sh
python -m pip install -r requirements.txt
python app.py serve --port 3000
```

The hub lives at `/` and the marquee at `/marquee/`. The initial page includes the listings in HTML. Filters work as standard query parameters with optional JavaScript updates. The distance control sorts matching venues by straight-line miles from a NYC street address or the center of a US ZIP code. Address lookups use NYC GeoSearch and ZIP lookups use Zippopotam.us. The entered location stays out of the page URL and the app's saved data.

## Data jobs

The server refreshes showtimes on startup and about every six hours. The venue catalog and original IFC Center and Metrograph importers are in `catalog.py`. The additional importers in `venue_sources.py` cover BAM, Film at Lincoln Center, MoMA, both Nitehawk locations, Paris Theater, Quad Cinema, Roxy, and Film Noir Cinema. Screening-specific purchase links are used when published. Quad links to its daily ticket listings, and Film Noir links to its event page when it publishes no online checkout. An unsuccessful refresh preserves the previous snapshot for that venue.

The separate enrichment job runs hourly. Releases and credits come from the venue when available, with Wikidata used to fill gaps. The cache stores Wikidata films by ID and maps them back to the venue program. It starts with the program title and uses the billed year when available. Ambiguous and unmatched credits are left blank. Programs made up of several films can hold several IDs, but automatic credit matching currently handles single titles.

Use `python app.py refresh` or `python app.py enrich` to run either job manually. Use `serve --no-jobs` to inspect an existing snapshot without contacting the sources. The files live in `data/` by default, or the directory set in `MARQUEE_DATA`.
