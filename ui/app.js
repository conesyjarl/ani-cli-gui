"use strict";

const $ = (selector) => document.querySelector(selector);
const main = $("#main");
let api;
let view = 0; // goes up with every page change, so late answers for an old page are dropped
let current = () => open_("popular");
let back = current;
const meta = new Map(); // AniList details by "a<AniList id>" and "m<MAL id>"
const charts = {};
const titles = { popular: "Popular on MyAnimeList", airing: "Airing now" };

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

function card(item, extra) {
  const m = find(item);
  return h("button", { class: "card", onclick: () => show(item) },
    picture(m?.coverImage.extraLarge) || h("span", { class: "blank" }),
    h("b", {}, nameOf(item)),
    extra && h("small", {}, extra));
}

function hero(item) {
  const m = find(item);
  if (!m?.bannerImage) return null;
  return h("section", { class: "hero", style: background(m.bannerImage) },
    h("h1", {}, nameOf(item)),
    h("button", { class: "primary", onclick: () => show(item) }, icon(PLAY), "Watch"));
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
        h("div", { class: "grid" }, items.map((i) => card(i, `Episode ${i.episode}`))));
    }
    const chart = (charts[name] ||= []);
    if (!chart.length) await extend(name);
    if (mine !== view) return;
    const grid = h("div", { class: "grid" }, chart.map((i) => card(i)));
    const more = h("button", { class: "soft more", onclick: async () => {
      more.disabled = true;
      try {
        const from = chart.length;
        await extend(name);
        grid.append(...chart.slice(from).map((i) => card(i)));
        more.textContent = "Show more";
      } catch (error) {
        more.textContent = `${message(error)}. Try again`;
      }
      more.disabled = false;
    } }, "Show more");
    main.replaceChildren(...[hero(chart[0]), needs, h("h1", {}, titles[name]), grid, more].filter(Boolean));
  } catch (error) {
    if (mine === view) main.replaceChildren(failed(error));
  }
}

async function extend(name) {
  const from = charts[name].length;
  const rows = await api.chart(name, from);
  await tryDetails(rows);
  if (charts[name].length === from) charts[name].push(...rows);
}

async function search(query) {
  const mine = page(null, () => search(query));
  main.replaceChildren(loading(`Searching for “${query}”…`));
  try {
    const items = await api.search(query);
    await tryDetails(items);
    if (mine !== view) return;
    main.replaceChildren(h("h1", {}, `Results for “${query}”`),
      h("div", { class: "grid" }, items.map((i) => card(i))));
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
  const facts = [m?.seasonYear, m?.format?.replace("_", " "), m?.averageScore && "★ " + (m.averageScore / 10).toFixed(1)];
  main.replaceChildren(
    h("div", { class: "backdrop", style: background(m?.bannerImage || m?.coverImage.extraLarge) }),
    h("div", { class: "show" },
      h("div", { class: "about" },
        h("button", { class: "soft", onclick: () => back() }, "‹ Back"),
        h("h1", {}, nameOf(item)),
        h("small", {}, facts.filter(Boolean).join(" · ")),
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
        h("span", { class: "thumb" }, ep, picture(e.image)),
        h("span", {}, h("b", {}, name),
          h("small", {}, ep === seen ? `Episode ${ep} · last watched` : `Episode ${ep}`))),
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
      h("input", { type: "search", placeholder: `${eps.length} episode${eps.length > 1 ? "s" : ""}`, "aria-label": "Find an episode", oninput: (e) => {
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

const LABELS = { next: "Next episode", replay: "Replay", previous: "Previous", change_quality: "Quality", get_soia: "Download Soia" };
let localJob = null; // a message of our own, shown like a job
let drawn = "";
let tools = {};

async function start(found, first, last, download) {
  localJob = null;
  if (!download && !tools.player) {
    localJob = { title: "You need a video player", text: "Soia is free and plays everything here", menu: ["get_soia"], state: "menu" };
  } else {
    try {
      await api.play(found, first, last, download);
    } catch (error) {
      localJob = { title: "Could not start", text: message(error), menu: [], state: "failed" };
    }
  }
  poll();
}

async function getSoia() {
  localJob = null;
  toggleSettings(false);
  await api.get_soia();
  poll();
}

async function poll() {
  const jobs = await api.jobs();
  if (jobs.some((j) => j.kind === "soia" && j.state === "done") && !tools.soia) await drawTools();
  if (localJob) jobs.push({ id: 0, ...localJob });
  const now = JSON.stringify(jobs);
  if (now === drawn) return; // keeps keyboard focus on the buttons
  drawn = now;
  $("#dock").replaceChildren(...jobs.map((job) => {
    const percent = ["download", "soia"].includes(job.kind) && job.state === "busy" && job.text.match(/([\d.]+)%/);
    const state = { done: job.kind === "download" ? "Saved" : job.kind === "play" ? "Finished" : job.text, failed: job.text || "Failed", menu: job.text, busy: job.text }[job.state];
    const options = job.menu.filter((o) => o !== "quit" && o !== "select");
    return h("div", { class: `job ${job.state}`, role: "status" },
      h("div", { class: "row" },
        h("div", { class: "what" }, h("b", {}, [job.title, job.about].filter(Boolean).join(" · ")), h("small", { title: state }, state)),
        h("button", { class: "soft", onclick: async () => {
          if (job.id) await api.stop(job.id); else localJob = null;
          poll();
        } }, job.id && ["busy", "menu"].includes(job.state) ? "Stop" : "Close")),
      percent && h("progress", { max: 100, value: percent[1] }),
      options.length > 0 && h("div", { class: "menu" }, options.map((o) =>
        h("button", { class: "soft", onclick: async () => { if (o === "get_soia") return getSoia(); await api.reply(job.id, o); poll(); } }, LABELS[o] || o))));
  }));
  // Room below the lists, so the dock never hides their end.
  document.body.style.setProperty("--dock", $("#dock").offsetHeight + "px");
}

// Start

const needs = h("div", {});

async function drawTools() {
  tools = await api.tools();
  const get = h("button", { class: "primary", onclick: () => { get.disabled = true; getSoia().finally(() => { get.disabled = false; }); } }, "Download");
  needs.replaceChildren(...[
    !tools.git && h("div", { class: "need" }, h("div", {}, h("b", {}, "ani-cli needs Git for Windows"),
      h("small", {}, "Run ", h("code", {}, "winget install Git.Git"), " in PowerShell, then start this app again."))),
    !tools.soia && h("div", { class: "need" }, h("div", {}, h("b", {}, "Get Soia, the video player"),
      h("small", {}, tools.player ? `Free and open source, about 40 MB. Until then, videos open in ${tools.player}.` : "Free and open source, about 40 MB. You need it to watch.")), get),
  ].filter(Boolean));
  $("#player").textContent = tools.player || "None yet";
  $("#get").textContent = tools.soia ? "Update" : "Get Soia";
  $("#get").hidden = tools.soia && !tools.updatable; // installed by the user, who updates it from its own menu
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
  $("#get").onclick = getSoia;
  $("#update").onclick = async () => { toggleSettings(false); await api.update(); poll(); };
  drawSettings(await api.settings());
  await drawTools();
  setInterval(poll, 700);
  open_("popular");
}

if (window.pywebview?.api) init();
else window.addEventListener("pywebviewready", init);
