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
