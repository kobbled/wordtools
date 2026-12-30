"use strict";
/* The bookshelf: rows of books by category, a grid once something is searched or filtered, and a panel for each book.
   What's shown is in the address, so Back, bookmarks and links work. */
const API = "/words/api/books";
const COVERS = "/content/gutenberg_en_all/covers/";
const PAGE = 48;
const FILTERS = ["category", "shelf", "subject", "author", "era", "level"];
const SORTS = { relevance: "Best match", popular: "Most read", title: "Title", author: "Author", new: "Newest on Gutenberg", oldest: "Written first",
  latest: "Written last", easy: "Easiest to read", hard: "Hardest to read", random: "Random" };
const $ = (id) => document.getElementById(id);
const count = (n) => n.toLocaleString("en");

function el(tag, props = {}, ...children) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...children.filter((c) => c != null && c !== false));
  return e;
}
async function get(url) {
  const r = await fetch(API + url);
  if (r.ok) return r.json();
  const why = await r.json().catch(() => ({}));
  throw new Error(typeof why.detail === "string" ? why.detail : `the server answered ${r.status}`);
}
function stored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
const store = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private window */ } };

// ---------- where we are ----------

let at = new URLSearchParams(location.search);
let asked = 0, shown = 0, total = 0, seed = 1 + Math.floor(Math.random() * 1e6), everyCategory = false;

const searching = () => ["q", ...FILTERS, "sort"].some((k) => at.get(k));
const query = () => { const p = new URLSearchParams(at); p.delete("book"); return p; };

function go(change, { replace = false } = {}) {
  const was = query().toString();
  for (const [key, value] of Object.entries(change)) {
    at.delete(key);
    for (const v of [value].flat()) if (v) at.append(key, v);
  }
  history[replace ? "replaceState" : "pushState"](null, "", at.size ? `?${at}` : "./");
  if (query().toString() !== was) list();
  sheet();
}
addEventListener("popstate", () => {
  const was = query().toString();
  at = new URLSearchParams(location.search);
  if (query().toString() !== was) list();
  sheet();
});

// ---------- covers ----------

function cover(b, eager) {
  const box = el("span", { className: "cover" });
  const drawn = el("span", { className: "drawn" }, el("b", { textContent: b.title }), el("i", { textContent: b.author }));
  drawn.style.setProperty("--hue", (b.id * 47) % 360);
  const img = el("img", { alt: "", loading: eager ? "eager" : "lazy", decoding: "async" });
  img.addEventListener("load", () => { if (img.naturalWidth > 20) (box.closest(".item") || box).classList.add("has"), box.classList.add("has"); });
  img.addEventListener("error", () => img.remove());
  img.src = `${COVERS}${b.id}_cover_image.jpg`;
  box.append(drawn, img);
  return box;
}

function item(b, words) {
  const a = el("a", { className: "item cover", href: `?${new URLSearchParams([...query(), ["book", b.id]])}`, title: words ? "" : `${b.title}\n${b.author}` });
  a.setAttribute("aria-label", `${b.title}, ${b.author}`);
  const face = cover(b);
  face.classList.add("face");
  a.append(face);
  if (words) a.append(el("span", { className: "words" }, el("b", { textContent: b.title }), el("span", { textContent: b.author })));
  a.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    go({ book: String(b.id) });
  });
  return a;
}

function row(name, books, all) {
  return el("section", { className: "row" },
    el("header", {}, el("h2", { textContent: name }), all && el("button", { className: "link", type: "button", textContent: all.text, onclick: all.go })),
    el("div", { className: "shelf" }, ...books.map((b) => item(b))));
}

// ---------- the list ----------

async function list() {
  const mine = ++asked;
  const grid = searching();
  $("q").value = at.get("q") || "";
  $("author").value = at.get("author") || "";
  $("subject").value = at.get("subject") || "";
  const sort = at.get("sort") || (at.get("q") ? "relevance" : "popular");
  $("sort").replaceChildren(...Object.entries(SORTS).filter(([k]) => k !== "relevance" || at.get("q"))
    .map(([value, text]) => el("option", { value, textContent: text, selected: value === sort })));
  $("active").replaceChildren(...FILTERS.flatMap((key) => at.getAll(key).map((value) => el("button", {
    type: "button", textContent: value, title: "Remove", onclick: () => go({ [key]: at.getAll(key).filter((v) => v !== value) }) }))));
  $("note").hidden = true;
  $("more").hidden = true;
  if (grid) $("rows").replaceChildren(); else $("grid").replaceChildren();
  if (!grid) $("heading").textContent = "Bookshelf";
  scrollTo(0, 0);
  try {
    const found = await get(`?${params(0, grid ? PAGE : 1)}`);
    if (mine !== asked) return;
    facets(found.facets);
    total = found.total;
    if (grid) {
      shown = found.books.length;
      $("heading").textContent = total === 1 ? "1 book" : `${count(total)} books`;
      $("grid").replaceChildren(...found.books.map((b) => item(b, true)));
      $("more").hidden = shown >= total;
      if (!total) say("No books match all of that. Remove a filter, or try fewer words.");
    } else {
      $("heading").textContent = `${count(total)} books`;
      const { shelves } = await get("/shelves");
      if (mine !== asked) return;
      const own = [["Recently viewed", stored("books.recent", [])], ["Reading list", stored("books.saved", [])]].filter(([, books]) => books.length);
      $("rows").replaceChildren(
        ...own.map(([name, books]) => row(name, books)),
        ...shelves.map((s) => row(s.name, s.books, { text: `All ${count(s.total)}`, go: () => go(s.kind ? { [s.kind]: s.name } : { sort: "popular" }) })));
    }
  } catch (e) {
    if (mine !== asked) return;
    $("grid").replaceChildren();
    say(`The books didn't load: ${e.message}`);
  }
}

function say(text) {
  $("note").textContent = text;
  $("note").hidden = false;
}

function params(offset, limit) {
  const p = query();
  p.set("offset", offset);
  p.set("limit", limit);
  p.set("seed", seed);
  if (offset) p.set("counts", false);
  return p;
}

let loading = false;
async function more() {
  if (loading || $("more").hidden) return;
  loading = true;
  const mine = asked;
  try {
    const found = await get(`?${params(shown, PAGE)}`);
    if (mine !== asked) return;
    shown += found.books.length;
    $("grid").append(...found.books.map((b) => item(b, true)));
    $("more").hidden = shown >= total || !found.books.length;
  } catch { /* the button stays, to try again */ } finally { loading = false; }
}
$("more").addEventListener("click", more);
new IntersectionObserver((seen) => { if (seen.some((s) => s.isIntersecting)) more(); }, { rootMargin: "900px" }).observe($("more"));

// ---------- filters ----------

function facets(got) {
  if (!got) return;
  for (const key of ["era", "level", "category"]) {
    const on = at.getAll(key);
    let choices = got[key];
    if (key === "category") {
      const hidden = choices.length - 12;
      $("all-categories").hidden = hidden <= 0;
      $("all-categories").textContent = everyCategory ? "Fewer" : `${hidden} more`;
      if (!everyCategory) choices = choices.filter(([name], i) => i < 12 || on.includes(name));
    }
    $(key).replaceChildren(...choices.map(([name, n]) => {
      const pressed = on.includes(name);
      const b = el("button", { type: "button", className: "choice", onclick: () => go({
        [key]: key === "category" ? (pressed ? on.filter((v) => v !== name) : [...on, name]) : pressed ? "" : name }) },
      el("span", { textContent: name }), el("span", { textContent: count(n) }));
      b.setAttribute("aria-pressed", pressed);
      return b;
    }));
    $(key).parentElement.hidden = !choices.length;
  }
  $("all-categories").onclick = () => { everyCategory = !everyCategory; facets(got); };
}

/** A box that looks up authors or subjects as you type. */
function lookup(key) {
  const box = $(key), options = $(`${key}-options`);
  let names = [], picked = -1, timer;
  const close = () => { clearTimeout(timer); timer = null; options.hidden = true; names = []; picked = -1; box.setAttribute("aria-expanded", false); };
  const mark = () => [...options.children].forEach((li, i) => li.setAttribute("aria-selected", i === picked));
  const pick = (name) => { close(); box.blur(); go({ [key]: name }); };
  box.addEventListener("input", () => {
    clearTimeout(timer);
    const q = box.value.trim();
    if (!q) return close();
    const mine = timer = setTimeout(async () => {
      const found = await get(`/names?${new URLSearchParams({ kind: key, q })}`).catch(() => []);
      if (timer !== mine) return;
      names = found;
      picked = -1;
      options.replaceChildren(...found.map((f) => {
        const li = el("li", { role: "option" }, f.name, el("span", { textContent: count(f.n) }));
        li.addEventListener("pointerdown", (e) => { e.preventDefault(); pick(f.name); });
        return li;
      }));
      options.hidden = !found.length;
      box.setAttribute("aria-expanded", !options.hidden);
    }, 150);
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { close(); box.value = at.get(key) || ""; }
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && names.length) {
      e.preventDefault();
      picked = e.key === "ArrowDown" ? (picked + 1) % names.length : (picked <= 0 ? names.length : picked) - 1;
      mark();
    }
    if (e.key === "Enter") {
      if (!box.value.trim()) pick("");
      else if (names.length) pick(names[Math.max(0, picked)].name);
    }
  });
  box.addEventListener("blur", () => { close(); box.value = at.get(key) || ""; });
}
lookup("author");
lookup("subject");

$("search").addEventListener("submit", (e) => { e.preventDefault(); $("q").blur(); go({ q: $("q").value.trim(), sort: "", book: "" }); });
$("q").addEventListener("search", () => { if (!$("q").value && at.get("q")) go({ q: "" }); });
$("sort").addEventListener("change", (e) => {
  if (e.target.value === "random") seed = 1 + Math.floor(Math.random() * 1e6);
  go({ sort: e.target.value });
});
$("show-filters").addEventListener("click", () => {
  const open = $("filters").classList.toggle("open");
  $("show-filters").setAttribute("aria-expanded", open);
});
$("surprise").addEventListener("click", async () => {
  const p = query();
  p.set("sort", "random");
  p.set("seed", 1 + Math.floor(Math.random() * 1e6));
  p.set("limit", 1);
  p.set("counts", false);
  const found = await get(`?${p}`).catch(() => null);
  if (found?.books.length) go({ book: String(found.books[0].id) });
});

// ---------- a book ----------

const dialog = $("book");
let opened = null;

function era(b) {
  if (b.year == null) return null;
  const year = b.year < 0 ? `${-b.year} BC` : String(b.year);
  return b.dated ? year : `around ${year} (estimate)`;
}

async function sheet() {
  const id = at.get("book");
  if (!id) {
    opened = null;
    if (dialog.open) dialog.close();
    return;
  }
  if (id === opened) return;
  opened = id;
  let b;
  try { b = await get(`/${encodeURIComponent(id)}`); } catch (e) {
    if (opened !== id) return;
    $("sheet").replaceChildren(closeBar(), el("p", { id: "book-title", textContent: `This book didn't load: ${e.message}` }));
    if (!dialog.open) dialog.showModal();
    return;
  }
  if (opened !== id) return;
  const slim = { id: b.id, title: b.title, author: b.author };
  store("books.recent", [slim, ...stored("books.recent", []).filter((x) => x.id !== b.id)].slice(0, 24));
  const filter = (key, value) => () => go({ q: "", sort: "", book: "", ...Object.fromEntries(FILTERS.map((f) => [f, ""])), [key]: value });
  const tags = (key, list) => el("div", { className: "tags" }, ...list.map((t) => el("button", { type: "button", textContent: t.name, title: `${count(t.n)} books`, onclick: filter(key, t.name) })));
  const facts = el("dl");
  const fact = (name, value) => { if (value) facts.append(el("dt", { textContent: name }), el("dd", { textContent: value })); };
  fact("Written", era(b));
  fact("Author", b.birth || b.death ? `${b.birth ?? "?"}–${b.death ?? ""}`.replace(/-(\d+)/g, "$1 BC") : "");
  fact("Read", b.downloads ? `${count(b.downloads)} downloads a month, no. ${count(b.place)}` : "");
  fact("Level", b.level && `${b.level} (reading ease ${Math.round(b.ease)})`);
  fact("Class", b.class);
  const saved = () => stored("books.saved", []);
  const keep = el("button", { type: "button", className: "btn" });
  const label = () => { keep.textContent = saved().some((x) => x.id === b.id) ? "On reading list ✓" : "Add to reading list"; };
  keep.onclick = () => {
    const list = saved();
    store("books.saved", list.some((x) => x.id === b.id) ? list.filter((x) => x.id !== b.id) : [slim, ...list]);
    label();
  };
  label();
  const wiki = (title, text) => title && el("a", { className: "btn", href: `/graph/?title=${title}`, textContent: text });
  $("sheet").replaceChildren(closeBar(),
    el("div", { className: "lead" }, cover(b, true), el("div", {},
      el("h2", { id: "book-title", textContent: b.title }),
      el("button", { type: "button", className: "link", textContent: b.author, onclick: filter("author", b.author) }), facts)),
    el("div", { className: "btns" },
      b.page && el("a", { className: "btn main", href: b.page, textContent: "Read" }),
      b.epub && el("a", { className: `btn${b.page ? "" : " main"}`, href: b.epub, download: "", textContent: "EPUB" }),
      keep, wiki(b.wiki, "Book on Wikipedia"), wiki(b.author_wiki, "Author on Wikipedia")),
    b.summary && el("p", { className: "summary", textContent: b.summary }),
    b.summary && b.auto && el("p", { className: "small", textContent: "Project Gutenberg's summary, written by a program. It can be wrong." }),
    ...(b.categories.length ? [el("h3", { textContent: "Categories" }), tags("category", b.categories)] : []),
    ...(b.shelves.length ? [el("h3", { textContent: "Bookshelves" }), tags("shelf", b.shelves)] : []),
    ...(b.subjects.length ? [el("h3", { textContent: "Subjects" }), tags("subject", b.subjects)] : []),
    ...(b.similar.length ? [el("h3", { textContent: "Similar books" }), el("div", { className: "shelf" }, ...b.similar.map((x) => item(x)))] : []),
    ...(b.more.length ? [el("h3", { textContent: `More by ${b.author}` }), el("div", { className: "shelf" }, ...b.more.map((x) => item(x)))] : []));
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}
const closeBar = () => el("div", { className: "top" }, el("button", { type: "button", className: "btn", textContent: "Close", onclick: () => go({ book: "" }) }));
dialog.addEventListener("cancel", (e) => { e.preventDefault(); go({ book: "" }); });
dialog.addEventListener("click", (e) => { if (e.target === dialog) go({ book: "" }); });

list();
sheet();
