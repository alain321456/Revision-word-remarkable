"""What Claude may answer (tool input schemas). Claude only proposes; the code validates, finds the text and writes."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Kind = Literal["supprimer", "remplacer", "inserer", "deplacer", "renvoi", "commentaire", "a_verifier"]
Side = Literal["apres", "avant"]


class Edit(BaseModel):
    type: Kind = Field(description="supprimer | remplacer | inserer | deplacer | renvoi | commentaire | a_verifier")
    marques: list[str] = Field(default_factory=list, description="Identifiants des marques expliquées (M1, M2…)")
    ligne: str = Field("", description="Ligne du document où se trouve la cible ou le point d'insertion (L12)")
    cible: str = Field("", description="Texte EXACT du document visé, copié de la liste des lignes (supprimer, remplacer, "
                                       "deplacer, commentaire, a_verifier)")
    texte: str = Field("", description="Nouveau texte (remplacer, inserer), texte du commentaire (commentaire) ou "
                                       "transcription de la marque (a_verifier)")
    ancre: str = Field("", description="inserer / renvoi : mots EXACTS du document juste à côté du point d'insertion")
    position: Side = Field("apres", description="inserer / renvoi : insertion après ou avant l'ancre")
    dest_ligne: str = Field("", description="deplacer : ligne de destination")
    dest_ancre: str = Field("", description="deplacer : mots EXACTS du document à côté de la destination")
    dest_position: Side = Field("apres", description="deplacer : après ou avant dest_ancre")
    numero: int | None = Field(None, description="renvoi : numéro écrit dans le texte (1, 2, 3…)")
    sur: bool = Field(True, description="false si la lecture de la marque ou son intention est incertaine")
    raison: str = Field("", description="a_verifier ou sur=false : ce qui est ambigu, en quelques mots")


class PageEdits(BaseModel):
    edits: list[Edit] = Field(default_factory=list)


class Renvoi(BaseModel):
    numero: int
    texte: str = Field(description="Transcription fidèle du bloc qui suit ce numéro")
    sur: bool = True


class InsertPage(BaseModel):
    renvois: list[Renvoi] = Field(default_factory=list)
    texte_sans_numero: str = Field("", description="Texte écrit sur la page sans numéro devant (sinon vide)")
