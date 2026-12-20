// Fenêtre de l'agent : état des documents, tours de révision, jumelage. Jamais innerHTML avec des données.
"use strict";

const $ = (s) => document.querySelector(s);
let lastChanges = -1;
let openRound = null;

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
  SANS_ANNOTATION: "aucune annotation", ERREUR: "erreur",
};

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
  node.querySelector('[data-act="upload"]').classList.toggle("hidden", d.status !== "A_ENVOYER");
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
  renvoi: "Insertion (renvoi)", commentaire: "Commentaire", a_verifier: "À vérifier",
};

async function showRound(doc, r) {
  openRound = r.id;
  const data = await api(`/api/rounds/${r.id}`);
  $("#detail-title").textContent = `${doc.title} — retour de la v${r.n}`;
  const list = $("#detail-list");
  list.replaceChildren();
  const items = data.details || [];
  items.sort((a, b) => (a.statut.startsWith("à vérifier") ? 0 : 1) - (b.statut.startsWith("à vérifier") ? 0 : 1));
  for (const it of items) {
    const verify = it.statut.startsWith("à vérifier");
    const what = el("div", { class: "what" });
    if (it.cible) what.append(el("div", { text: `Texte visé : « ${it.cible} »` }));
    if (it.texte) what.append(el("div", { text: (it.type === "commentaire" ? "Commentaire : " : "Lu : ") + `« ${it.texte} »` }));
    if (it.raison) what.append(el("div", { class: "reason", text: it.raison }));
    for (const c of (it.crops || []).slice(0, 1)) {
      if (c) what.append(el("img", { src: `/api/rounds/${r.id}/image/${encodeURIComponent(c)}`, alt: "" }));
    }
    list.append(el("div", { class: "item" + (verify ? " verify" : "") },
      el("div", {}, el("div", { text: KIND[it.type] || it.type }),
        el("div", { class: "k", text: `page ${it.page} · ${it.statut}` })), what));
  }
  if (!items.length) list.append(el("p", { class: "hint", text: "Rien à afficher." }));
  $("#detail").classList.remove("hidden");
  $("#detail").scrollIntoView({ behavior: "smooth" });
}

async function refresh() {
  let s;
  try { s = await api("/api/state"); } catch (e) { banner(e.message); return; }
  $("#status").textContent = [s.claude ? `IA : ${s.claude}` : "IA indisponible (Claude Code, clé API ou Ollama)",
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
  const docs = $("#docs");
  docs.replaceChildren(...s.documents.map(renderDoc));
  $("#empty").classList.toggle("hidden", s.documents.length > 0);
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
$("#detail-close").addEventListener("click", () => { $("#detail").classList.add("hidden"); openRound = null; });
$("#btn-quit").addEventListener("click", async () => {
  if (!confirm("Quitter l'agent ? Les retours de la tablette ne seront plus traités tant qu'il est fermé.")) return;
  await api("/api/quit", { method: "POST" }).catch(() => {});
  document.body.replaceChildren(el("p", { class: "hint", text: "Agent fermé. Relancez-le par son raccourci." }));
});

refresh();
setInterval(refresh, 3000);
