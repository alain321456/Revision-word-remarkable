-- Registre de la boucle de révision : document Word ↔ code REV ↔ versions envoyées ↔ retours annotés.
CREATE TABLE IF NOT EXISTS changes (n INTEGER NOT NULL);
INSERT INTO changes SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM changes);

CREATE TABLE IF NOT EXISTS documents (
  code        TEXT PRIMARY KEY,               -- « a3f2 » (affiché REV-a3f2)
  docx_name   TEXT NOT NULL UNIQUE,           -- nom du fichier dans DOCS_DIR (le Word de référence)
  title       TEXT NOT NULL,
  version     INTEGER NOT NULL DEFAULT 0,     -- dernière version produite
  status      TEXT NOT NULL DEFAULT 'NOUVEAU',-- NOUVEAU | ENVOYE | A_ENVOYER | TRAITEMENT | ATTENTE_WORD | TERMINE | ERREUR
  message     TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  archived_at TEXT                            -- rangé dans « Archives » du volet (l'état du document ne change pas)
);

CREATE TABLE IF NOT EXISTS versions (
  code        TEXT NOT NULL REFERENCES documents(code),
  n           INTEGER NOT NULL,
  pdf_name    TEXT NOT NULL,                  -- nom sur la tablette : « REV-a3f2 v2 - Titre.pdf »
  pages       INTEGER NOT NULL,
  round_date  TEXT,                           -- date des modifications surlignées dans cette version (NULL pour v1)
  sent_at     TEXT,
  sent_where  TEXT,
  send_error  TEXT,
  created_at  TEXT NOT NULL,
  rm_id       TEXT,                           -- id du document dans le nuage reMarkable (« Récupérer de la tablette »)
  PRIMARY KEY (code, n)
);

CREATE TABLE IF NOT EXISTS rounds (
  id          INTEGER PRIMARY KEY,
  code        TEXT NOT NULL REFERENCES documents(code),
  n           INTEGER NOT NULL,               -- version annotée
  file_name   TEXT NOT NULL,
  file_sha    TEXT NOT NULL UNIQUE,           -- un même PDF reçu deux fois n'est traité qu'une fois
  status      TEXT NOT NULL,                  -- RECU | A_APPLIQUER | ATTENTE_WORD | APPLIQUE | SANS_ANNOTATION | ERREUR
  message     TEXT NOT NULL DEFAULT '',
  marks       INTEGER NOT NULL DEFAULT 0,
  applied     INTEGER NOT NULL DEFAULT 0,
  comments    INTEGER NOT NULL DEFAULT 0,
  verify      INTEGER NOT NULL DEFAULT 0,
  round_date  TEXT,
  received_at TEXT NOT NULL,
  applied_at  TEXT
);
