// Fenêtre de l'agent : état des documents, tours de révision, jumelage. Jamais innerHTML avec des données.
"use strict";

const $ = (s) => document.querySelector(s);
let lastChanges = -1;
let openRound = null;
let openDoc = null;  // the document whose « Détails » are open (kept on screen while refreshing)
let lastEngine = "";
let archOpen = false;

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of children) if (c) e.append(c);
  return e;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, credentials: "same-origin", ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Erreur ${r.status}`);
  return data;
}

function banner(text) {
  const b = $("#banner");
  b.textContent = text || "";
  b.classList.toggle("hidden", !text);
}

const STATES = {
  NOUVEAU: ["Nouveau", "grey"], ENVOYE: ["Sur la tablette", ""], A_ENVOYER: ["À envoyer", "warn"],
  TRAITEMENT: ["Lecture des annotations…", ""], ATTENTE_WORD: ["Fermez le Word", "warn"],
  TERMINE: ["Terminé", "ok"], ERREUR: ["Erreur", "bad"],
};
const ROUND = {
  RECU: "reçu", A_APPLIQUER: "à appliquer", ATTENTE_WORD: "attend la fermeture du Word", APPLIQUE: "appliqué",
  SANS_ANNOTATION: "aucune annotation", ERREUR: "erreur", CORRECTION: "corrections en cours",
};
// Who reads the annotations (kept in data/engine.json); « Script + IA » and « Calque + Claude » need the strokes of the
// tablet, so only for a return fetched with « Récupérer de la tablette ».
const ENGINES = [
  ["claude", "Claude", (e) => e.claude || "Claude indisponible (installez Claude Code puis « claude » → /login)"],
  ["local", "Local (Ollama)", (e) => `${e.local} : sur ce PC, rien ne sort ; plus lent et moins sûr sur les longues flèches`],
  ["script", "Script + IA", () => "Rayures, flèches, « // » et passages entourés lus par le code ; l'IA locale ne lit que l'écriture, dessinée seule. Seulement pour un retour récupéré de la tablette."],
  ["layer", "Calque + Claude", () => "Même lecture par le code ; Claude reçoit seulement le calque des notes (jamais le document), le transcrit en entier avec les flèches mesurées par le code, puis donne son avis sur les points douteux. Seulement pour un retour récupéré de la tablette."],
];

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleDateString("fr-CA", { day: "numeric", month: "short" }) + " " +
    d.toLocaleTimeString("fr-CA", { hour: "2-digit", minute: "2-digit" });
}

function renderRound(doc, r) {
  const counts = el("span", { class: "counts" });
  if (r.status === "APPLIQUE") {
    counts.append(el("span", { text: `${r.applied} modification(s)` }), el("span", { text: `${r.comments} commentaire(s)` }));
    if (r.verify) counts.append(el("span", { class: "v", text: `${r.verify} à vérifier` }));
  } else if (r.message) {
    counts.append(el("span", { text: r.message }));
  }
  const row = el("div", { class: "round" },
    el("span", { class: "when", text: when(r.received_at) }),
    el("span", { text: `Retour de la v${r.n} : ${ROUND[r.status] || r.status}` }), counts);
  if (r.status === "APPLIQUE") row.append(el("button", { class: "ghost", text: "Détails", onclick: () => showRound(doc, r) }));
  if (["ERREUR", "ATTENTE_WORD", "A_APPLIQUER"].includes(r.status))
    row.append(el("button", { text: "Relancer", onclick: () => act(`/api/rounds/${r.id}/retry`) }));
  return row;
}

function renderDoc(d) {
  const node = $("#tpl-doc").content.firstElementChild.cloneNode(true);
  node.querySelector(".title").textContent = d.title;
  node.querySelector(".code").textContent = `REV-${d.code} · v${d.version}`;
  const [label, cls] = STATES[d.status] || [d.status, "grey"];
  const st = node.querySelector(".state");
  st.textContent = label;
  if (cls) st.classList.add(cls);
  node.querySelector(".message").textContent = d.present ? d.message : `Fichier « ${d.docx_name} » introuvable dans le dossier`;
  node.querySelector('[data-act="upload"]').classList.toggle("hidden", d.status !== "A_ENVOYER" || !!d.archived_at);
  for (const a of ["fetch", "resend", "archive"]) node.querySelector(`[data-act="${a}"]`).classList.toggle("hidden", !!d.archived_at);
  node.querySelector('[data-act="unarchive"]').classList.toggle("hidden", !d.archived_at);
  node.querySelectorAll("button[data-act]").forEach((b) =>
    b.addEventListener("click", () => act(`/api/documents/${d.code}/${b.dataset.act}`)));
  const rounds = node.querySelector(".rounds");
  d.rounds.slice(0, 5).forEach((r) => rounds.append(renderRound(d, r)));
  return node;
}

async function act(path, body) {
  try {
    await api(path, { method: "POST", body: JSON.stringify(body || {}) });
    banner("");
    setTimeout(refresh, 400);
  } catch (e) { banner(e.message); }
}

const KIND = {
  supprimer: "Suppression", remplacer: "Remplacement", inserer: "Insertion", deplacer: "Déplacement",
  renvoi: "Insertion (renvoi)", commentaire: "Commentaire", a_verifier: "À vérifier", saut: "Saut de paragraphe",
};

// « Détails »: the points to check first, each with its ready-made choices (as read, the other reading, the other
// place…) and « Correction » (an instruction for the AI); « Appliquer » writes them all at once (one new version).
async function showRound(doc, r) {
  openRound = r.id;
  openDoc = doc;
  let data;
  try { data = await api(`/api/rounds/${r.id}`); } catch (e) { banner(e.message); return; }
  $("#detail-title").textContent = `${doc.title} — retour de la v${r.n}`;
  const items = data.details || [];
  const problems = items.filter((it) => it.statut.startsWith("à vérifier"));
  const others = items.filter((it) => !it.statut.startsWith("à vérifier"));
  const pending = problems.filter((it) => it.correction && it.correction.status !== "appliquée").length;
  const withAI = problems.some((it) => it.correction && it.correction.status !== "appliquée" && it.correction.instruction);
  const img = (it) => {
    const c = (it.crops || []).find(Boolean);
    return c ? el("img", { src: `/api/rounds/${r.id}/image/${encodeURIComponent(c)}`, alt: "" }) : null;
  };
  const lex = (it) => (it.lexique || []).length ? el("div", { class: "reason", text: "Lexique : " + it.lexique.join(", ") }) : null;
  const put = async (what, index, text) => {
    try {
      await api(`/api/rounds/${r.id}/items/${index}/${what}`, { method: "PUT", body: JSON.stringify({ text }) });
      await showRound(doc, r);
    } catch (e) { banner(e.message); }
  };
  const head = (it, extra) => el("div", {}, el("div", { text: KIND[it.type] || it.type }),
    el("div", { class: "k", text: `page ${it.page}` + (extra ? ` · ${extra}` : "") }));
  const problemNode = (it) => {
    const c = it.correction;
    const chosen = c && c.option !== undefined && c.option !== null ? c.option : -1;
    const done = c && c.status === "appliquée";
    const what = el("div", { class: "what" });
    if (it.cible) what.append(el("div", { text: `Texte visé : « ${it.cible} »` }));
    if (it.texte) what.append(el("div", { text: `Lu : « ${it.texte} »` }));
    if (it.raison) what.append(el("div", { class: "reason", text: it.raison }));
    what.append(lex(it) || "", img(it) || "");
    if (c) what.append(el("div", { class: c.status === "échec" ? "reason" : "hint",
      text: (chosen >= 0 ? `Choix : ${c.label}` : `Consigne : « ${c.instruction} »`) + ` — ${c.status}${c.message ? " : " + c.message : ""}` }));
    const opts = it.options || [];
    if (opts.length && !done) {
      const row = el("div", { class: "row choices" });
      if (opts.length > 2) row.append(el("span", { class: "hint", text: "Choisissez celle à appliquer :" }));
      opts.forEach((o, k) => row.append(el("button", { class: chosen === k ? "on" : "",
        title: chosen === k ? "Choisi : cliquez pour annuler ce choix" : "Choisir (appliqué avec « Appliquer »)",
        text: (chosen === k ? "✓ " : "") + o.label, onclick: () => put("choice", it.index, String(chosen === k ? -1 : k)) })));
      what.append(row);
    }
    if (!done) {
      const box = el("textarea", { rows: "2", placeholder: "Ex. : remplacer « rapide » par « progressif » · c'est un commentaire : … · ignorer cette marque" });
      box.value = c && chosen < 0 ? c.instruction || "" : "";
      const edit = el("div", { class: "hidden" }, box, el("div", { class: "row" },
        el("button", { class: "primary", text: "Enregistrer", onclick: () => put("correction", it.index, box.value) }),
        el("button", { class: "ghost", text: "Annuler", onclick: () => edit.classList.add("hidden") })));
      what.append(el("div", { class: "row" }, el("button", {
        text: c && chosen < 0 ? "Modifier la consigne" : opts.length ? "Autre correction (consigne à l'IA)…" : "Correction",
        onclick: () => { edit.classList.toggle("hidden"); box.focus(); } })), edit);
    }
    return el("div", { class: "item verify" }, head(it), what);
  };
  const otherNode = (it) => {
    const what = el("div", { class: "what" });
    if (it.consigne) what.append(el("div", { class: "hint", text: `Consigne : « ${it.consigne} »` }));
    if (it.cible) what.append(el("div", { text: `Texte visé : « ${it.cible} »` }));
    if (it.texte) what.append(el("div", { text: (it.type === "commentaire" ? "Commentaire : " : "Lu : ") + `« ${it.texte} »` }));
    what.append(lex(it) || "");
    if (it.avis) what.append(el("div", { class: "reason", text: `Tranché par ${it.avis}` + (it.avant ? ` (d'abord lu : ${it.avant})` : "") }));
    what.append(img(it) || "");
    return el("div", { class: "item" }, head(it, it.statut), what);
  };
  const list = $("#detail-list");
  list.replaceChildren();
  const top = el("div", { class: "row" });
  if (problems.length) {
    top.append(el("b", { text: `${problems.length} point(s) à vérifier` }));
    if (pending) top.append(el("button", { class: "primary",
      title: "Écrire les choix dans le Word (les consignes passent par l'IA), puis une seule nouvelle version",
      text: withAI ? `Appliquer (${pending}) — consignes lues par l'IA` : `Appliquer les choix (${pending})`,
      onclick: () => { closeDetail(); act(`/api/rounds/${r.id}/corrections`); } }));
  } else top.append(el("span", { class: "hint", text: "Aucun point à vérifier dans ce retour." }));
  list.append(top, ...problems.map(problemNode));
  const settled = others.filter((it) => it.avis), rest = others.filter((it) => !it.avis);
  if (settled.length) list.append(el("p", { class: "hint", text: `${settled.length} point(s) tranché(s) par l'avis de Claude, appliqué(s) :` }), ...settled.map(otherNode));
  if (rest.length) {
    const more = el("div", { class: "hidden" }, ...rest.map(otherNode));
    const link = el("a", { href: "#", class: "hint", text: `Voir les ${rest.length} autres opérations ▾`, onclick: (e) => {
      e.preventDefault(); more.classList.toggle("hidden");
      link.textContent = more.classList.contains("hidden") ? `Voir les ${rest.length} autres opérations ▾` : "Masquer ▴"; } });
    list.append(link, more);
  }
  $("#detail").classList.remove("hidden");
  $("#detail").scrollIntoView({ behavior: "smooth" });
}

function closeDetail() {
  $("#detail").classList.add("hidden");
  openRound = null;
  openDoc = null;
}

function renderEngine(eng) {
  const key = JSON.stringify(eng);
  if (key === lastEngine) return;  // redrawn only when it changes (a button replaced under the pointer loses its click)
  lastEngine = key;
  const box = $("#engine");
  box.classList.toggle("hidden", !eng);
  if (!eng) return;
  const pick = (c) => api("/api/engine", { method: "POST", body: JSON.stringify({ text: c }) })
    .then(() => { banner(""); refresh(); }).catch((e) => banner(e.message));
  const group = el("span", { class: "seg-group" });
  for (const [c, label, title] of ENGINES)
    group.append(el("button", { class: eng.choice === c ? "on" : "", title: title(eng), text: label, onclick: () => pick(c) }));
  box.replaceChildren(el("span", { class: "hint", text: "Lecture : " }), group);
  if ((eng.choice === "claude" || eng.choice === "layer") && !eng.claude)
    box.append(el("span", { class: "reason", text: " Claude indisponible (installez Claude Code puis « claude » → /login)" }));
}

async function refresh() {
  let s;
  try { s = await api("/api/state"); } catch (e) { banner(e.message); return; }
  renderEngine(s.engine);
  $("#status").textContent = [s.engine ? "" : s.claude ? `IA : ${s.claude}` : "Claude indisponible (Claude Code ou clé API)",
    s.paired ? `tablette jumelée (${s.folder ? `dossier « ${s.folder} »` : "racine"})` : "tablette non jumelée",
    s.busy ? "travail en cours…" : ""].filter(Boolean).join(" · ");
  if (s.error) banner(s.error.startsWith("Dossier") ? s.error : `Dernière erreur : ${s.error}`);
  $("#pair").classList.toggle("hidden", s.paired);
  const link = $("#connect-link");
  link.textContent = s.connect_url;
  link.href = s.connect_url;
  $("#where").textContent = `Word : ${s.docs_dir} · Retours (Power Automate) : ${s.inbox_dir}`;
  const nl = $("#new-list");
  nl.replaceChildren();
  if (!s.auto_send) s.unregistered.forEach((n) => nl.append(el("div", { class: "row" }, el("span", { text: n }),
    el("button", { class: "primary", text: "Envoyer en révision", onclick: () => act("/api/enroll", { name: n }) }))));
  $("#new-files").classList.toggle("hidden", !nl.children.length);
  const cal = s.calibration || { message: "", sizes: [] };
  $("#calib-msg").textContent = cal.message || (cal.sizes.length ? `Calibrée (${cal.sizes.join(", ")})` : "Pas encore calibrée");
  if (s.changes === lastChanges) return;
  lastChanges = s.changes;
  const current = s.documents.filter((d) => !d.archived_at), old = s.documents.filter((d) => d.archived_at);
  old.sort((a, b) => b.archived_at.localeCompare(a.archived_at));
  $("#docs").replaceChildren(...current.map(renderDoc));
  $("#empty").classList.toggle("hidden", current.length > 0);
  $("#archives").classList.toggle("hidden", !old.length);
  $("#arch-head").textContent = `Archives (${old.length}) ${archOpen ? "▴" : "▾"}`;
  $("#arch-list").replaceChildren(...old.map(renderDoc));
  $("#arch-list").classList.toggle("hidden", !archOpen);
  if (openRound && openDoc) {  // a new reading or corrections: the open « Détails » follow
    const d = s.documents.find((x) => x.code === openDoc.code);
    const r = d && d.rounds.find((x) => x.id === openRound);
    if (r && r.status === "APPLIQUE") showRound(d, r); else closeDetail();
  }
}

$("#btn-pair").addEventListener("click", async () => {
  try {
    await api("/api/remarkable/pair", { method: "POST", body: JSON.stringify({ code: $("#pair-code").value }) });
    $("#pair-code").value = "";
    banner("");
    refresh();
  } catch (e) { banner(e.message); }
});
$("#btn-calib-send").addEventListener("click", () => act("/api/calibration/send"));
$("#btn-calib-read").addEventListener("click", () => act("/api/calibration/read"));
$("#detail-close").addEventListener("click", closeDetail);
$("#arch-head").addEventListener("click", () => { archOpen = !archOpen; lastChanges = -1; refresh(); });
$("#btn-quit").addEventListener("click", async () => {
  if (!confirm("Quitter l'agent ? Les retours de la tablette ne seront plus traités tant qu'il est fermé.")) return;
  await api("/api/quit", { method: "POST" }).catch(() => {});
  document.body.replaceChildren(el("p", { class: "hint", text: "Agent fermé. Relancez-le par son raccourci." }));
});

refresh();
setInterval(refresh, 3000);
