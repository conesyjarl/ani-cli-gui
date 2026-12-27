"use strict";

const $ = (selector) => document.querySelector(selector);
const main = $("#main");
let api;
let view = 0; // goes up with every page change, so late answers for an old page are dropped
let current = () => open_("popular");
let back = current;
const meta = new Map(); // AniList details by "a<AniList id>" and "m<MAL id>"
const charts = {};
const titles = { popular: "Most popular on MyAnimeList", airing: "Top airing on MyAnimeList", top: "Top rated on MyAnimeList" };

// Text from the web only ever becomes text nodes and attributes here, never HTML.
function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, "");
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((c) => c != null && c !== false));
  return node;
}

function icon(path) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const shape = document.createElementNS(svg.namespaceURI, "path");
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}
const PLAY = "M7 4.500v15l12-7.500Z";
const SAVE = "M12 4v11m-5-4.500 5 5 5-5M5 20h14";

const picture = (url) => url && /^https:\/\//.test(url) &&
  h("img", { src: url, alt: "", loading: "lazy", draggable: "false", onerror: (e) => e.target.remove() });
const background = (url) => (url && /^https:\/\/[^"\\]+$/.test(url) ? `background-image:url("${url}")` : null);
const plain = (text) => new DOMParser().parseFromString(text || "", "text/html").body.textContent.replace(/\n{2,}/g, "\n").trim();
const note = (title, text, button) => h("div", { class: "note" }, h("strong", {}, title), text, button);
const loading = (text) => h("div", { class: "note", role: "status" }, h("div", { class: "spinner" }), text);
const message = (error) => String(error.message || error);

async function details(items) {
  const wanted = items.filter((i) => !find(i));
  for (const [key, arg, tag] of [["anilist", "id_in", "a"], ["mal", "idMal_in", "m"]]) {
    const ids = wanted.filter((i) => i[key] && (tag === "a" || !i.anilist)).map((i) => i[key]);
    for (let n = 0; n < ids.length; n += 50) {
      const query = `query($ids:[Int]){Page(perPage:50){media(${arg}:$ids,type:ANIME){id idMal title{english romaji} coverImage{extraLarge} bannerImage description format seasonYear averageScore genres episodes}}}`;
      const answer = await fetch("https://graphql.anilist.co", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ query, variables: { ids: ids.slice(n, n + 50) } }),
      });
      if (!answer.ok) throw new Error(`AniList answered ${answer.status}`);
      for (const m of (await answer.json()).data.Page.media) {
        meta.set("a" + m.id, m);
        if (m.idMal) meta.set("m" + m.idMal, m);
      }
    }
  }
}
const find = (item) => meta.get("a" + item.anilist) || meta.get("m" + item.mal);
const nameOf = (item) => find(item)?.title.english || find(item)?.title.romaji || item.title;

// Covers are decoration: without AniList the lists still work.
const tryDetails = (items) => details(items).catch((e) => console.warn("No covers:", e));

function page(name, again) {
  view++;
  current = again;
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.view === name) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  main.scrollTop = 0;
  return view;
}

function failed(error) {
  return note("That didn't work", message(error), h("button", { class: "primary", onclick: () => current() }, "Try again"));
}

function card(item, extra, index) {
  const m = find(item);
  const facts = extra || [m?.seasonYear, m?.format?.replace("_", " ")].filter(Boolean).join(" · ");
  return h("button", { class: "card", style: `animation-delay:${Math.min(index % 50, 16) * 25}ms`, onclick: () => show(item) },
    h("span", { class: "art" },
      picture(m?.coverImage.extraLarge),
      item.rank && h("span", { class: "badge" }, "#" + item.rank),
      m?.averageScore && h("span", { class: "badge score" }, "★ " + (m.averageScore / 10).toFixed(1))),
    h("b", {}, nameOf(item)),
    h("small", {}, facts));
}

function hero(item) {
  const m = find(item);
  if (!m?.bannerImage) return null;
  return h("section", { class: "hero", style: background(m.bannerImage) },
    h("div", {}, h("h1", {}, nameOf(item)), h("p", {}, plain(m.description)),
      h("button", { class: "primary", onclick: () => show(item) }, icon(PLAY), "Watch")));
}

async function open_(name) {
  const mine = page(name, () => open_(name));
  main.replaceChildren(loading("Loading…"));
  try {
    if (name === "history") {
      const items = await api.history();
      await tryDetails(items);
      if (mine !== view) return;
      if (!items.length) return main.replaceChildren(note("Nothing here yet", "Shows you watch or download appear here."));
      return main.replaceChildren(h("h1", {}, "Continue watching"),
        h("div", { class: "grid" }, items.map((i, n) => card(i, `Last: episode ${i.episode}`, n))));
    }
    const chart = (charts[name] ||= []);
    if (!chart.length) await extend(name);
    if (mine !== view) return;
    const grid = h("div", { class: "grid" }, chart.map((i, n) => card(i, null, n)));
    const more = h("button", { class: "soft more", onclick: async () => {
      more.disabled = true;
      try {
        const from = chart.length;
        await extend(name);
        grid.append(...chart.slice(from).map((i, n) => card(i, null, n)));
        more.textContent = "Show more";
      } catch (error) {
        more.textContent = `${message(error)}. Try again`;
      }
      more.disabled = false;
    } }, "Show more");
    main.replaceChildren(...[needs, hero(chart[0]), h("h1", {}, titles[name]), grid, more].filter(Boolean));
  } catch (error) {
    if (mine === view) main.replaceChildren(failed(error));
  }
}

async function extend(name) {
  const from = charts[name].length;
  const rows = await api.chart(name, from);
  await tryDetails(rows);
  if (charts[name].length === from) charts[name].push(...rows.map((r, n) => ({ ...r, rank: from + n + 1 })));
}

async function search(query) {
  const mine = page(null, () => search(query));
  main.replaceChildren(loading(`Searching for “${query}”…`));
  try {
    const items = await api.search(query);
    await tryDetails(items);
    if (mine !== view) return;
    main.replaceChildren(h("h1", {}, `Results for “${query}”`),
      h("div", { class: "grid" }, items.map((i, n) => card(i, null, n))));
  } catch (error) {
    if (mine !== view) return;
    main.replaceChildren(/No results/.test(message(error))
      ? note("No results", `Nothing matches “${query}”. Try the Japanese title or fewer words.`)
      : failed(error));
  }
}

async function episodeInfo(anilist) {
  if (!anilist) return {};
  try {
    const answer = await fetch(`https://api.ani.zip/mappings?anilist_id=${anilist}`);
    return (await answer.json()).episodes || {};
  } catch {
    return {}; // pictures and names only; the numbers come from ani-cli
  }
}

async function show(item) {
  if (!main.querySelector(".show")) back = current;
  const mine = page(null, () => show(item));
  if (!find(item)) await tryDetails([item]);
  const seen = (await api.history()).find((i) => i.anilist === (find(item)?.id || item.anilist))?.episode;
  if (mine !== view) return;

  const m = find(item);
  const watch = h("button", { class: "primary", disabled: true }, icon(PLAY), "Watch");
  const list = h("div", { class: "episodes" }, loading("Looking for episodes…"));
  const facts = [m?.averageScore && "★ " + (m.averageScore / 10).toFixed(1), m?.seasonYear, m?.format?.replace("_", " "), ...(m?.genres || [])];
  main.replaceChildren(
    h("div", { class: "backdrop", style: background(m?.bannerImage || m?.coverImage.extraLarge) }),
    h("div", { class: "show" },
      h("div", { class: "about" },
        h("button", { class: "soft", onclick: () => back() }, "‹ Back"),
        m && h("img", { class: "cover", src: m.coverImage.extraLarge, alt: "" }),
        h("h1", {}, nameOf(item)),
        h("ul", { class: "chips" }, facts.filter(Boolean).map((f) => h("li", {}, String(f)))),
        watch, h("p", {}, plain(m?.description))),
      list));
  main.focus();

  let found, info;
  try {
    [found, info] = await Promise.all([
      api.show([item.title, m?.title.english, m?.title.romaji], m?.id || item.anilist || 0, m?.idMal || item.mal || 0),
      episodeInfo(m?.id || item.anilist),
    ]);
  } catch (error) {
    if (mine === view) list.replaceChildren(failed(error));
    return;
  }
  if (mine !== view) return;

  const eps = found.episodes;
  const next = seen ? eps[eps.indexOf(seen) + 1] || seen : eps[0];
  watch.disabled = false;
  watch.lastChild.textContent = seen ? `Continue with episode ${next}` : `Watch episode ${next}`;
  watch.addEventListener("click", () => start(found, next, next, false));

  const rows = eps.map((ep) => {
    const e = info[ep] || {};
    const name = e.title?.en || e.title?.["x-jat"] || `Episode ${ep}`;
    return h("div", { class: ep === seen ? "episode last" : "episode", "data-text": `${ep} ${name}`.toLowerCase() },
      h("button", { class: "open", onclick: () => start(found, ep, ep, false) },
        h("span", { class: "thumb" }, ep, picture(e.image), icon(PLAY)),
        h("span", {}, h("b", {}, name),
          h("small", {}, [`Episode ${ep}`, e.airDate, ep === seen && "last watched"].filter(Boolean).join(" · ")))),
      h("button", { class: "save", "aria-label": `Download episode ${ep}`, title: "Download", onclick: () => start(found, ep, ep, true) }, icon(SAVE)));
  });
  const choice = (label, value) => {
    const select = h("select", { "aria-label": label }, eps.map((e) => h("option", {}, e)));
    select.value = value;
    return select;
  };
  const from = choice("First episode", next);
  const to = choice("Last episode", eps.at(-1));
  const range = (download) => () => {
    const ends = [eps.indexOf(from.value), eps.indexOf(to.value)].sort((a, b) => a - b);
    start(found, eps[ends[0]], eps[ends[1]], download);
  };
  const rangeRow = h("div", { class: "range", hidden: true }, "From", from, "to", to,
    h("button", { class: "soft", onclick: range(false) }, "Play"), h("button", { class: "soft", onclick: range(true) }, "Download"));
  list.replaceChildren(
    h("div", { class: "tools" },
      h("input", { type: "search", placeholder: `Find in ${eps.length} episode${eps.length > 1 ? "s" : ""}`, "aria-label": "Find an episode", oninput: (e) => {
        const words = e.target.value.trim().toLowerCase();
        for (const row of rows) row.hidden = !row.dataset.text.includes(words);
      } }),
      eps.length > 1 && h("button", { class: "soft", onclick: () => { rangeRow.hidden = !rangeRow.hidden; } }, "Several…"),
      rangeRow),
    h("div", { class: "list" }, rows));
  // Scrolls only the episode list; scrollIntoView would move the whole page too.
  const last = list.querySelector(".last");
  if (last) last.parentNode.scrollTop = last.offsetTop - last.parentNode.offsetTop - 8;
}

// Playing and downloads

const LABELS = { next: "Next episode", replay: "Replay", previous: "Previous", change_quality: "Quality" };
let localError = null;
let drawn = "";

async function start(found, first, last, download) {
  try {
    localError = null;
    await api.play(found, first, last, download);
  } catch (error) {
    localError = message(error);
  }
  poll();
}

async function poll() {
  const jobs = await api.jobs();
  if (localError) jobs.push({ id: 0, kind: "play", title: "Could not start", about: "", text: localError, menu: [], state: "failed" });
  const now = JSON.stringify(jobs);
  if (now === drawn) return; // keeps keyboard focus on the buttons
  drawn = now;
  $("#dock").replaceChildren(...jobs.map((job) => {
    const percent = job.kind === "download" && job.state === "busy" && job.text.match(/([\d.]+)%/);
    const state = { done: job.kind === "download" ? "Saved" : job.kind === "update" ? job.text : "Finished", failed: job.text || "Failed", menu: job.text, busy: job.text }[job.state];
    const options = job.menu.filter((o) => o !== "quit" && o !== "select");
    return h("div", { class: `job ${job.state}`, role: "status" },
      h("div", { class: "row" },
        h("div", { class: "what" }, h("b", {}, [job.title, job.about].filter(Boolean).join(" · ")), h("small", { title: state }, state)),
        h("button", { class: "soft", onclick: async () => {
          if (job.id) await api.stop(job.id); else localError = null;
          poll();
        } }, job.state === "busy" || job.state === "menu" ? "Stop" : "Close")),
      percent && h("progress", { max: 100, value: percent[1] }),
      options.length > 0 && h("div", { class: "menu" }, options.map((o) =>
        h("button", { class: "soft", onclick: async () => { await api.reply(job.id, o); poll(); } }, LABELS[o] || o))));
  }));
  // Room below the lists, so the dock never hides their end.
  document.body.style.setProperty("--dock", $("#dock").offsetHeight + "px");
}

// Start

let needs = null;

function drawNeeds(missing) {
  const lines = [];
  if (missing.git) lines.push(["ani-cli needs Git for Windows.", "winget install Git.Git"]);
  if (missing.player) lines.push(["To watch, install a video player.", missing.windows ? "winget install shinchiro.mpv" : "brew install --cask iina"]);
  return lines.length ? h("div", { class: "need" }, lines.map(([text, command]) => h("div", {}, text, " ", h("code", {}, command))),
    h("small", {}, `Run it in ${missing.windows ? "PowerShell" : "Terminal"}, then start this app again.`)) : null;
}

function drawSettings(s) {
  $("#quality").value = s.quality;
  $("#dub").checked = s.dub;
  $("#folder").textContent = s.folder;
}

function toggleSettings(open) {
  $("#settings").hidden = !open;
  $("#gear").setAttribute("aria-expanded", open);
}

async function init() {
  api = window.pywebview.api;
  $("#home").onclick = () => open_("popular");
  for (const button of document.querySelectorAll("nav button")) button.onclick = () => open_(button.dataset.view);
  $("#search").onsubmit = (event) => {
    event.preventDefault();
    const query = $("#search input").value.replace(/^[-\s]+/, "").trim();
    if (query) search(query);
  };
  $("#gear").onclick = () => toggleSettings($("#settings").hidden);
  document.addEventListener("pointerdown", (e) => { if (!e.target.closest("#settings, #gear")) toggleSettings(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#settings").hidden) { toggleSettings(false); $("#gear").focus(); }
    else if (main.querySelector(".show")) back();
  });
  $("#quality").onchange = (e) => api.save({ quality: e.target.value });
  $("#dub").onchange = (e) => api.save({ dub: e.target.checked });
  $("#pick").onclick = async () => drawSettings(await api.pick_folder());
  $("#update").onclick = async () => { toggleSettings(false); await api.update(); poll(); };
  drawSettings(await api.settings());
  needs = drawNeeds(await api.missing());
  setInterval(poll, 700);
  open_("popular");
}

if (window.pywebview?.api) init();
else window.addEventListener("pywebviewready", init);
