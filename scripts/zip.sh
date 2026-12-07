#!/usr/bin/env bash
# Zbalí projekt na odovzdanie (pokyn predmetu: jeden ZIP meno1_meno2_DT1.zip, poslať mailom).
#   scripts/zip.sh                 -> dist/Matuska_Gergely_DT1.zip, len kód a dokumentácia
# Vynechá zadanie, ťahák (docs/obhajoba.md, docs/tahak), prezentáciu a návrh (docs/superpowers).
# Berie súbory evidované v gite v AKTUÁLNOM stave pracovného priečinka (aj neuložené commity),
# takže po úprave dokumentácie vo Worde stačí skript spustiť znova. Nikdy nezbalí .env, .venv ani dáta DB.
set -euo pipefail
cd "$(dirname "$0")/.."

NAME="Matuska_Gergely_DT1"
OUT="dist/$NAME.zip"
# zadanie a šablóna sú od vyučujúceho; ťahák, prezentácia a návrh sa neodovzdávajú (Samuel, 2026-12-07)
EXCLUDE='^docs/(zadanie|superpowers|tahak|prezentacia)/|^docs/obhajoba\.md$'

mkdir -p dist
rm -f "$OUT"
git ls-files | grep -Ev "$EXCLUDE" | grep -Ev '(^|/)\.env$|~\$' | sed "s|^|$NAME/|" > dist/.zoznam
ln -sfn .. "dist/$NAME"                       # zip potrebuje cesty s priečinkom NAME/
(cd dist && zip -q -X "$NAME.zip" -@ < .zoznam)
rm -f "dist/$NAME" dist/.zoznam
echo "hotovo: $OUT ($(du -h "$OUT" | cut -f1), $(unzip -l "$OUT" | tail -1 | awk '{print $2}') súborov)"
