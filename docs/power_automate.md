# Retour de la tablette : courriel → Power Automate → dossier OneDrive

L'agent ne se connecte jamais à la boîte courriel. Un flux Power Automate (côté Microsoft 365) dépose le PDF annoté dans un
dossier OneDrive synchronisé sur le PC ; ce dossier est `INBOX_DIR` dans `.env`.

## 1. Sur la tablette

Document annoté (« REV-a3f2 v2 - Titre ») → **Partager › Envoyer par courriel** → votre adresse Outlook (ULaval).
L'expéditeur est `my@remarkable.com` ; la pièce jointe garde le nom du document : `REV-a3f2 v2 - Titre.pdf`.

## 2. Le dossier OneDrive

Créer `OneDrive - Université Laval\Révision\En traitement` (le flux y écrit ; l'agent y lit, puis range les fichiers dans
`traites\` ou `erreurs\`). Dans `.env` :

```
INBOX_DIR=C:\Users\<vous>\OneDrive - Université Laval\Révision\En traitement
```

Dans Outlook, créer aussi le dossier de courrier **Révision** (le flux y range les courriels traités).

## 3. Le flux (make.powerautomate.com → Créer → Flux de cloud automatisé)

1. **Déclencheur** : Office 365 Outlook — *Lorsqu'un nouveau courrier électronique arrive (V3)*
   - Dossier : `Boîte de réception`
   - De : `my@remarkable.com`
   - Inclure les pièces jointes : **Oui** · Uniquement avec des pièces jointes : **Oui**
2. **Initialiser une variable** : `estRevision`, type Booléen, valeur `false`.
3. **Appliquer à chacun** : *Pièces jointes* (du déclencheur)
   - **Condition** : *Nom de la pièce jointe* **commence par** `REV-`
     - Si oui :
       - OneDrive Entreprise — **Créer un fichier** : Chemin du dossier `/Révision/En traitement`,
         Nom du fichier = *Nom de la pièce jointe*, Contenu du fichier = *Contenu de la pièce jointe*
       - **Définir la variable** `estRevision` = `true`
4. **Condition** : `estRevision` est égal à `true`
   - Si oui : Office 365 Outlook — **Déplacer le courrier électronique (V2)** : ID du message = *ID du message*,
     Dossier = `Révision`.

Un courriel de la tablette **sans** pièce jointe `REV-` (document ordinaire) n'est pas touché : il reste dans la boîte de
réception, comme avant (l'agent de tâches le traite s'il est marqué d'un indicateur).

## 4. Gmail (facultatif)

Si la tablette envoie vers Gmail : filtre Gmail `from:my@remarkable.com has:attachment filename:REV` → **Transférer** à
l'adresse Outlook (Gmail demande de confirmer l'adresse de transfert une fois). L'expéditeur devient alors votre adresse
Gmail : dans le déclencheur, mettre cette adresse dans « De », ou laisser « De » vide (la condition sur `REV-` suffit).

## 5. Vérifier

Envoyer un document `REV-…` depuis la tablette : le PDF apparaît dans `En traitement` en moins d'une minute (selon la
synchronisation OneDrive), puis l'agent le déplace dans `En traitement\traites\` et la fenêtre de l'agent affiche le tour.
Historique du flux : make.powerautomate.com → Mes flux → le flux → Historique des exécutions.
