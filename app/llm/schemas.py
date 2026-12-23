"""What Claude may answer (tool input schemas). Claude only proposes; the code validates, finds the text and writes."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Kind = Literal["supprimer", "remplacer", "inserer", "deplacer", "reformuler", "saut", "renvoi", "commentaire", "a_verifier"]
Side = Literal["apres", "avant"]


class Edit(BaseModel):
    type: Kind = Field(description="supprimer | remplacer | inserer | deplacer | reformuler | saut | renvoi | "
                                  "commentaire | a_verifier")
    marques: list[str] = Field(default_factory=list, description="Identifiants des marques expliquées (M1, M2…)")
    ligne: str = Field("", description="Ligne du document où se trouve la cible ou le point d'insertion (L12)")
    cible: str = Field("", description="Texte EXACT du document visé, copié de la liste des lignes (supprimer, remplacer, "
                                       "deplacer, reformuler, commentaire, a_verifier)")
    texte: str = Field("", description="Nouveau texte (remplacer, inserer), passage final complet (reformuler), texte du "
                                       "commentaire (commentaire) ou "
                                       "transcription de la marque (a_verifier)")
    barres: list[str] = Field(default_factory=list, description="reformuler : chaque portion barrée de la cible, mots EXACTS")
    ajouts: list[str] = Field(default_factory=list, description="reformuler : chaque texte manuscrit ajouté, tel qu'écrit")
    ancre: str = Field("", description="inserer / saut / renvoi : mots EXACTS du document juste à côté du point d'insertion")
    position: Side | None = Field(None, description="inserer / saut / renvoi : insertion après ou avant l'ancre "
                                                    "(sans valeur : saut = avant, autres = apres)")
    dest_ligne: str = Field("", description="deplacer : ligne de destination")
    dest_ancre: str = Field("", description="deplacer : mots EXACTS du document à côté de la destination")
    dest_position: Side = Field("apres", description="deplacer : après ou avant dest_ancre")
    numero: int | None = Field(None, description="renvoi : numéro écrit dans le texte (1, 2, 3…)")
    sur: bool = Field(True, description="false si la lecture de la marque ou son intention est incertaine")
    raison: str = Field("", description="a_verifier ou sur=false : ce qui est ambigu, en quelques mots")
    autre: str = Field("", description="sur=false : l'autre lecture possible du texte manuscrit (sinon vide)")

    @model_validator(mode="after")
    def _default_side(self):
        if self.position is None:  # « // » is drawn before the words that start the new paragraph
            self.position = "avant" if self.type == "saut" else "apres"
        return self


class PageEdits(BaseModel):
    edits: list[Edit] = Field(default_factory=list)


class Renvoi(BaseModel):
    numero: int
    texte: str = Field(description="Transcription fidèle du bloc qui suit ce numéro")
    sur: bool = True


class InsertPage(BaseModel):
    renvois: list[Renvoi] = Field(default_factory=list)
    texte_sans_numero: str = Field("", description="Texte écrit sur la page sans numéro devant (sinon vide)")


class Reading(BaseModel):
    id: str = Field(description="Identifiant de l'image (H1, H2…)")
    texte: str = Field("", description="Transcription exacte de l'écriture")
    sur: bool = Field(True, description="false si un mot est peu lisible")
    autre: str = Field("", description="si sur=false : l'autre lecture possible (sinon vide)")


class Readings(BaseModel):
    lectures: list[Reading] = Field(default_factory=list)


class Opinion(BaseModel):
    """Second opinion of the AI on a point the code could not settle (« Calque + Claude »)."""
    id: str = Field(description="Identifiant du point (P1, P2…)")
    decision: str = Field("laisser", description="appliquer (sûr) ou laisser (à vérifier par l'auteur)")
    type: str = Field("", description="supprimer, remplacer ou inserer")
    ligne: str = Field("", description="identifiant de la ligne imprimée visée (L3…), parmi celles données")
    cible: str = Field("", description="mots exacts de la ligne à supprimer ou à remplacer")
    texte: str = Field("", description="nouveau texte (remplacer, inserer)")
    ancre: str = Field("", description="mots exacts de la ligne près du point d'insertion")
    position: str = Field("apres", description="avant ou apres l'ancre")
    raison: str = Field("", description="pourquoi, en une phrase")


class Opinions(BaseModel):
    avis: list[Opinion] = Field(default_factory=list)


def _salvage(item) -> dict | None:
    """An operation the AI wrote badly (unknown type, wrong field) becomes a point to check on its marks, not lost."""
    if not isinstance(item, dict):
        return None
    marks = [m for m in item.get("marques") or [] if isinstance(m, str)] if isinstance(item.get("marques"), list) else []
    if not marks:
        return None
    text = item.get("texte") if isinstance(item.get("texte"), str) else ""
    line = item.get("ligne") if isinstance(item.get("ligne"), str) else ""
    target = item.get("cible") if isinstance(item.get("cible"), str) else ""
    return {"type": "a_verifier", "marques": marks, "ligne": line, "cible": target, "texte": text, "sur": False,
            "raison": "réponse de l'IA incomplète pour cette marque"}


def validate_lenient(model: type[BaseModel], obj):
    """model.model_validate(obj), item by item when a whole answer fails: one invalid item is dropped (an Edit becomes
    « à vérifier » on its marks) and the rest of the page is kept. Raises if the answer itself is unusable."""
    from pydantic import ValidationError
    from typing import get_args
    try:
        return model.model_validate(obj)
    except ValidationError:
        if not isinstance(obj, dict):
            raise
    fixed = dict(obj)
    for name, f in model.model_fields.items():
        args = get_args(f.annotation)
        item_model = args[0] if args and isinstance(args[0], type) and issubclass(args[0], BaseModel) else None
        if item_model is None or not isinstance(obj.get(name), list):
            continue
        kept = []
        for it in obj[name]:
            try:
                kept.append(item_model.model_validate(it).model_dump())
            except ValidationError:
                again = _salvage(it) if item_model is Edit else None
                if again is not None:
                    kept.append(again)
        fixed[name] = kept
    return model.model_validate(fixed)


def first_json_object(text: str) -> dict:
    """The first JSON object of an answer (alone, inside a ```json block, or with a sentence around it): decoded from
    its first « { » with raw_decode, so a second object or a brace in the sentence after it does not break it."""
    import json
    dec = json.JSONDecoder()
    for k, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text, k)
            except ValueError:
                continue
            if isinstance(obj, dict):
                return obj
    raise ValueError("aucun objet JSON dans la réponse")
