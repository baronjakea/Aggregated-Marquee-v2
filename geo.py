"""Resolve an entered New York City address or US ZIP code."""
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode

from catalog import fetch


def locate(query):
    if re.fullmatch(r"[0-9]{5}", query):
        try:
            match = json.loads(fetch(f"https://api.zippopotam.us/us/{query}"))["places"][0]
        except HTTPError as error:
            if error.code == 404:
                return None
            raise
        return {"lat": float(match["latitude"]), "lon": float(match["longitude"]),
                "label": f'{query} · {match["place name"]}, {match["state abbreviation"]}', "zip": True}

    street_number = re.match(r"^(\d+(?:-\d+)?[A-Za-z]?)\b", query)
    if not street_number:
        return None
    params = urlencode({"text": query, "layers": "venue", "size": 3})
    results = json.loads(fetch(f"https://geosearch.planninglabs.nyc/v2/search?{params}"))["features"]
    for match in results:
        properties = match["properties"]
        label = properties["label"]
        if properties.get("confidence", 0) >= 0.75 and label.split(" ", 1)[0].casefold() == street_number[1].casefold():
            lon, lat = match["geometry"]["coordinates"]
            return {"lat": lat, "lon": lon, "label": label, "zip": False}
    return None
