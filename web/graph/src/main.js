/*! wiki-graph (c) 2022-present Peter Blinov, vs (c) 2018-2026 Andrei Kashcha, MIT. All notices: THIRD-PARTY.txt */
import createGraph from "ngraph.graph";
import createRenderer from "./renderer";

const API = "/words/api/wiki";
const $ = (id) => document.getElementById(id);
const label = (title) => title.replaceAll("_", " ");
const page = $("page"), frame = $("article"), note = $("note"), card = $("card"), box = $("q"), list = $("suggestions");

let book = "";            // "/content/wikipedia_en_all_maxi/", learned from the first answer
let centre = null;        // the article in the middle of the graph
let reading = null;       // the one that's open
let nodes = new Set();
let asked = 0;            // answers to anything but the last question are dropped
// until it's chosen, one step where there's no room to read two
let depth = Number(localStorage.getItem("graph.depth")) || (innerWidth < 1300 ? 1 : 2);
let trail = JSON.parse(sessionStorage.getItem("graph.trail") || "[]");

const renderer = createRenderer($("graph"), { label, onOpen: (t) => go(t, centre), onCentre: (t) => go(reading, t), onHover: hover });

async function ask(path, params) {
  const r = await fetch(`${API}/${path}?${new URLSearchParams(params)}`);
  if (r.ok) return r.json();
  const why = await r.json().catch(() => ({}));
  throw Object.assign(new Error(why.detail || `The server answered ${r.status}`), { status: r.status });
}

// ---------- where we are: ?title= is the open article, &centre= the middle of the graph when it's another one ----------

function address() {
  const p = new URLSearchParams();
  if (reading) p.set("title", reading);
  if (centre && centre !== reading) p.set("centre", centre);
  return p.size ? `?${p}` : "./";
}

/** Open an article, with a graph around `middle`. Either may stay as it is. */
async function go(title, middle, { push = true } = {}) {
  hover(null);
  note.hidden = true;
  const moved = middle !== centre;
  const opened = title !== reading;
  if (!moved && !opened) {
    show("article");
    return;
  }
  centre = middle;
  reading = title;
  if (push) history.pushState(null, "", address());
  page.classList.toggle("empty", !centre);
  page.classList.toggle("closed", !reading);
  if (!centre) {
    renderer.clear();
    document.title = "Wikipedia graph";
    return;
  }
  if (opened && reading) open(reading);
  if (opened && push) show(moved || !reading ? "graph" : "article");
  renderer.mark(reading);
  names();
  if (moved) await draw(middle);
}

/** Go to an article from outside the graph. If the graph already shows it, the graph stays where it is. */
function visit(title) {
  return go(title, centre && nodes.has(title) ? centre : title);
}

async function draw(title) {
  const mine = ++asked;
  page.classList.add("busy");
  try {
    const got = await ask("graph", { title, depth, branch: 4 });
    if (mine !== asked) return;
    book = got.page.slice(0, got.page.lastIndexOf("/") + 1);
    if (got.title !== title) {          // a redirect: use the article's own name
      if (reading === title) reading = got.title;
      centre = got.title;
      history.replaceState(null, "", address());
    }
    const graph = createGraph();
    graph.maxDepth = depth;
    nodes = new Set(got.nodes.map((n) => n.id));
    for (const n of got.nodes) graph.addNode(n.id, { depth: n.depth });
    for (const [from, to] of got.links) graph.addLink(from, to);
    renderer.render(graph);
    renderer.mark(reading);
    $("source").textContent = {
      readers: "Linked by what readers opened next",
      links: "Few people read this one, so it's linked by its own text",
      both: "Linked by what readers opened next, and by its own text",
    }[got.source];
    names();
    remember(centre);
  } catch (e) {
    if (mine !== asked) return;
    renderer.clear();
    nodes = new Set();
    note.textContent = e.status === 404 ? `There's no article called “${label(title)}”.` : `The graph didn't load. ${e.message}`;
    note.hidden = false;
  } finally {
    if (mine === asked) page.classList.remove("busy");
  }
}

function names() {
  document.title = `${label(reading || centre)} · Wikipedia graph`;
  $("reading").textContent = reading ? label(reading) : "";
  $("recentre").hidden = !reading || reading === centre;
}

// ---------- the article ----------

/** location.replace, so the frame adds nothing to the browser's history: Back is ours. */
function open(title) {
  page.classList.add("loading");
  const to = `${book || "/content/wikipedia_en_all_maxi/"}${encodeURIComponent(title)}`;
  $("kiwix").href = `/viewer#${to.replace("/content/", "")}`;
  frame.contentWindow.location.replace(to);
}

/** The article an address inside the frame points to, or null for a file, a note or another site. */
function article(url) {
  const at = new URL(url);
  if (at.origin !== location.origin || !book || !at.pathname.startsWith(book)) return null;
  const title = decodeURIComponent(at.pathname.slice(book.length));
  return !title || title.startsWith("_") || /^[A-Z][A-Za-z_]+:(?!_)/.test(title) ? null : title;
}

frame.addEventListener("load", () => {
  let doc;
  try { doc = frame.contentDocument; } catch { /* another site */ }
  if (!doc || frame.contentWindow.location.href === "about:blank") return;
  page.classList.remove("loading");
  doc.addEventListener("click", (e) => {
    const a = e.target.closest?.("a[href]");
    if (!a || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (a.getAttribute("href").startsWith("#")) return;
    const title = article(a.href);
    if (title && title !== reading) {
      e.preventDefault();
      visit(title);
    }
  });
});

// ---------- a card about the box under the pointer ----------

let timer, shown = null;
const summaries = new Map();

function summary(title) {
  if (!summaries.has(title)) {
    summaries.set(title, ask("summary", { title }).catch((e) => {
      summaries.delete(title);
      return { text: e.status === 404 ? "This article isn't in the offline copy." : "The summary didn't load." };
    }));
  }
  return summaries.get(title);
}

function hover(title, ui, touch) {
  clearTimeout(timer);
  if (!title) {
    timer = setTimeout(() => { card.hidden = true; shown = null; }, shown ? 180 : 0);
    return;
  }
  timer = setTimeout(async () => {
    shown = title;
    const at = ui.getBoundingClientRect();
    card.classList.toggle("touch", touch);
    $("card-title").textContent = label(title);
    $("card-text").textContent = "Loading…";
    $("card-image").hidden = true;
    $("card-centre").hidden = title === centre;
    card.hidden = false;
    place(at);
    const s = await summary(title);
    if (shown !== title) return;
    $("card-text").textContent = s.text || "No introduction.";
    if (s.image) {
      $("card-image").src = s.image;
      $("card-image").hidden = false;
    }
    place(at);
  }, touch ? 0 : 260);
}

function place(at) {
  if (card.classList.contains("touch")) {
    card.style.left = card.style.top = "";
    return;
  }
  const area = $("left").getBoundingClientRect();
  const w = card.offsetWidth, h = card.offsetHeight;
  const x = Math.min(Math.max(at.left + at.width / 2 - w / 2, area.left + 8), area.right - w - 8);
  const under = at.bottom + 8 + h < area.bottom;
  card.style.left = `${Math.max(8, x) - area.left}px`;
  card.style.top = `${Math.max(8, (under ? at.bottom + 8 : at.top - h - 8) - area.top)}px`;
}

card.addEventListener("pointerenter", () => clearTimeout(timer));
card.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") hover(null); });
$("card-image").addEventListener("error", () => { $("card-image").hidden = true; });
$("card-read").addEventListener("click", () => go(shown, centre));
$("card-centre").addEventListener("click", () => go(reading, shown));
$("graph").addEventListener("pointerdown", (e) => { if (!e.target.closest(".node")) hover(null); });

// ---------- search ----------

let options = [], picked = -1, typing, optionsFor = "";

function choose(i) {
  picked = i;
  [...list.children].forEach((li, n) => li.setAttribute("aria-selected", n === i));
  box.setAttribute("aria-activedescendant", i < 0 ? "" : `s${i}`);
}

function close() {
  clearTimeout(typing);
  typing = null;
  list.hidden = true;
  box.setAttribute("aria-expanded", false);
  options = [];
  picked = -1;
}

box.addEventListener("input", () => {
  clearTimeout(typing);
  const q = box.value.trim();
  if (!q) return close();
  const mine = typing = setTimeout(async () => {
    const found = await ask("suggest", { q, limit: 10 }).catch(() => []);
    if (typing !== mine) return;
    options = found;
    optionsFor = q;
    list.replaceChildren(...found.map((s, i) => {
      const li = document.createElement("li");
      li.id = `s${i}`;
      li.role = "option";
      li.textContent = s.name;
      li.addEventListener("pointerdown", (e) => { e.preventDefault(); search(s.title); });
      return li;
    }));
    choose(-1);
    list.hidden = !found.length;
    box.setAttribute("aria-expanded", !list.hidden);
  }, 160);
});
box.addEventListener("keydown", (e) => {
  if (e.key === "Escape") close();
  if ((e.key === "ArrowDown" || e.key === "ArrowUp") && options.length) {
    e.preventDefault();
    choose((picked + (e.key === "ArrowDown" ? 1 : options.length + (picked < 0 ? 1 : 0) - 1)) % options.length);
  }
});
box.addEventListener("blur", close);
$("search").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = box.value.trim();
  // what's typed, unless it's only the start of the first suggestion
  const exact = options.find((o) => o.name.toLowerCase() === q.toLowerCase());
  const first = optionsFor === q ? options[0] : null; // not one for fewer letters, when Enter comes quickly
  if (q) search((options[picked] || exact || first)?.title || q);
});

function search(title) {
  close();
  box.value = "";
  box.blur();
  visit(title.replaceAll(" ", "_"));
}

// ---------- the rest of the page ----------

function remember(title) {
  trail = [...trail.filter((t) => t !== title), title].slice(-8);
  sessionStorage.setItem("graph.trail", JSON.stringify(trail));
  $("trail").replaceChildren(...trail.map((t) => {
    const b = document.createElement("button");
    b.textContent = label(t);
    b.className = t === centre ? "on" : "";
    b.addEventListener("click", () => go(t, t));
    return b;
  }));
  $("trail").scrollLeft = 1e6;
}

/** On a phone only one half shows. */
function show(half) {
  page.dataset.show = half;
  $("show-graph").setAttribute("aria-pressed", half === "graph");
  $("show-article").setAttribute("aria-pressed", half === "article");
}
$("show-graph").addEventListener("click", () => show("graph"));
$("show-article").addEventListener("click", () => {
  if (!reading && centre) go(centre, centre);
  show("article");
});

function setDepth(d) {
  depth = d;
  $("depth-1").setAttribute("aria-pressed", d === 1);
  $("depth-2").setAttribute("aria-pressed", d === 2);
}
for (const d of [1, 2]) $(`depth-${d}`).addEventListener("click", () => { localStorage.setItem("graph.depth", d); setDepth(d); if (centre) draw(centre); });
setDepth(depth);

$("fit").addEventListener("click", () => renderer.fit(true));
$("recentre").addEventListener("click", () => go(reading, reading));
$("close").addEventListener("click", () => { go(null, centre); show("graph"); });
$("random").addEventListener("click", async () => {
  const got = await ask("random", {}).catch(() => null);
  if (got) go(got.title, got.title);
});

const divider = $("divider");
const share = (x) => {
  const part = Math.min(0.8, Math.max(0.2, x));
  page.style.setProperty("--left", `${part * 100}%`);
  localStorage.setItem("graph.left", part);
};
if (localStorage.getItem("graph.left")) share(+localStorage.getItem("graph.left"));
divider.addEventListener("pointerdown", (e) => {
  divider.setPointerCapture(e.pointerId);
  page.classList.add("dragging");       // or the frame would swallow the pointer
});
divider.addEventListener("pointermove", (e) => { if (divider.hasPointerCapture(e.pointerId)) share(e.clientX / innerWidth); });
divider.addEventListener("lostpointercapture", () => page.classList.remove("dragging"));
divider.addEventListener("keydown", (e) => {
  const step = { ArrowLeft: -0.05, ArrowRight: 0.05 }[e.key];
  if (step) share($("left").offsetWidth / innerWidth + step);
});

addEventListener("popstate", restore);
function restore() {
  const p = new URLSearchParams(location.search);
  if (p.get("find")) {          // what was typed on the front page: the closest title
    const q = p.get("find");
    history.replaceState(null, "", "./");
    ask("suggest", { q, limit: 5 }).catch(() => []).then((found) => {
      const best = found.find((o) => o.name.toLowerCase() === q.toLowerCase()) || found[0];
      go(best?.title || q, best?.title || q, { push: false }).then(() => history.replaceState(null, "", address()));
    });
    return;
  }
  const title = p.get("title")?.replaceAll(" ", "_") || null;
  const middle = p.get("centre")?.replaceAll(" ", "_") || title;
  if (title !== reading || middle !== centre) go(title, middle, { push: false });
}

ask("start", {}).then(({ topics }) => {
  $("topics").replaceChildren(...Object.entries(topics).map(([name, titles]) => {
    const part = document.createElement("section");
    const h = document.createElement("h2");
    h.textContent = name;
    part.append(h, ...titles.map((t) => {
      const a = document.createElement("a");
      a.href = `?title=${encodeURIComponent(t)}`;
      a.textContent = label(t);
      a.addEventListener("click", (e) => { if (!e.ctrlKey && !e.metaKey) { e.preventDefault(); go(t, t); } });
      return a;
    }));
    return part;
  }));
}).catch(() => {});
show("graph");
restore();
