#!/usr/bin/env bash
# Zbalí projekt na odovzdanie (pokyn predmetu: jeden ZIP meno1_meno2_DT1.zip, poslať mailom).
#   scripts/zip.sh                 -> dist/Matuska_Gergely_DT1.zip
#   scripts/zip.sh --bez-superpowers   vynechá aj docs/superpowers (návrh a plán)
# Berie súbory evidované v gite v AKTUÁLNOM stave pracovného priečinka (aj neuložené commity),
# takže po úprave dokumentácie vo Worde stačí skript spustiť znova. Nikdy nezbalí .env, .venv ani dáta DB.
set -euo pipefail
cd "$(dirname "$0")/.."

NAME="Matuska_Gergely_DT1"
OUT="dist/$NAME.zip"
EXCLUDE='^docs/zadanie/'                      # zadanie a šablóna sú od vyučujúceho
[[ "${1:-}" == --bez-superpowers ]] && EXCLUDE='^docs/(zadanie|superpowers)/'

mkdir -p dist
rm -f "$OUT"
git ls-files | grep -Ev "$EXCLUDE" | grep -Ev '(^|/)\.env$|~\$' | sed "s|^|$NAME/|" > dist/.zoznam
ln -sfn .. "dist/$NAME"                       # zip potrebuje cesty s priečinkom NAME/
(cd dist && zip -q -X "$NAME.zip" -@ < .zoznam)
rm -f "dist/$NAME" dist/.zoznam
echo "hotovo: $OUT ($(du -h "$OUT" | cut -f1), $(unzip -l "$OUT" | tail -1 | awk '{print $2}') súborov)"
