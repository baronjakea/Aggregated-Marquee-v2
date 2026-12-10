const form = document.querySelector("#filters");
const dateRail = document.querySelector(".date-rail");
let request;
let timeout;

function currentURL() {
  const params = new URLSearchParams(new FormData(form));
  for (const [name, value] of params) {
    if (value === "") params.delete(name);
  }
  return new URL(`${form.action}?${params}`);
}

async function update() {
  clearTimeout(timeout);
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const url = currentURL();

  try {
    const response = await fetch(url, { signal: controller.signal });
    if (!response.ok) throw new Error("Showtimes could not be loaded");
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const incoming = page.querySelector("#theater-results");
    const current = document.querySelector("#theater-results");
    current.replaceChildren(...incoming.childNodes);
    rememberDefaultOrder();
    if (place) sortTheaters();
    document.querySelector(".results-head h2").textContent = page.querySelector(".results-head h2").textContent;
    document.querySelector("#result-count").textContent = page.querySelector("#result-count").textContent;

    const dateLinks = page.querySelectorAll(".date-rail a");
    [...dateRail.querySelectorAll("a")].forEach((link, index) => {
      link.href = dateLinks[index].getAttribute("href");
      if (link.dataset.date === url.searchParams.get("date")) {
        link.setAttribute("aria-current", "date");
      } else {
        link.removeAttribute("aria-current");
      }
    });
    history.replaceState(null, "", url);
  } catch (error) {
    if (error.name !== "AbortError") window.location.assign(url);
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  update();
});
form.elements.q.addEventListener("input", () => {
  request?.abort();
  clearTimeout(timeout);
  timeout = setTimeout(update, 180);
});
form.addEventListener("change", (event) => {
  if (event.target.name !== "q") update();
});
dateRail.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-date]");
  if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  form.elements.date.value = link.dataset.date;
  update();
});

const proximity = document.querySelector("#proximity");
const proximityStatus = document.querySelector("#proximity-status");
const clearLocation = proximity.querySelector('[type="reset"]');
let place;
let locationRequest;
proximity.hidden = false;

function sortTheaters() {
  const results = document.querySelector("#theater-results");
  const theaters = [...results.querySelectorAll(".theater")];
  if (!place) {
    theaters.sort((a, b) => Number(a.dataset.order) - Number(b.dataset.order));
    for (const theater of theaters) {
      theater.querySelector(".distance").textContent = "";
      results.append(theater);
    }
    return;
  }
  const radians = (degrees) => degrees * Math.PI / 180;
  const originLat = radians(place.lat);
  const distances = theaters.map((theater) => {
    const lat = radians(Number(theater.dataset.lat));
    const lonDifference = radians(Number(theater.dataset.lon) - place.lon);
    const haversine = Math.sin((lat - originLat) / 2) ** 2
      + Math.cos(originLat) * Math.cos(lat) * Math.sin(lonDifference / 2) ** 2;
    return [theater, 3958.76 * 2 * Math.asin(Math.min(1, Math.sqrt(haversine)))];
  });
  distances.sort((a, b) => a[1] - b[1]);
  for (const [theater, miles] of distances) {
    theater.querySelector(".distance").textContent = ` · ${miles < 0.05 ? "<0.1" : miles.toFixed(1)} mi`;
    results.append(theater);
  }
}

function rememberDefaultOrder() {
  [...document.querySelectorAll(".theater")].forEach((theater, index) => {
    theater.dataset.order = index;
  });
}
rememberDefaultOrder();

proximity.addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = proximity.elements.near.value.trim();
  if (query.length < 3) {
    proximityStatus.textContent = "Enter a NYC street address or a 5-digit ZIP code.";
    return;
  }
  locationRequest?.abort();
  const controller = new AbortController();
  locationRequest = controller;
  proximityStatus.textContent = "Finding location…";
  clearLocation.hidden = false;
  try {
    const response = await fetch("/marquee/location", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query }),
      signal: controller.signal,
    });
    if (!response.ok) throw new Error();
    const match = await response.json();
    if (controller.signal.aborted) return;
    place = match;
    sortTheaters();
    proximityStatus.textContent = place
      ? `Straight-line distance from ${place.label}${place.zip ? " (ZIP center)" : ""}.`
      : "Location not found. Try adding a borough or entering a 5-digit ZIP code.";
  } catch (error) {
    if (error.name !== "AbortError") {
      place = null;
      sortTheaters();
      proximityStatus.textContent = "Location lookup is temporarily unavailable.";
    }
  }
});
proximity.addEventListener("reset", () => {
  locationRequest?.abort();
  place = null;
  clearLocation.hidden = true;
  proximityStatus.textContent = "";
  sortTheaters();
});
