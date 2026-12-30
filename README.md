# Clip Cutter Auto

Transforme un stream de 3 h en 10 clips viraux. Application Windows 10/11 (x64) — PySide6 + ffmpeg embarqué.
Toutes les fonctionnalités sont incluses, sans licence, sans compte, sans abonnement.
Découpage 100 % local : aucune vidéo n'est envoyée en ligne.

## Fonctionnalités

- Détection automatique des moments forts : énergie audio + changements de scène (analyse 100 % locale).
- Modes de détection : Auto (audio + scènes), Énergie audio, Changements de scène, Découpage régulier.
- Sensibilité Prudente / Équilibrée / Intense, 1 à 20 clips, durée cible de 5 à 180 s.
- Formats d'export prêts à publier : 9:16 (1080×1920 Shorts / TikTok / Reels), 1:1 (1080×1080),
  4:5 (1080×1350), 16:9 (1920×1080), Original.
- Cadrage : rognage centré ou fond flou (arrière-plan flouté gaussien), ou original.
- Sous-titres incrustés : fichier `.srt` / `.vtt` (découpé et synchronisé par clip) ou transcription
  automatique locale via Whisper (`faster-whisper`, optionnel).
- Bandeau de titre incrusté optionnel (texte + fond rouge de la marque).
- Export H.264 + AAC MP4 avec faststart, qualité Rapide / Équilibré / Haute, progression par clip,
  annulation propre.
- Liste de clips éditable : cases à cocher, ajustement Début / Fin au double-clic, ajout de clip manuel, retrait.
- Historique local des exports (500 entrées) avec ouverture du dossier.
- Glisser-déposer une vidéo sur la fenêtre.
- Thème clair vert clair + accents rouges par défaut, thème sombre, choix mémorisé.
- ffmpeg embarqué dans l'installateur (analyse, export, sous-titres).

## Développement

```powershell
# venv
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# icônes
.\.venv\Scripts\python make_icon.py

# test hors écran
.\.venv\Scripts\python smoke_test.py

# lancement
.\.venv\Scripts\python main.py
```

## Build

```powershell
.\build.ps1              # PyInstaller + installateur Inno -> installer\ClipCutterAuto-Setup-1.0.2.exe
.\build.ps1 -SkipInstaller
```

## Auto-test du build gelé

```powershell
ClipCutterAuto.exe --self-test %TEMP%\clipcutterauto-selftest.txt
```

Vérifie les imports `config`, `analyzer`, `clipper`, `subtitles`, PySide6, la présence de ffmpeg,
les paramètres et la version de l'application.

## Publication

- Release GitHub : tag `v*` déclenche `.github/workflows/release.yml` (Velopack).
- `release.ps1 -NoUpload` construit le pack local dans `Releases\`.
- Identifiant Velopack : `SWBS.ClipCutterAuto`, canal `win`.

## Avertissement d'usage

L'utilisateur reste responsable du respect des conditions d'utilisation des plateformes et des droits
d'auteur des contenus découpés et publiés.
