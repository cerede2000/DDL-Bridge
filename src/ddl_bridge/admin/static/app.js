"use strict";
// Tout contenu venu du serveur est posé par textContent : jamais de HTML interprété.

const $ = (selector) => document.querySelector(selector);
let csrf = "";

function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "class") node.className = value;
    else if (name === "value") node.value = value;
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

const text = (value) => {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.join(", ") : "—";
  if (typeof value === "object") {
    const parts = Object.entries(value).map(([k, v]) => `${k} : ${typeof v === "object" && v !== null ? JSON.stringify(v) : v}`);
    return parts.length ? parts.join(" · ") : "—";
  }
  if (typeof value === "boolean") return value ? "oui" : "non";
  return String(value);
};

const size = (bytes) => {
  if (!bytes) return "—";
  const units = ["o", "Kio", "Mio", "Gio", "Tio"];
  let i = 0, n = bytes;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  return `${n.toFixed(i > 1 ? 1 : 0)} ${units[i]}`;
};

const duration = (seconds) => {
  if (seconds === null || seconds === undefined) return "—";
  const s = Math.abs(seconds);
  const sign = seconds < 0 ? "il y a " : "";
  if (s < 90) return `${sign}${s} s`;
  if (s < 5400) return `${sign}${Math.round(s / 60)} min`;
  if (s < 172800) return `${sign}${Math.round(s / 3600)} h`;
  return `${sign}${Math.round(s / 86400)} j`;
};

const stamp = (value) => {
  if (!value) return "—";
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  return date.toLocaleString("fr-FR");
};

const percent = (value) => (value === null || value === undefined ? "—" : `${Math.round(value * 100)} %`);
const ms = (value) => (value === null || value === undefined ? "—" : `${value} ms`);

const table = (headers, rows, empty = "Rien à afficher.") =>
  rows.length
    ? h("div", { class: "scroll" }, h("table", null,
        h("thead", null, h("tr", null, headers.map((t) => h("th", { scope: "col" }, t)))),
        h("tbody", null, rows.map((cells) => h("tr", null, cells.map((c) => h("td", null, c)))))))
    : h("p", { class: "dim" }, empty);

const pairs = (entries) =>
  h("dl", null, entries.map(([k, v]) => [h("dt", null, k), h("dd", null, v instanceof Node ? v : text(v))]));

const badge = (label, kind) => h("span", { class: `badge ${kind}` }, label);

const card = (title, ...body) => h("section", { class: "card" }, title ? h("h3", null, title) : null, ...body);

function notice(message, kind = "") {
  const box = $("#notice");
  box.textContent = message;
  box.className = kind;
  box.hidden = !message;
}

async function api(path, body) {
  const options = { credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json", "X-CSRF-Token": csrf };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(`api/${path}`, options);
  let data = {};
  try { data = await response.json(); } catch { /* réponse vide */ }
  if (response.status === 401 && path !== "login") { showLogin(); throw new Error("Session expirée."); }
  if (!response.ok) {
    const error = new Error(data.detail || (data.errors || []).join(" ; ") || `HTTP ${response.status}`);
    error.data = data;
    throw error;
  }
  return data;
}

// Exécute une action déclenchée par un bouton et affiche son échec.
function run(action) {
  return async (event) => {
    event.preventDefault();
    const button = event.submitter || event.currentTarget;
    button.disabled = true;
    notice("");
    try { await action(event); }
    catch (error) { notice(`Échec : ${error.message}`, "bad"); }
    finally { button.disabled = false; }
  };
}

// -- Tableau de bord ---------------------------------------------------------

async function dashboard() {
  const d = await api("dashboard");
  const figure = (title, value, detail) =>
    card(title, h("div", { class: "figure" }, value), detail ? h("div", { class: "dim" }, detail) : null);
  const s = d.search, db = d.database, i = d.integrations;
  return [
    h("h1", null, "Tableau de bord"),
    h("div", { class: "grid" },
      figure("Version", d.version, `commit ${d.revision}`),
      figure("En service depuis", duration(d.uptime_seconds)),
      figure("SQLite", db.ok ? "disponible" : "en erreur", db.ok ? `schéma ${db.schema} · ${size(db.size_bytes)} · ${db.releases} release(s)` : db.error),
      figure("Fournisseurs", `${d.providers.available} / ${d.providers.loaded}`, `disponibles / chargés · ${d.providers.load_errors} erreur(s) de chargement`),
      figure("Recherches", s.requests, `${s.provider_searches} appels aux sources · ${s.diagnostic_searches} de diagnostic`),
      figure("Latence des sources", ms(s.latency_ms.p50), `médiane · p95 ${ms(s.latency_ms.p95)} · moyenne ${ms(s.latency_ms.avg)}`),
      figure("Cache : succès", percent(s.cache_hit_rate), `${s.cache_hits} trouvés · ${s.cache_misses} manqués · ${d.cache.entries} entrées`),
      figure("Erreurs", s.errors, `${s.timeouts} délai(s) dépassé(s)`)),
    h("h2", null, "Intégrations"),
    card(null, pairs([
      ["RDT Client", i.rdt.enabled ? `remise active · ${i.rdt.url}` : "remise inactive"],
      ["MediaFlow", i.mediaflow ? "configuré" : "non configuré"],
      ["FlareSolverr", i.flaresolverr ? "actif" : "inactif"],
      ["TMDB", i.tmdb ? "clé configurée" : "sans clé"],
      ["Cinemeta", i.cinemeta],
      ["Langue des titres", d.languages.search],
      ["Langue demandée à TMDB", i.tmdb ? `${d.languages.tmdb}${d.languages.tmdb_override ? " (TMDB_LANGUAGE)" : ""}` : "sans objet"],
      ["Notification", i.webhook ? "configurée" : "non configurée"],
    ])),
    h("h2", null, "Rendu JavaScript"),
    rendererCard(d.renderer),
    h("h2", null, "Remises RDT par état"),
    card(null, pairs(Object.entries(d.deliveries))),
    h("h2", null, "Configuration"),
    card(null, pairs([
      ["Génération", d.config_reload.generation],
      ["Dernier rechargement", stamp(d.config_reload.last_success_at)],
      ["Dernière erreur", d.config_reload.last_error || "aucune"],
      ["Candidats exclus", d.excluded_candidates],
    ])),
  ];
}

function rendererCard(r) {
  if (!r.enabled) return card(null, h("p", null, "Désactivé (FLARESOLVERR_ENABLED)."));
  const output = h("pre", { hidden: true });
  return card(null,
    pairs([
      ["Service", r.host],
      ["Dernier essai", r.last_check ? `${r.last_check.ok ? "réussi" : "en échec"} · ${stamp(r.last_check.at)}` : "aucun depuis le démarrage"],
      ["Coupe-circuit", `${r.circuit.state} · ${r.circuit.consecutive_failures} échec(s) de suite · reprise dans ${r.circuit.retry_in_seconds} s`],
      ["Demandes", `${r.requests} · ${r.rendered} rendues · ${r.errors} en échec · ${r.timeouts} délais`],
      ["Durée moyenne", ms(r.average_ms)],
      ["En cours", `${r.in_flight} sur ${r.max_concurrency} · ${r.waiting} en attente`],
      ["Délai maximal", ms(r.timeout_ms)],
      ["Filtre du navigateur", r.filter ? `${r.filter}${r.filter_refused_peer ? ` · connexion refusée depuis ${r.filter_refused_peer}` : ""}` : "pas encore utilisé"],
      ["Restriction globale", r.global_restriction.length ? r.global_restriction.join(", ") : "aucune (domaines des fournisseurs)"],
    ]),
    h("div", { class: "actions" }, h("button", { type: "button", onclick: run(async () => {
      const result = await api("renderer/test", { confirm: true });
      output.textContent = result.steps.map((s) => `${s.ok ? "ok   " : "ÉCHEC"} ${s.step} ${s.detail}`).join("\n");
      output.hidden = false;
    }) }, "Tester le rendu")),
    output);
}

// -- Fournisseurs ------------------------------------------------------------

const breakerBadge = (state) =>
  ({ closed: badge("circuit fermé", "good"), half_open: badge("circuit à l'essai", "warn"), open: badge("circuit ouvert", "bad") })[state.state];

function providerCard(p) {
  const m = p.metrics;
  const title = h("input", { type: "text", placeholder: "Titre à chercher (facultatif)", maxlength: 200, "aria-label": "Titre de test" });
  const kind = h("select", { "aria-label": "Type" }, h("option", { value: "movie" }, "Film"), h("option", { value: "series" }, "Série"));
  const output = h("pre", { hidden: true });
  return card(null,
    h("h3", null, `${p.id} `, h("span", { class: "dim" }, `${p.type} · plugin ${p.plugin_version}`)),
    h("p", null, p.healthy ? badge("chargé", "good") : badge(`indisponible : ${p.detail}`, "bad"), breakerBadge(p.circuit_breaker)),
    pairs([
      ["Dernier contrôle", p.last_check ? `${p.last_check.ok === null ? "non vérifié (donner un titre pour une vraie recherche)" : p.last_check.ok ? "réussi" : `échec : ${p.last_check.detail}`} · ${stamp(p.last_check.at)}` : "aucun"],
      ["Dernière erreur", m.last_error ? `${m.last_error} · ${stamp(m.last_error_at)}` : "aucune"],
      ["Dernier succès", stamp(m.last_success_at)],
      ["Langue des titres", `${p.search_language} · ${p.language_origin}${p.search_titles ? " · replis pris en charge" : " · plugin sans choix du titre"}`],
      ["HTTP demandé", p.http.requested],
      ["HTTP négocié", p.http.negotiated],
      ["Coupe-circuit", `${p.circuit_breaker.consecutive_failures} échec(s) de suite · reprise dans ${p.circuit_breaker.retry_in_seconds} s · dernière cause ${p.circuit_breaker.last_failure_kind || "aucune"}`],
      ["Flux RSS", breakerBadge(p.feed_circuit_breaker)],
      ["Recherches", `${m.searches} · ${m.successes} réussies · ${m.empty} vides · ${m.partial} partielles · ${m.errors} erreurs · ${m.timeouts} délais`],
      ["Latence", `moyenne ${ms(m.latency_ms.avg)} · p50 ${ms(m.latency_ms.p50)} · p95 ${ms(m.latency_ms.p95)} · p99 ${ms(m.latency_ms.p99)}`],
      ["Cache", `${m.cache_hits} trouvés · ${m.cache_misses} manqués · ${percent(m.cache_hit_rate)}`],
      ["Diagnostic (compté à part)", `${m.diagnostic_searches} appels · ${m.diagnostic_errors} en échec · ${m.diagnostic_cache_hits} depuis le cache`],
      ["Résultats", `${m.raw_results} bruts · ${m.kept_results} retenus · ${m.excluded_results} écartés`],
      ["Écartés (dernière recherche)", p.exclusions.last_search],
      ["Écartés (depuis le démarrage)", p.exclusions.since_start],
      ["Vérification des liens", p.resolutions],
      ["Rendu JavaScript", !p.renderer.allow_render ? "non autorisé (allow_render)" : p.renderer.active ? `autorisé · ${p.renderer.domains.join(", ") || "aucun domaine"}` : "autorisé, service désactivé"],
      ["Rendus demandés", p.renderer.requests ? `${p.renderer.requests} · ${p.renderer.rendered} réussis` : "aucun"],
      ["Refus de rendu", p.renderer.refusals],
      ["Hôtes refusés par le filtre (dernier rendu)", p.renderer.last?.blocked_hosts?.length ? p.renderer.last.blocked_hosts.join(", ") : "aucun"],
      ["Dernier rendu", p.renderer.last ? `${p.renderer.last.status} ${p.renderer.last.detail} · ${p.renderer.last.host} · ${ms(p.renderer.last.duration_ms)} · ${stamp(p.renderer.last.at)}` : "aucun"],
    ]),
    h("details", null, h("summary", null, "Configuration effective (valeurs sensibles masquées)"),
      h("pre", null, JSON.stringify(p.configuration, null, 2))),
    h("form", { class: "actions", onsubmit: run(async () => {
      const result = await api(`providers/${encodeURIComponent(p.id)}/test`, { title: title.value, kind: kind.value });
      output.textContent = JSON.stringify(result, null, 2);
      output.hidden = false;
    }) },
      title, kind, h("button", { type: "submit" }, "Tester"),
      h("button", { type: "button", class: "ghost", onclick: run(async () => {
        if (!confirm(`Réinitialiser le coupe-circuit de ${p.id} ?`)) return;
        await api(`providers/${encodeURIComponent(p.id)}/reset`, { confirm: true });
        await render();
      }) }, "Réinitialiser le circuit")),
    output);
}

async function providers() {
  const data = await api("providers");
  const errors = Object.entries(data.load_errors);
  return [
    h("h1", null, "Fournisseurs"),
    errors.length ? card("Erreurs de chargement", pairs(errors)) : null,
    data.providers.length ? data.providers.map(providerCard) : h("p", null, "Aucun fournisseur chargé."),
  ];
}

// -- Recherche de diagnostic -------------------------------------------------

const describeRelease = (r) => [
  r.resolution, r.source, r.video_codec, r.audio.join(" "), r.audio_channels, r.hdr.join(" "),
  r.edition.join(" "), r.low_quality,
].filter(Boolean).join(" · ") || "—";

function searchReport(report) {
  const out = [];
  out.push(h("p", { class: "dim" }, "Rien n'est publié : ni flux des nouveautés, ni index, ni NZB, ni tâche RDT."));
  out.push(h("h2", null, `Sources (${report.duration_ms} ms)`));
  out.push(card(null, table(["Source", "État", "Langue", "Titres demandés", "Cache", "Reçus", "Retenus", "Durée", "Écartés", "Erreur"],
    report.providers.map((p) => [p.provider, p.status, p.language || "—", p.queries && p.queries.length ? p.queries.join(" → ") : "—", p.cached ? "oui" : "non", p.found, p.kept, ms(p.duration_ms), text(p.rejected),
      [p.error, p.error_kind].filter(Boolean).join(" / ") || "—"]))));
  if (report.titles) {
    const t = report.titles;
    out.push(h("h2", null, "Titres de l'œuvre"));
    out.push(card(null, pairs([
      ["Titre canonique (Arr)", t.canonical || "inconnu"],
      ["Titre original", t.original || "inconnu"],
      ["Titre anglais", t.english || "inconnu"],
      ...Object.entries(t.localized).map(([tag, value]) => [`Titre ${tag}`, value || "traduction absente"]),
      ["Alias", t.aliases.join(" · ") || "aucun"],
      ["Source", t.provenance],
      ["Identifiants", [t.imdb, t.tmdb ? `tmdb ${t.tmdb}` : null, t.year].filter(Boolean).join(" · ") || "aucun"],
    ])));
  }
  out.push(h("h2", null, "Critères appliqués"));
  out.push(card(null, pairs([["Profil", report.criteria.profile], ["Filtres et préférences", report.criteria.declared],
    ["Ordre de classement", report.criteria.ranking.length ? report.criteria.ranking
      : report.criteria.declared.default_ranking === "neutral" ? "aucun : ordre d'arrivée des sources" : "ordre par défaut (résolution, source, taille)"],
    ["Question posée", report.query]])));
  const extra = report.groups_over_limit ? ` — ${report.groups_over_limit} au-delà des limites du profil` : "";
  out.push(h("h2", null, `Résultats retenus : ${report.groups_total}${extra}`));
  out.push(card(null, table(["#", "Release", "Source", "Taille", "Détails", "Langues", "Classement", "Vérification"],
    report.groups.map((g) => [g.position,
      h("div", null, g.name, h("div", { class: "dim" }, `annoncé : ${g.title}`),
        h("div", { class: "dim" }, g.published ? "déjà dans l'index" : "non publiée (diagnostic)")),
      [g.provider, ...g.mirrors].join(", "), size(g.size_bytes), describeRelease(g),
      h("div", null, text(g.languages), g.subtitles.length ? h("div", { class: "dim" }, `ST ${g.subtitles.join(" ")}`) : null),
      g.ranking.length ? g.ranking.map((l) => h("div", null, `${l.criterion} : ${text(l.value)} (rang ${l.rank})`)) : "—",
      g.qualification ? h("div", null, g.qualification.status, g.qualification.excluded ? h("div", { class: "dim" }, text(g.qualification.excluded)) : null) : "non demandée",
    ]), "Aucun résultat retenu.")));
  out.push(h("h2", null, `Résultats écartés : ${report.rejected_total}`));
  out.push(card(null, table(["Release", "Source", "Raisons", "Détails"],
    report.rejected.map((r) => [r.name, r.provider, text(r.reasons), describeRelease(r)]), "Aucun.")));
  return out;
}

async function search() {
  const [profileData, providerData] = await Promise.all([api("profiles"), api("providers")]);
  const field = (label, control) => h("label", null, label, control);
  const number = (max) => h("input", { type: "number", min: 0, max });
  const kind = h("select", null, [["general", "Générale"], ["movie", "Film"], ["series", "Série"], ["season", "Saison"], ["episode", "Épisode"]]
    .map(([v, l]) => h("option", { value: v }, l)));
  const query = h("input", { type: "text", maxlength: 200 });
  const year = number(2200), imdb = h("input", { type: "text", pattern: "(tt)?[0-9]{1,9}", maxlength: 11 }), tmdb = number(999999999);
  const season = number(999), episode = number(9999), qualify = h("input", { type: "number", min: 0, max: 10, value: "0" });
  const profile = h("select", null, Object.keys(profileData.profiles)
    .map((n) => h("option", { value: n, selected: n === profileData.newznab_profile }, n)));
  const boxes = providerData.providers.map((p) => h("input", { type: "checkbox", value: p.id }));
  const refresh = h("input", { type: "checkbox" });
  const output = h("div");
  const integer = (input) => (input.value === "" ? null : Number(input.value));
  return [
    h("h1", null, "Recherche de diagnostic"),
    h("p", { class: "dim" }, "Même moteur que les deux sorties. Rien n'est téléchargé ni envoyé à RDT, et aucun lien n'est affiché."),
    card(null, h("form", { class: "fields", onsubmit: run(async () => {
      output.replaceChildren(h("p", { class: "dim" }, "Recherche en cours…"));
      try {
        const report = await api("search", {
          kind: kind.value, query: query.value, year: integer(year), imdb: imdb.value.trim(), tmdb: integer(tmdb),
          season: integer(season), episode: integer(episode), profile: profile.value,
          providers: boxes.filter((b) => b.checked).map((b) => b.value), refresh: refresh.checked, qualify: integer(qualify) || 0,
        });
        output.replaceChildren(...searchReport(report));
      } catch (error) { output.replaceChildren(); throw error; }
    }) },
      field("Type", kind), field("Titre ou texte", query), field("Année", year), field("IMDb", imdb), field("TMDB", tmdb),
      field("Saison", season), field("Épisode", episode), field("Profil", profile),
      field("Vérifier les liens des N premiers", qualify),
      h("fieldset", null, h("legend", null, "Fournisseurs (aucun coché : ceux du profil)"),
        boxes.map((b) => h("label", { class: "check" }, b, b.value))),
      h("label", { class: "check" }, refresh, "Ignorer le cache"),
      h("button", { type: "submit" }, "Rechercher"))),
    output,
  ];
}

// -- Cache -------------------------------------------------------------------

const cacheFilters = { provider: "", media: "", state: "", expired: "", offset: 0 };

async function cache() {
  const params = new URLSearchParams({ limit: "50", offset: String(cacheFilters.offset) });
  for (const key of ["provider", "media", "state", "expired"]) if (cacheFilters[key]) params.set(key, cacheFilters[key]);
  const data = await api(`cache?${params}`);
  const stats = data.statistics;
  const provider = h("input", { type: "text", value: cacheFilters.provider, maxlength: 60 });
  const media = h("input", { type: "text", value: cacheFilters.media, maxlength: 200, placeholder: "tt…, tmdb:…, titre" });
  const option = (current, value, label) => h("option", { value, selected: current === value }, label);
  const state = h("select", null, [["", "tous"], ["positive", "positifs"], ["empty", "négatifs"], ["partial", "partiels"], ["error", "erreurs"]]
    .map(([v, l]) => option(cacheFilters.state, v, l)));
  const expired = h("select", null, [["", "toutes"], ["false", "valides"], ["true", "expirées"]].map(([v, l]) => option(cacheFilters.expired, v, l)));
  const apply = () => Object.assign(cacheFilters, { provider: provider.value.trim(), media: media.value.trim(), state: state.value, expired: expired.value, offset: 0 });
  const destroy = (question, path, body) => run(async () => {
    if (!confirm(question)) return;
    const result = await api(path, { ...body, confirm: true });
    await render();
    notice(`${result.removed} entrée(s) supprimée(s).`, "good");
  });
  const move = (step) => run(async () => { cacheFilters.offset = Math.max(0, cacheFilters.offset + step); await render(); });
  return [
    h("h1", null, "Cache des recherches"),
    card(null, pairs([["Entrées", `${stats.entries} / ${stats.max_entries}`], ["Expirées", stats.expired],
      ["Positives", stats.states.positive], ["Négatives", stats.states.empty], ["Partielles", stats.states.partial],
      ["Erreurs", stats.states.error], ["Par fournisseur", stats.providers]])),
    card(null,
      h("form", { class: "fields", onsubmit: run(async () => { apply(); await render(); }) },
        h("label", null, "Fournisseur", provider), h("label", null, "Média", media),
        h("label", null, "Résultat", state), h("label", null, "Expiration", expired),
        h("button", { type: "submit" }, "Filtrer")),
      h("div", { class: "actions" },
        h("button", { type: "button", class: "danger", onclick: run(async (event) => {
          apply();
          const target = [cacheFilters.provider, cacheFilters.media].filter(Boolean).join(" / ");
          if (!target) throw new Error("indiquer un fournisseur ou un média");
          await destroy(`Invalider le cache de « ${target} » ?`, "cache/invalidate", { provider: cacheFilters.provider, media: cacheFilters.media })(event);
        }) }, "Invalider la cible"),
        h("button", { type: "button", class: "ghost", onclick: destroy("Purger les entrées expirées ?", "cache/purge", {}) }, "Purger les expirées"),
        h("button", { type: "button", class: "danger", onclick: destroy("Vider tout le cache des recherches ? Les releases, NZB et remises RDT sont conservés.", "cache/invalidate", { everything: true }) }, "Tout vider"))),
    card(`${data.total} entrée(s)`,
      table(["Fournisseur", "Question", "État", "Résultats", "Âge", "Expire", ""],
        data.entries.map((e) => [e.provider,
          [e.media_type, e.title, e.year, e.imdb_id, e.tmdb_id && `tmdb:${e.tmdb_id}`, e.season !== null && `S${e.season}`, e.episode !== null && `E${e.episode}`].filter(Boolean).join(" · ") || e.kind,
          e.state, e.results, duration(e.age_seconds), e.expires_in_seconds > 0 ? `dans ${duration(e.expires_in_seconds)}` : "expirée",
          h("button", { type: "button", class: "danger", onclick: destroy("Supprimer cette entrée ?", "cache/delete", { key: e.key }) }, "Supprimer")])),
      h("div", { class: "actions" },
        h("button", { type: "button", class: "ghost", disabled: cacheFilters.offset === 0, onclick: move(-50) }, "Précédent"),
        h("button", { type: "button", class: "ghost", disabled: cacheFilters.offset + 50 >= data.total, onclick: move(50) }, "Suivant"))),
  ];
}

// -- Profils -----------------------------------------------------------------

function download(name, content) {
  const url = URL.createObjectURL(new Blob([content], { type: "application/yaml" }));
  const link = h("a", { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function profiles() {
  const data = await api("profiles");
  const names = Object.keys(data.profiles);
  const choose = (selected) => h("select", null, names.map((n) => h("option", { value: n, selected: n === selected }, n)));
  const first = choose(names[0]), second = choose(names[1] || names[0]);
  const differences = h("div");
  const editor = h("textarea", { spellcheck: "false", "aria-label": "profiles.yaml", value: data.content });
  const verdict = h("div");
  const show = (report) => {
    verdict.replaceChildren(
      h("p", { class: report.valid ? "good" : "bad" }, report.valid ? "Configuration valide." : "Configuration refusée."),
      ...report.errors.map((e) => h("p", { class: "bad" }, e)),
      ...report.warnings.map((w) => h("p", { class: "warn" }, w)),
      report.valid ? pairs([["Ajoutés", report.added], ["Supprimés", report.removed], ["Modifiés", report.changed]]) : "");
  };
  return [
    h("h1", null, "Profils"),
    h("p", { class: "dim" }, `profiles.yaml reste la référence. Sonarr et Radarr utilisent le profil « ${data.newznab_profile} ».`),
    data.reload.last_error ? h("p", { class: "bad" }, `Le fichier présent a été refusé (${data.reload.last_error}) : l'ancienne configuration reste active.`) : null,
    h("div", { class: "grid" }, names.map((n) => card(n, pairs(Object.entries(data.profiles[n].declared).length
      ? Object.entries(data.profiles[n].declared) : [["Réglages", "par défaut, aucun filtre"]]),
      Object.keys(data.profiles[n].variants).length ? h("p", { class: "dim" }, `Variantes : ${Object.values(data.profiles[n].variants).join(", ")}`) : null))),
    h("h2", null, "Comparer"),
    card(null, h("form", { class: "fields", onsubmit: run(async () => {
      const result = await api(`profiles/compare?${new URLSearchParams({ a: first.value, b: second.value })}`);
      differences.replaceChildren(table(["Critère", first.value, second.value],
        Object.entries(result.differences).map(([k, v]) => [k, text(v.a), text(v.b)]), "Profils identiques."));
    }) }, h("label", null, "Premier", first), h("label", null, "Second", second), h("button", { type: "submit" }, "Comparer")), differences),
    h("h2", null, "Modifier"),
    card(null,
      h("p", { class: "dim" }, data.path === data.saved_to ? `Fichier en vigueur : ${data.path}` : `Fichier en vigueur : ${data.path}. L'enregistrement créera ${data.saved_to}, qui sera alors prioritaire.`),
      data.writable ? null : h("p", { class: "warn" }, data.write_blocked === "lien_inattendu"
        ? "profiles.yaml est un lien vers un autre dossier ou un autre fichier de configuration : la console ne l'écrit pas. Préparer le texte ici, le vérifier, puis l'exporter."
        : "Le dossier des profils n'accepte pas l'écriture : préparer le texte ici, le vérifier, puis l'exporter et remplacer le fichier sur l'hôte."),
      editor,
      h("div", { class: "actions" },
        h("button", { type: "button", onclick: run(async () => show(await api("profiles/validate", { content: editor.value }))) }, "Vérifier"),
        h("button", { type: "button", class: "danger", disabled: !data.writable, onclick: run(async () => {
          const report = await api("profiles/validate", { content: editor.value });
          show(report);
          if (!report.valid) return;
          const question = report.needs_confirmation
            ? `Attention :\n${report.warnings.join("\n")}\n\nEnregistrer quand même ?`
            : "Enregistrer profiles.yaml ? L'ancien fichier est sauvegardé.";
          if (!confirm(question)) return;
          const result = await api("profiles/apply", { content: editor.value, base_hash: data.hash, confirm: true });
          notice(`Enregistré. Sauvegarde : ${result.backup || "aucune (fichier nouveau)"}. Appliqué dans quelques secondes.`, "good");
          setTimeout(render, (result.applies_within_seconds + 1) * 1000);
        }) }, "Enregistrer"),
        h("button", { type: "button", class: "ghost", onclick: () => download("profiles.yaml", editor.value) }, "Exporter")),
      verdict),
  ];
}

// -- RDT ---------------------------------------------------------------------

async function rdt() {
  const data = await api("rdt");
  const status = h("span");
  const progress = (d, cell) => run(async () => {
    const r = await api("rdt/progress", { release: d.release, profile: d.profile });
    cell.textContent = r.found
      ? `${r.status} · ${r.downloads} fichier(s)` + (r.bytes_total ? ` · ${size(r.bytes_done)} / ${size(r.bytes_total)} (${Math.floor((100 * r.bytes_done) / r.bytes_total)} %)` : "")
      : r.detail;
  });
  return [
    h("h1", null, "RDT Client"),
    h("p", { class: "dim" }, "RDT Client reste le seul gestionnaire de téléchargement : cette page observe, elle ne crée ni ne relance aucune tâche."),
    card(null, pairs([["Remise des liens", data.enabled ? "active" : "inactive"], ["Débrideur compatible", data.grab_supported],
      ["Adresse", data.url], ["Catégories", data.categories], ["Hébergeurs pris en charge", data.supported_hosters], ["Par état", data.by_state]]),
      h("div", { class: "actions" }, h("button", { type: "button", disabled: !data.enabled, onclick: run(async () => {
        const r = await api("rdt/test", {});
        status.textContent = r.ok ? `Connexion réussie (${r.duration_ms} ms).` : `Échec : ${r.detail}`;
        status.className = r.ok ? "good" : "bad";
      }) }, "Tester la connexion"), status)),
    card("Historique des remises", table(["Titre", "État", "Détail", "GUID / tâche", "Essais", "Créée", "Durée", "Avancement"],
      data.deliveries.map((d) => {
        const cell = h("span", { class: "dim" }, "—");
        return [d.title, d.state, d.detail,
          h("div", null, d.guid, h("div", { class: "dim" }, d.task_id || "pas de tâche")),
          `${d.attempts} lectures · ${d.post_attempts} envois`, stamp(d.created_at), duration(d.duration_seconds),
          h("div", null, cell, " ", d.task_id && data.enabled ? h("button", { type: "button", class: "ghost", onclick: progress(d, cell) }, "Relire") : null)];
      }), "Aucune remise.")),
  ];
}

// -- Validations officielles -------------------------------------------------

// A pixel-only viewport with local, explicit human inputs. External page HTML
// never runs in the administration origin, no storage or clipboard export.
function browserPanel(row) {
  const panel = h("section", {class: "manual-browser"});
  const screen = h("img", {class: "manual-browser-screen", tabindex: "0", draggable: "false", alt: "Vue du navigateur isolé"});
  const status = h("p", {class: "dim", role: "status"}, "Connexion au navigateur…");
  const field = h("input", {type: "password", maxlength: "256", autocomplete: "off", placeholder: "Texte à saisir dans le champ sélectionné", "aria-label": "Texte à envoyer au navigateur"});
  const key = encodeURIComponent(row.id);
  let live = true, objectURL = "", pending = 0, queue = Promise.resolve();
  const dispose = () => {
    live = false;
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = "";
    screen.removeAttribute("src");
    field.value = "";
  };
  const failed = message => {
    dispose();
    status.textContent = message;
  };
  const poll = async () => {
    if (!live || !panel.isConnected) { dispose(); return; }
    try {
      const result = await fetch("api/interactions/browser/frame?id=" + key, {credentials: "same-origin", cache: "no-store"});
      if (!result.ok || !result.headers.get("content-type")?.startsWith("image/jpeg")) throw new Error("Session fermée ou indisponible.");
      const blob = await result.blob();
      if (!live || !panel.isConnected) { dispose(); return; }
      if (blob.size > 1500000) throw new Error("Image trop grande.");
      const next = URL.createObjectURL(blob);
      const old = objectURL;
      objectURL = next;
      screen.src = next;
      if (old) URL.revokeObjectURL(old);
      status.textContent = "Navigateur actif • Cliquez dans la page, puis utilisez le clavier. Inactivité : 2 min.";
      setTimeout(poll, 750);
    } catch (error) { failed(error.message); }
  };
  const send = event => {
    if (!live || (pending >= 32 && event.kind !== "up")) return;
    pending += 1;
    queue = queue.then(async () => {
      if (!live || !panel.isConnected) return;
      await api("interactions/browser/input?id=" + key, event);
    }).catch(error => failed(error.message)).finally(() => { pending -= 1; });
  };
  const point = event => {
    const rect = screen.getBoundingClientRect();
    const x = Math.max(0, Math.min(1119, Math.floor((event.clientX - rect.left) * 1120 / rect.width)));
    const y = Math.max(0, Math.min(719, Math.floor((event.clientY - rect.top) * 720 / rect.height)));
    return {x, y};
  };
  let pointer = null, lastPoint = {x: 0, y: 0}, movedAt = 0;
  screen.addEventListener("pointerdown", event => {
    if (!event.isTrusted || !screen.naturalWidth || event.button !== 0 || pointer !== null || pending >= 32) return;
    event.preventDefault();
    screen.focus();
    pointer = event.pointerId;
    screen.setPointerCapture(pointer);
    lastPoint = point(event);
    send({kind: "down", ...lastPoint});
  });
  screen.addEventListener("pointermove", event => {
    if (!event.isTrusted || !screen.naturalWidth || performance.now() - movedAt < 250) return;
    if (pointer !== null && pointer !== event.pointerId) return;
    movedAt = performance.now();
    lastPoint = point(event);
    send({kind: "move", ...lastPoint});
  });
  const endPointer = event => {
    if (!event.isTrusted || pointer !== event.pointerId) return;
    if (event.type === "pointerup") lastPoint = point(event);
    pointer = null;
    send({kind: "up", ...lastPoint});
  };
  screen.addEventListener("pointerup", endPointer);
  screen.addEventListener("pointercancel", endPointer);
  screen.addEventListener("lostpointercapture", endPointer);
  // Throttle wheel bursts; individual mouse actions remain explicit.
  let wheelAt = 0;
  screen.addEventListener("wheel", event => {
    if (!event.isTrusted || !screen.naturalWidth) return;
    event.preventDefault();
    if (performance.now() - wheelAt < 100) return;
    wheelAt = performance.now();
    const delta = Math.round(event.deltaY * (event.deltaMode === 1 ? 16 : 1));
    send({kind: "scroll", ...point(event), delta: Math.max(-1200, Math.min(1200, delta))});
  }, {passive: false});
  const special = new Set(["Backspace", "Delete", "Enter", "Tab", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"]);
  screen.addEventListener("keydown", event => {
    if (!event.isTrusted || !live || event.isComposing || event.altKey || event.metaKey) return;
    if (event.ctrlKey) {
      if (event.key.toLowerCase() !== "a" && event.key !== "Backspace") return;
      event.preventDefault();
      send({kind: "key", key: "Control+" + (event.key === "Backspace" ? event.key : "a")});
    } else if (special.has(event.key)) {
      event.preventDefault();
      send({kind: "key", key: event.shiftKey && event.key === "Tab" ? "Shift+Tab" : event.key});
    } else if ([...event.key].length === 1) {
      event.preventDefault();
      send({kind: "text", text: event.key});
    }
  });
  const control = (label, endpoint) => h("button", {type: "button", onclick: run(async () => {
    await api("interactions/" + endpoint, {id: row.id, generation: row.generation});
    dispose();
    notice(endpoint === "resume" ? "Vérification demandée au fournisseur ; le navigateur est fermé." : "Navigateur fermé.", "good");
    await render();
  })}, label);
  const typeText = event => {
    event.preventDefault();
    if (!event.isTrusted) return;
    const value = field.value;
    field.value = "";
    if (value) send({kind: "text", text: value});
  };
  panel.append(
    h("div", {class: "manual-browser-toolbar"},
      h("button", {type: "button", onclick: event => { if (event.isTrusted) send({kind: "back"}); }}, "Retour"),
      h("button", {type: "button", onclick: event => { if (event.isTrusted) send({kind: "reload"}); }}, "Actualiser la page"),
      control("Fermer sans valider", "browser/close"),
      control("Vérifier et reprendre", "resume")),
    screen, status,
    h("form", {class: "manual-browser-toolbar", onsubmit: typeText}, field,
      h("button", {type: "submit"}, "Saisir")),
    h("p", {class: "dim"}, "Cette vue est privée. La validation reste manuelle ; aucun cookie ni jeton de vérification n’est transmis au plugin.")
  );
  setTimeout(poll, 150);
  return panel;
}

async function interactions() {
  const data = await api("interactions");
  const rows = data.interactions;
  const labels = { waiting: "En attente", opened: "Page préparée", resume: "Reprise demandée",
    checking: "Contrôle de la source", expired: "Expirée", skipped: "Source passée" };
  const action = (r, endpoint, label, confirmation = "") =>
    h("button", {type: "button", onclick: run(async () => {
      if (confirmation && !confirm(confirmation)) return;
      await api("interactions/" + endpoint, {id: r.id, generation: r.generation});
      notice(endpoint === "resume" ? "Reprise demandée. La source doit confirmer le résultat." : "Action enregistrée.", "good");
      await render();
    })}, label);
  return [
    h("h1", null, "Validations"),
    h("p", null, "Les validations sont réalisées manuellement dans le navigateur isolé, ou dans un onglet externe. Le fournisseur doit confirmer l’accès dans sa propre session."),
    h("button", {type: "button", class: "ghost", onclick: run(render)}, "Actualiser"),
    ...rows.map(r => {
      const area = h("div", {class: "actions"});
      if (r.current && ["waiting", "opened"].includes(r.state) && r.embedded_browser && !r.browser_active) {
        area.append(h("button", {type: "button", onclick: run(async () => {
          const result = await api("interactions/browser/open", {id: r.id, generation: r.generation});
          r.generation = result.generation;
          area.replaceChildren(browserPanel(r));
        })}, "Ouvrir le navigateur intégré"));
      }
      if (r.browser_active) {
        area.append(r.browser_owned ? browserPanel(r) : h("p", {class:"dim"}, "Navigateur utilisé par une autre session d’administration."));
      }
      if (r.current && !r.browser_active && ["waiting", "opened"].includes(r.state) && r.browser_configured) {
        area.append(h("button", {type: "button", onclick: run(async () => {
          const result = await api("interactions/open", {id: r.id, generation: r.generation});
          const url = new URL(result.url);
          if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash)
            throw new Error("Page officielle invalide.");
          r.generation = result.generation;
          area.replaceChildren(
            h("a", {href: url.href, target: "_blank", rel: "noopener noreferrer"}, "Ouvrir la page officielle"),
            action(r, "resume", "Vérifier et reprendre"),
            action(r, "skip", "Passer cette source"),
            action(r, "cancel", r.kind === "delivery" ? "Annuler la remise" : "Annuler", "Annuler cette demande ?"));
        })}, "Préparer la page officielle"));
      }
      if (r.current && !r.browser_active && ["waiting", "opened"].includes(r.state)) {
        area.append(action(r, "resume", "Vérifier et reprendre"),
          action(r, "skip", "Passer cette source"));
      }
      if (r.current && (!r.browser_active || r.browser_owned)) area.append(action(r, "cancel", r.kind === "delivery" ? "Annuler la remise" : "Annuler", "Annuler cette demande ?"));
      return card(r.title, pairs([
        ["Fournisseur", r.provider], ["Profil", r.profile], ["Étape", r.stage], ["Contexte", r.kind === "delivery" ? "Remise RDT" : "Avant publication"],
        ["Motif", r.reason], ["HTTP", r.http_status], ["État", labels[r.state] || r.state],
        ["Échéance", stamp(r.expires_at)], ["Identifiant", r.id.slice(0, 8)],
      ]), !r.current ? h("p", {class:"warn"}, "Configuration ou édition devenue inactive.") : null,
      !r.browser_configured ? h("p", {class:"dim"}, "Page officielle non configurée : consulter le site dans votre navigateur.") : null, area);
    }),
    rows.length ? null : h("p", {class: "dim"}, "Aucune validation en attente."),
  ];
}

// -- Maintenance -------------------------------------------------------------

async function maintenance() {
  const data = await api("maintenance");
  return [
    h("h1", null, "Configuration et maintenance"),
    card("Base de données", pairs([["État", data.database.ok ? "disponible" : data.database.error], ["Schéma", data.database.schema], ["Taille", size(data.database.size_bytes)]])),
    card("Diagnostic", h("p", null, h("a", { href: "api/export", download: "ddl-bridge-diagnostic.json" }, "Télécharger un export de diagnostic"),
      h("span", { class: "dim" }, " (sans clé, jeton, lien ni titre de remise)"))),
    card("Journal d'administration", table(["Date", "Action", "Cible", "Résultat", "Origine"],
      data.audit.map((a) => [stamp(a.at), a.action, a.target, a.outcome, `${a.client} ${a.via}`]), "Aucune opération.")),
    card("Réglages effectifs", h("p", { class: "dim" }, "Modifiables par variables d'environnement, puis redémarrage."),
      table(["Réglage", "Valeur"], Object.entries(data.settings).map(([k, v]) => [k.toUpperCase(), text(v)]))),
  ];
}

// -- Navigation --------------------------------------------------------------

const pages = { tableau: dashboard, fournisseurs: providers, recherche: search, cache, profils: profiles, interactions, rdt, maintenance };
let rendering = 0;

async function render() {
  const name = location.hash.slice(1) in pages ? location.hash.slice(1) : "tableau";
  const ticket = (rendering += 1);
  for (const link of document.querySelectorAll("#nav a")) {
    if (link.hash === `#${name}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  try {
    const content = await pages[name]();
    if (ticket === rendering) $("#view").replaceChildren(...content.flat(Infinity).filter(Boolean));
  } catch (error) {
    if (ticket === rendering) notice(`Échec : ${error.message}`, "bad");
  }
}

function showLogin() {
  csrf = "";
  $("#app").hidden = true;
  $("#view").replaceChildren();
  $("#login").hidden = false;
  $("#login-key").focus();
}

function showApp(token) {
  csrf = token;
  $("#login").hidden = true;
  $("#app").hidden = false;
  render();
}

$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#login-error").textContent = "";
  try {
    const data = await api("login", { key: $("#login-key").value });
    $("#login-key").value = "";
    showApp(data.csrf);
  } catch (error) {
    const known = { cle_refusee: "Clé refusée.", trop_de_tentatives: "Trop de tentatives : attendre une minute." };
    $("#login-error").textContent = known[error.message] || `Échec : ${error.message}`;
  }
});
$("#logout").addEventListener("click", run(async () => { await api("logout", {}); showLogin(); }));
window.addEventListener("hashchange", () => { notice(""); if (csrf) render(); });

api("session").then((data) => showApp(data.csrf)).catch(showLogin);
