# Crée le raccourci « Révision reMarkable » : lance l'agent avec pythonw.exe (aucune fenêtre de commande).
# Les messages vont dans data\logs\app.log. Usage (dans ce dossier) :
#   powershell -ExecutionPolicy Bypass -File .\creer_raccourci.ps1              # raccourci dans ce dossier
#   ... -Bureau      aussi sur le bureau
#   ... -Demarrer    aussi dans le menu Démarrer
#   ... -Ouverture   lancement à l'ouverture de session Windows, sans fenêtre (la boucle tourne en arrière-plan)
param([switch]$Bureau, [switch]$Demarrer, [switch]$Ouverture)

$root = $PSScriptRoot
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) { throw "Introuvable : $pyw (lancer d'abord installer.ps1)" }

$name = "Révision reMarkable.lnk"
$targets = @(@{ Path = (Join-Path $root $name); Args = "-m app" })
if ($Bureau) { $targets += @{ Path = (Join-Path ([Environment]::GetFolderPath("Desktop")) $name); Args = "-m app" } }
if ($Demarrer) { $targets += @{ Path = (Join-Path ([Environment]::GetFolderPath("Programs")) $name); Args = "-m app" } }
if ($Ouverture) { $targets += @{ Path = (Join-Path ([Environment]::GetFolderPath("Startup")) $name); Args = "-m app --no-browser" } }

$shell = New-Object -ComObject WScript.Shell
foreach ($t in $targets) {
  $lnk = $shell.CreateShortcut($t.Path)
  $lnk.TargetPath = $pyw
  $lnk.Arguments = $t.Args
  $lnk.WorkingDirectory = $root
  $lnk.IconLocation = (Join-Path $root "web\app.ico")
  $lnk.Description = "Boucle de révision Word ↔ reMarkable"
  $lnk.Save()
  Write-Host "Raccourci créé : $($t.Path)"
}
