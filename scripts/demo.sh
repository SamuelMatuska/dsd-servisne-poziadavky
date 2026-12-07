#!/usr/bin/env bash
# Scenár obhajoby ("jednotný test") – 10 krokov v poradí zo zadania, každý končí PASS alebo FAIL.
#
#   scripts/demo.sh            lokálne (Docker Compose): uzly A/B/C na portoch 8001–8003
#   scripts/demo.sh --vm       3 virtuálne stroje (Docker Swarm): porty 18001–18003
#   scripts/demo.sh --pause    počká na Enter pred každým krokom (na obhajobu); dá sa spojiť s --vm
#   scripts/demo.sh --recovery po 10 krokoch navyše zabije kontajnery api a worker uzla B a čaká na ich obnovu
#   scripts/demo.sh --resync   po 10 krokoch navyše zmaže celú databázu uzla B (aj volume) a čaká, kým sa
#                              uzol sám doplní od A a C (anti-entropy); spúšťa sa aj s --recovery
#
# Požiadavky: bash, curl, jq, docker (a limactl pre --vm). Skript nemaže dáta (žiadne `down -v`);
# jediná výnimka je doplnok --resync, ktorý zámerne zmaže databázu uzla B (dáta sa vrátia od ostatných uzlov).
# Príkazy, ktoré skript posiela (curl, docker, psql), vypisuje modro so znakom $, aby sa dali zopakovať ručne.
# Exit kód: 0 = všetko PASS, 1 = aspoň jeden FAIL.
set -uo pipefail
cd "$(dirname "$0")/.."

MODE=compose; PAUSE=0; RECOVERY=0; RESYNC=0
for arg in "$@"; do
  case "$arg" in
    --vm) MODE=vm ;;
    --pause) PAUSE=1 ;;
    --recovery) RECOVERY=1; RESYNC=1 ;;
    --resync) RESYNC=1 ;;
    -h|--help) sed -n 2,14p "$0"; exit 0 ;;
    *) echo "Neznámy prepínač: $arg (použi --vm, --pause, --recovery, --resync)" >&2; exit 2 ;;
  esac
done
command -v jq >/dev/null || { echo "Chýba jq (brew install jq)" >&2; exit 2; }

# ---------------------------------------------------------------- nastavenie podľa režimu
if [[ $MODE == vm ]]; then
  PORT_BASE=18000; DOZZLE=19999
  CUT=(deploy/partition-vm.sh cut b);  HEAL=(deploy/partition-vm.sh heal b)
  CUT_INFO="na VM dsd-b: iptables -I INPUT/OUTPUT -p udp --dport 4789 -j DROP (zahodí overlay VXLAN)"
  HEAL_INFO="na VM dsd-b: iptables -D INPUT/OUTPUT -p udp --dport 4789 -j DROP"
else
  PORT_BASE=8000; DOZZLE=9999
  CUT=(scripts/partition.sh cut b);    HEAL=(scripts/partition.sh heal b)
  CUT_INFO="docker network disconnect <projekt>_cluster pre node-b-api a node-b-worker"
  HEAL_INFO="docker network connect --alias node-b-api|worker <projekt>_cluster ..."
fi
# Port uzla: A = základ+1, B = základ+2, C = základ+3
url() { case "$1" in a) echo "http://localhost:$((PORT_BASE + 1))";; b) echo "http://localhost:$((PORT_BASE + 2))";; c) echo "http://localhost:$((PORT_BASE + 3))";; esac; }

# Reštart vybraných súčastí uzla B (db, api, worker); db sa reštartuje spolu s volume, dáta musia prežiť.
restart_b() {
  local part
  if [[ $MODE == vm ]]; then
    for part in "$@"; do
      cmd "limactl shell dsd-a -- sudo docker service update --force dsd_node-b-$part"
      limactl shell dsd-a -- sudo docker service update --force --detach=false "dsd_node-b-$part" </dev/null >/dev/null 2>&1 || return 1
    done
  else
    cmd "docker compose restart ${*/#/node-b-}"
    docker compose restart "${@/#/node-b-}" >/dev/null 2>&1
  fi
}

# SQL priamo v databáze uzla (dôkaz zvnútra): psql_on a|b|c "SQL" -> výstup bez hlavičiek. SQL ide cez stdin.
psql_on() {
  local cid
  if [[ $MODE == vm ]]; then
    cid=$(limactl shell "dsd-$1" -- sudo docker ps -q -f "name=dsd_node-$1-db" </dev/null | head -1)
    cmd "limactl shell dsd-$1 -- sudo docker exec -i $cid psql -U tickets -d tickets -tA -c \"$2\""
    limactl shell "dsd-$1" -- sudo docker exec -i "$cid" psql -U tickets -d tickets -tA <<<"$2"
  else
    cmd "docker compose exec -T node-$1-db psql -U tickets -d tickets -tA -c \"$2\""
    docker compose exec -T "node-$1-db" psql -U tickets -d tickets -tA <<<"$2"
  fi
}

# ---------------------------------------------------------------- farby a výpisy
if [[ -t 1 || -n ${FORCE_COLOR:-} ]]; then
  GREEN=$'\033[32m'; CYAN=$'\033[36m'; RED=$'\033[31m'; BOLD=$'\033[1m'; DIM=$'\033[2m'; RESET=$'\033[0m'
else
  GREEN=''; CYAN=''; RED=''; BOLD=''; DIM=''; RESET=''
fi
TMPD=$(mktemp -d)
FAILS=0          # počet zlyhaných kontrol celkovo
STEP_FAILS=0     # zlyhania v aktuálnom kroku
CUT_ACTIVE=0     # 1 = uzol B je odpojený (trap ho v prípade chyby znova pripojí)

cleanup() {
  if [[ $CUT_ACTIVE == 1 ]]; then "${HEAL[@]}" </dev/null >/dev/null 2>&1; fi
  rm -rf "$TMPD"
}
trap cleanup EXIT

say()  { echo "   $*"; }
note() { echo "   ${DIM}$*${RESET}"; }
# cmd "príkaz" ["poznámka"] -> vypíše príkaz, ktorý skript posiela (na stderr, aby fungoval aj vnútri $(...))
cmd()  { echo "   ${CYAN}\$ $1${RESET}${2:+  ${DIM}# $2${RESET}}" >&2; }
pass() { echo "   ${GREEN}PASS${RESET} $*"; }
fail() { echo "   ${RED}FAIL${RESET} $*"; STEP_FAILS=$((STEP_FAILS + 1)); FAILS=$((FAILS + 1)); }
check() { # check "popis" príkaz...   -> PASS ak príkaz uspeje
  local what=$1; shift
  if "$@"; then pass "$what"; else fail "$what"; fi
}

step() { # step číslo "názov" "čo sa deje"
  if [[ $PAUSE == 1 ]]; then read -r -p $'\n   [Enter = pokračovať] ' _; fi
  STEP_FAILS=0
  echo; echo "${BOLD}━━ Krok $1/10 – $2${RESET}"; note "$3"
}
end_step() {
  if [[ $STEP_FAILS == 0 ]]; then echo "   ${GREEN}${BOLD}=> krok PASS${RESET}"; else echo "   ${RED}${BOLD}=> krok FAIL${RESET}"; fi
}

# ---------------------------------------------------------------- HTTP pomocníci
# http METHOD URL [JSON]  -> nastaví CODE (HTTP kód, 000 = bez spojenia) a BODY
http() {
  local args=(-s -m 15 -o "$TMPD/body" -w '%{http_code}' -X "$1")
  rm -f "$TMPD/body"   # pri zlyhaní spojenia nesmie ostať telo z predošlej požiadavky
  [[ -n ${3:-} ]] && args+=(-H 'Content-Type: application/json' -d "$3")
  CODE=$(curl "${args[@]}" "$2" 2>/dev/null) || CODE=000
  BODY=$(cat "$TMPD/body" 2>/dev/null || true)
}

# curl_cmd METHOD URL [JSON] -> vypíše ekvivalentný curl príkaz;  httpv = vypíše a pošle
curl_cmd() {
  local s=curl
  [[ $1 != GET ]] && s+=" -X $1"
  [[ -n ${3:-} ]] && s+=" -H 'Content-Type: application/json' -d '$3'"
  cmd "$s $2" "${4:-}"
}
httpv() { curl_cmd "$@"; http "$@"; }

# wait_for SEKUNDY príkaz...  -> opakuje príkaz každú sekundu, kým nevráti 0 (alebo vyprší limit)
wait_for() {
  local limit=$1; shift
  local end=$((SECONDS + limit))
  while (( SECONDS < end )); do "$@" && return 0; sleep 1; done
  "$@"
}

up()         { echo "$1" | tr a-z A-Z; }                                                              # a -> A
healthy()    { [[ $(curl -s -m 3 -o /dev/null -w '%{http_code}' "$(url "$1")/health" 2>/dev/null) == 200 ]]; }
hash_of()    { curl -s -m 10 "$(url "$1")/api/manifest" | jq -r .manifest_hash; }
all_equal()  { local a b c; a=$(hash_of a); b=$(hash_of b); c=$(hash_of c); [[ -n $a && $a != null && $a == "$b" && $a == "$c" ]]; }
create()     { curl_cmd POST "$(url "$1")/api/tickets" "$2"; http POST "$(url "$1")/api/tickets" "$2"; [[ $CODE == 201 ]] && jq -r .id <<<"$BODY"; }  # create uzol JSON -> id (len pri HTTP 201)
has_ticket() { http GET "$(url "$1")/api/tickets/$2"; [[ $CODE == 200 && $(jq -r .version <<<"$BODY") == "$3" ]]; }  # uzol id verzia
lacks_ticket() { http GET "$(url "$1")/api/tickets/$2"; [[ $CODE == 404 ]]; }                              # uzol id: záznam tam (ešte) nie je
outbox_empty() { [[ $(pending_on a) == 0 && $(pending_on b) == 0 && $(pending_on c) == 0 ]]; }
ids_unique()   { curl -s -m 10 "$(url "$1")/api/manifest" | jq -e '[.items[].id] | length == (unique | length)' >/dev/null; }
tombstone_on() { http GET "$(url "$1")/api/manifest"; jq -e --arg id "$2" '.items[] | select(.id == $id) | .deleted == true and .version == 2' <<<"$BODY" >/dev/null; }  # uzol id: tombstone v2
deleted_on() { lacks_ticket "$1" "$2" && tombstone_on "$1" "$2"; }                                       # uzol id: GET 404 aj tombstone v manifeste
no_checksum_errors() { [[ $(curl -s -m 10 "$(url "$1")/api/manifest" | jq -r '.checksum_errors | length') == 0 ]]; }
peer_b_offline() { [[ $(curl -s -m 5 "$(url a)/api/status" | jq -r '.peers.B.online') == false ]]; }
peer_b_online()  { [[ $(curl -s -m 5 "$(url a)/api/status" | jq -r '.peers.B.online') == true ]]; }
pending_on() { curl -s -m 5 "$(url "$1")/api/status?quick=true" | jq '[.peers[].pending] | add'; }

# sync_on UZOL -> POST /api/sync; 409 ("už beží") nie je chyba, po 1 s sa opakuje. Nastaví CODE a BODY.
sync_on() {
  local i
  curl_cmd POST "$(url "$1")/api/sync"
  for i in 1 2 3 4 5 6 7 8 9 10; do
    http POST "$(url "$1")/api/sync"
    [[ $CODE != 409 ]] && return 0
    sleep 1
  done
}

# ================================================================ KROK 1
step 1 "Spustenie uzlov A, B, C" \
     "Tri uzly (api + worker + databáza s vlastným volume) z jedného obrazu; líšia sa len NODE_ID a PEERS."
if [[ $MODE == compose ]]; then
  cmd "docker compose up -d --build"
  docker compose up -d --build >/dev/null 2>&1 || fail "docker compose up -d --build zlyhal"
else
  note "VM: stack je už nasadený (deploy/deploy.sh), čakám na /health a ukážem hostiteľov"
fi
cmd "curl $(url a)/health" "a rovnako B ($(url b)) a C ($(url c)); opakuje sa, kým nevráti 200"
for n in a b c; do
  check "uzol $(up "$n") je zdravý ($(url $n)/health)" wait_for 120 healthy "$n"
done
if [[ $MODE == vm ]]; then
  # dôkaz, že uzly bežia na troch rôznych hostiteľoch (Swarm node = VM)
  cmd "limactl shell dsd-a -- sudo docker node ls" "Swarm uzly = VM"
  limactl shell dsd-a -- sudo docker node ls </dev/null | sed 's/^/     /'
  cmd "limactl shell dsd-a -- sudo docker stack ps dsd --filter desired-state=running" "bežiace úlohy a hostitelia (stĺpec NODE)"
  limactl shell dsd-a -- sudo docker stack ps dsd --filter desired-state=running \
    --format '{{.Name}} {{.Node}} {{.CurrentState}}' </dev/null | sort | sed 's/^/     /'
  hosts=$(limactl shell dsd-a -- sudo docker stack ps dsd --filter desired-state=running --format '{{.Name}} {{.Node}}' </dev/null |
          awk '$1 ~ /node-[abc]-api/ {print $2}' | sort -u | wc -l | tr -d ' ')
  check "api uzlov A, B, C beží na 3 rôznych hostiteľoch (zistené $hosts)" [ "$hosts" = 3 ]
  cmd "limactl shell dsd-a -- sudo docker service ls --filter name=dsd_node-a-api --format '{{.Image}}'"
  say "obraz: $(limactl shell dsd-a -- sudo docker service ls --filter name=dsd_node-a-api --format '{{.Image}}' </dev/null)"
fi
say "UI: A $(url a)   B $(url b)   C $(url c)   stavový panel: $(url a)/status   logy (Dozzle): http://localhost:$DOZZLE"
end_step

# ================================================================ KROK 2
step 2 "Vytvorenie záznamu na A a overenie replikácie na B a C" \
     "Zápis ide len do lokálnej DB uzla A + outboxu; worker ho do ~2 s doručí ostatným."
T1=$(create a '{"title":"Demo: nefunguje tlačiareň","priority":"vysoka","assignee":"Ján"}')
T0=$(create a '{"title":"Demo: záznam, ktorý neskôr zmažeme","priority":"nizka"}')
say "vytvorené na A: T1 $T1, T0 $T0 (T0 zmažeme v kroku 4)"
if [[ -z $T1 || -z $T0 ]]; then fail "záznamy sa nepodarilo vytvoriť na A (očakávané HTTP 201)"; fi
cmd "curl $(url b)/api/tickets/$T1 | jq .version" "na B aj C, pre T1 aj T0; opakuje sa, kým nevráti 1"
t0=$SECONDS
check "T1 je na B (verzia 1)" wait_for 20 has_ticket b "$T1" 1
check "T1 je na C (verzia 1)" wait_for 20 has_ticket c "$T1" 1
check "T0 je na B (verzia 1)" wait_for 20 has_ticket b "$T0" 1
check "T0 je na C (verzia 1)" wait_for 20 has_ticket c "$T0" 1
note "replikácia trvala ~$((SECONDS - t0)) s"
end_step

# ================================================================ KROK 3
step 3 "Odpojenie uzla B od siete" \
     "Odpojíme B od medziuzlovej siete. Jeho UI a databáza ostávajú, uzol len nevidí A a C."
CUT_ACTIVE=1   # nastaviť pred odpojením: Ctrl+C počas `cut` tiež spustí heal v trap
cmd "${CUT[*]}" "$CUT_INFO"
"${CUT[@]}" </dev/null >/dev/null 2>&1
cmd "curl $(url b)/health" "B odpovedá lokálne"
check "B stále odpovedá lokálne (/health)" healthy b
cmd "curl $(url a)/api/status | jq .peers.B.online" "opakuje sa, kým nevráti false"
check "A vidí uzol B ako offline" wait_for 15 peer_b_offline
end_step

# ================================================================ KROK 4
step 4 "Rozdielne údaje na A aj B počas výpadku" \
     "A: nový záznam, úprava T1 (v2) a zmazanie T0. B: vlastný nový záznam a pokus upraviť cudzí T1 (403). Každý uzol pracuje len s lokálnou DB."
T2=$(create a '{"title":"Demo: nová požiadavka z A","priority":"stredna"}')
httpv PUT "$(url a)/api/tickets/$T1" '{"status":"riesi_sa"}'
update_code=$CODE; update_ver=$(jq -r .version <<<"$BODY")
check "A: úprava záznamu $T1 -> verzia 2 (HTTP $update_code)" [ "$update_code" = 200 -a "$update_ver" = 2 ]
httpv DELETE "$(url a)/api/tickets/$T0"
del_code=$CODE; del_ver=$(jq -r .version <<<"$BODY"); del_flag=$(jq -r .deleted <<<"$BODY")
check "A: zmazanie $T0 -> tombstone, verzia 2 (HTTP $del_code)" [ "$del_code" = 200 -a "$del_ver" = 2 -a "$del_flag" = true ]
cmd "curl $(url a)/api/tickets/$T0" "očakávame 404"
check "A už $T0 nevracia (404)" lacks_ticket a "$T0"
httpv PUT "$(url b)/api/tickets/$T1" '{"status":"vyriesena"}'
say "B: PUT cudzieho záznamu $T1 (vlastník A) -> HTTP $CODE: $(jq -r '.detail // empty' <<<"$BODY")"
check "pravidlo vlastníka: B nesmie meniť záznam uzla A (403)" [ "$CODE" = 403 ]
check "B stále vidí $T0 v1 (zmazanie k nemu ešte nedorazilo)" has_ticket b "$T0" 1
T3=$(create b '{"title":"Demo: nová požiadavka z B (počas výpadku)","priority":"nizka"}')
if [[ -z $T2 || -z $T3 ]]; then fail "záznam sa nepodarilo vytvoriť (očakávané HTTP 201)"; fi
say "A vytvoril $T2, B vytvoril $T3"
check "B ukladá lokálne: vidí svoj záznam" has_ticket b "$T3" 1
check "A zatiaľ nevidí záznam z B (nie je spojenie)" lacks_ticket a "$T3"
check "B zatiaľ nevidí nový záznam z A" lacks_ticket b "$T2"
cmd "curl '$(url b)/api/status?quick=true' | jq '[.peers[].pending] | add'" "počet čakajúcich operácií v outboxe (aj pre A)"
say "čakajúce operácie v outboxe – A: $(pending_on a), B: $(pending_on b)"
check "B má v outboxe čakajúce operácie" [ "$(pending_on b)" -gt 0 ]
end_step

# ================================================================ KROK 5
step 5 "Synchronizácia počas výpadku musí bezpečne zlyhať" \
     "POST /api/sync na B (a na A) musí vrátiť 503; operácie ostávajú v outboxe, prežijú aj reštart db a workera uzla B."
sync_on b
say "B: POST /api/sync -> HTTP $CODE: $(jq -r '.detail // empty' <<<"$BODY")"
check "B vrátil 503" [ "$CODE" = 503 ]
sync_on a
say "A: POST /api/sync -> HTTP $CODE: $(jq -r '.detail // empty' <<<"$BODY")"
check "A vrátil 503 (B je nedostupný)" [ "$CODE" = 503 ]
check "operácie ostali v outboxe B (nestratili sa)" [ "$(pending_on b)" -gt 0 ]
check "B stále drží svoj záznam" has_ticket b "$T3" 1
# Trvalosť outboxu: reštart databázy a workera B počas výpadku nesmie zmeniť počet čakajúcich operácií.
pend_before=$(pending_on b)
note "reštart databázy a workera uzla B (B ostáva odpojený)"
check "reštart db a workera uzla B prebehol" restart_b db worker
check "B je po reštarte zdravý (api si po reštarte DB samo otvorí nové spojenie)" wait_for 120 healthy b
httpv GET "$(url b)/api/tickets"
check "B: GET /api/tickets hneď po reštarte DB -> 200 (HTTP $CODE)" [ "$CODE" = 200 ]
pend_after=$(pending_on b)
check "čakajúce operácie B sú rovnaké pred ($pend_before) a po ($pend_after) reštarte" [ "$pend_before" = "$pend_after" -a "$pend_after" -gt 0 ]
if ! wait_for 15 peer_b_offline; then
  note "reštart uzol znova pripojil, odpájam ho"; cmd "${CUT[*]}"; "${CUT[@]}" </dev/null >/dev/null 2>&1
fi
check "B je po reštarte stále odpojený (A ho vidí offline)" wait_for 15 peer_b_offline
check "B drží záznam $T3 aj po reštarte" has_ticket b "$T3" 1
end_step

# ================================================================ KROK 6
step 6 "Obnovenie spojenia" "Pripojíme B naspäť k medziuzlovej sieti."
cmd "${HEAL[*]}" "$HEAL_INFO"
"${HEAL[@]}" </dev/null >/dev/null 2>&1; CUT_ACTIVE=0
check "B je znova zdravý" wait_for 30 healthy b
cmd "curl $(url a)/api/status | jq .peers.B.online" "opakuje sa, kým nevráti true"
check "A vidí B znova online (/api/status: peers.B.online == true)" wait_for 30 peer_b_online
end_step

# ================================================================ KROK 7
step 7 "Doplnenie všetkých chýbajúcich operácií" \
     "Worker po obnovení sám doručí čakajúce operácie (opakuje s oneskorením max. 10 s). Čakáme na zhodu manifestov."
cmd "curl $(url a)/api/manifest | jq -r .manifest_hash" "a rovnako B a C; opakuje sa, kým nie sú rovnaké"
t0=$SECONDS
check "manifest_hash je rovnaký na A, B aj C" wait_for 90 all_equal
note "zhoda po ~$((SECONDS - t0)) s"
check "B má záznam $T2 z A (v1)"  has_ticket b "$T2" 1
check "B má upravený $T1 (v2)"    has_ticket b "$T1" 2
check "A má záznam $T3 z B (v1)"  has_ticket a "$T3" 1
check "C má záznam $T3 z B (v1)"  has_ticket c "$T3" 1
check "C má upravený $T1 (v2)"    has_ticket c "$T1" 2
cmd "curl $(url a)/api/tickets/$T0" "404 na A, B aj C"
cmd "curl $(url a)/api/manifest | jq '.items[] | select(.id == \"$T0\")'" "tombstone: deleted true, verzia 2"
for n in a b c; do
  check "uzol $(up "$n"): $T0 je zmazaný (GET -> 404) a v manifeste je tombstone, verzia 2" \
        wait_for 30 deleted_on "$n" "$T0"
done
cmd "curl '$(url a)/api/status?quick=true' | jq '[.peers[].pending] | add'" "A, B aj C musia vrátiť 0"
check "outbox všetkých uzlov je prázdny (všetko potvrdené)" wait_for 20 outbox_empty
end_step

# ================================================================ KROK 8
step 8 "Opakovaná synchronizácia – žiadne duplicity" \
     "Simulujeme stratené potvrdenie: v outboxe A zrušíme delivered_at, takže sync pošle operácie znova. Inbox (op_id) ich len potvrdí."
OPS="SELECT op_id FROM outbox WHERE ticket_id IN ('$T0','$T1','$T2')"
cmd "curl $(url a)/api/manifest | jq -c '[.count_total, .manifest_hash]'" "a rovnako B a C, pred aj po opakovanej sync"
before=$(for n in a b c; do jq -c '[.count_total, .manifest_hash]' < <(curl -s "$(url $n)/api/manifest"); done)
inbox_before=$(psql_on b "SELECT count(*) FROM inbox")/$(psql_on c "SELECT count(*) FROM inbox")
reset_ts=$(psql_on a "SELECT clock_timestamp()")
reset_n=$(psql_on a "WITH u AS (UPDATE outbox_delivery SET delivered_at = NULL WHERE op_id IN ($OPS) RETURNING 1) SELECT count(*) FROM u")
say "v outboxe A zrušené potvrdenie u $reset_n doručení (operácie z tohto behu: T0, T1, T2)"
check "potvrdenia boli zrušené (outbox A má čo poslať znova)" [ "${reset_n:-0}" -gt 0 ]
for round in 1 2; do
  for n in a b c; do
    sync_on "$n"
    if [[ $CODE == 200 ]]; then
      pass "kolo $round, uzol $(up "$n"): sync HTTP 200 (poslané $(jq '[.results[].sent] | add' <<<"$BODY"), potvrdené $(jq '[.results[].acked] | add' <<<"$BODY"))"
    else
      fail "kolo $round, uzol $(up "$n"): sync HTTP $CODE"
    fi
  done
done
# Znova doručené mohol byť aj worker (beží každé 2 s), preto dôkaz berieme z databázy: delivered_at je novší než reset.
redelivered=$(psql_on a "SELECT count(*) FROM outbox_delivery WHERE delivered_at > '$reset_ts' AND op_id IN ($OPS)")
check "A poslal operácie znova a peeri ich potvrdili ($redelivered z $reset_n)" [ "$redelivered" = "$reset_n" ]
check "outbox A je znova prázdny" wait_for 20 outbox_empty
inbox_after=$(psql_on b "SELECT count(*) FROM inbox")/$(psql_on c "SELECT count(*) FROM inbox")
check "inbox B/C sa nezväčšil (duplicity ignorované): $inbox_before -> $inbox_after" [ "$inbox_before" = "$inbox_after" ]
after=$(for n in a b c; do jq -c '[.count_total, .manifest_hash]' < <(curl -s "$(url $n)/api/manifest"); done)
check "počty záznamov a hashe sa nezmenili" [ "$before" = "$after" ]
for n in a b c; do
  check "uzol $(up "$n"): každé ID je v manifeste práve raz" ids_unique "$n"
done
check "zmazaný $T0 sa opakovaným doručením neobnovil" deleted_on b "$T0"
end_step

# ================================================================ KROK 9
step 9 "Porovnanie manifestov, počtov, ID, verzií a kontrolných súčtov" \
     "Manifest = zoznam (ID, pôvod, verzia, tombstone, checksum) + manifest_hash. Zhodné uzly majú zhodný hash."
show_manifests() {
  local n total
  cmd "curl $(url a)/api/manifest" "a rovnako B ($(url b)) a C ($(url c)); z nich je tabuľka nižšie"
  for n in a b c; do curl -s -m 10 "$(url $n)/api/manifest" > "$TMPD/man_$n.json"; done
  echo
  printf "   %-6s %8s %8s %9s   %s\n" uzol spolu aktívne zmazané manifest_hash
  for n in a b c; do
    jq -r '[.node, .count_total, .count_active, .count_deleted, .manifest_hash[0:12]] | @tsv' "$TMPD/man_$n.json" |
      awk -F'\t' '{printf "   %-6s %8s %8s %9s   %s\n", $1, $2, $3, $4, $5}'
  done
  echo
  # Matica záznamov: verzia na každom uzle (- = chýba, T = tombstone) a či sú checksumy zhodné.
  # Pri veľkom počte záznamov sa vypíšu len záznamy tohto behu.
  { printf 'ID\tpôvod\tA\tB\tC\tchecksum\n'
    jq -nr --slurpfile a "$TMPD/man_a.json" --slurpfile b "$TMPD/man_b.json" --slurpfile c "$TMPD/man_c.json" \
          --arg demo "$T0 $T1 $T2 $T3" '
      def idx(m): m.items | map({key: .id, value: .}) | from_entries;
      def cell(i): if i == null then "-" else "v\(i.version)" + (if i.deleted then " T" else "" end) end;
      (idx($a[0])) as $A | (idx($b[0])) as $B | (idx($c[0])) as $C |
      ([$A, $B, $C] | map(keys) | add | unique) as $all |
      (if ($all | length) > 20 then ($demo | split(" ")) else $all end)[] | . as $id |
      [$A[$id], $B[$id], $C[$id]] as $x |
      ($x | map(select(. != null) | .checksum) | unique | length) as $sums |
      [$id, ($x | map(select(. != null))[0].origin_node), cell($x[0]), cell($x[1]), cell($x[2]),
       (if $sums == 1 then "zhodný" else "RÔZNY" end)] | @tsv'
  } | awk -F'\t' '{printf "   %-38s %-6s %-6s %-6s %-6s %s\n", $1, $2, $3, $4, $5, $6}'
  total=$(jq .count_total "$TMPD/man_a.json")
  if (( total > 20 )); then note "(zobrazené len záznamy tohto behu; všetkých $total záznamov je zahrnutých v hashi)"; fi
}
show_manifests
ha=$(jq -r .manifest_hash "$TMPD/man_a.json"); hb=$(jq -r .manifest_hash "$TMPD/man_b.json"); hc=$(jq -r .manifest_hash "$TMPD/man_c.json")
check "manifest_hash A = B = C (${ha:0:12})" [ "$ha" = "$hb" -a "$ha" = "$hc" ]
for n in a b c; do
  check "uzol $(up "$n"): prepočítané checksumy zodpovedajú uloženým (checksum_errors je prázdne)" no_checksum_errors "$n"
done
end_step
HASH_BEFORE=$ha

# ================================================================ KROK 10
step 10 "Reštart uzla B a zachovanie údajov" \
     "Reštartujeme kontajnery api, db a worker uzla B. Dáta ležia vo volume, takže po štarte musí byť hash rovnaký."
check "reštart uzla B prebehol" restart_b db api worker
check "B je po reštarte znova zdravý" wait_for 120 healthy b
cmd "curl $(url b)/api/manifest | jq -r .manifest_hash"
hb2=$(hash_of b)
say "hash B pred reštartom ${HASH_BEFORE:0:12}, po reštarte ${hb2:0:12}"
check "manifest_hash B sa po reštarte nezmenil" [ "$hb2" = "$HASH_BEFORE" ]
check "záznam $T3 vytvorený počas výpadku na B stále existuje" has_ticket b "$T3" 1
check "A, B aj C majú stále rovnaký hash" wait_for 30 all_equal
end_step

# ================================================================ DOPLNOK (--recovery)
# Mimo 10 povinných krokov: ukážka obnovy kontajnera po páde (restart politika Dockeru / Swarmu).
# Poznámka: `docker kill` Compose NEOBNOVÍ (politika unless-stopped považuje ručné zabitie za zastavenie),
# preto v Compose ukončíme hlavný proces (PID 1) zvnútra kontajnera; Swarm nahradí úlohu v oboch prípadoch.
container_stamp() { # api|worker -> identifikátor aktuálnej inštancie kontajnera (zmení sa pri obnove)
  if [[ $MODE == vm ]]; then limactl shell dsd-b -- sudo docker ps -q -f "name=dsd_node-b-$1" </dev/null | head -1
  else docker inspect -f '{{.State.StartedAt}}' "$(docker compose ps -q "node-b-$1")" 2>/dev/null; fi
}
kill_container() { # api|worker
  if [[ $MODE == vm ]]; then
    local id; id=$(container_stamp "$1")
    cmd "limactl shell dsd-b -- sudo docker kill $id" "Swarm úlohu nahradí novou"
    limactl shell dsd-b -- sudo docker kill "$id" </dev/null >/dev/null
  else
    cmd "docker compose exec -T node-b-$1 python -c 'import os,signal; os.kill(1, signal.SIGTERM)'" "pád hlavného procesu; restart: unless-stopped ho obnoví"
    # Pri workeri (init: true) tini skončí hneď a Docker zruší aj tento exec -> kód 137/143 = proces zabitý spolu s kontajnerom.
    local rc=0
    docker compose exec -T "node-b-$1" python -c 'import os,signal; os.kill(1, signal.SIGTERM)' || rc=$?
    [[ $rc == 0 || $rc == 137 || $rc == 143 ]]
  fi
}
replaced() { local now; now=$(container_stamp "$1"); [[ -n $now && $now != "$2" ]]; }  # api|worker predošlý-identifikátor
if [[ $RECOVERY == 1 ]]; then
  STEP_FAILS=0
  echo; echo "${BOLD}━━ Doplnok – obnova kontajnera (mimo 10 povinných krokov)${RESET}"
  note "zabijeme proces api a worker uzla B; kontajner sa musí sám obnoviť a dáta ostať rovnaké"
  for role in api worker; do
    stamp=$(container_stamp "$role")
    check "node-b-$role: proces zabitý" kill_container "$role"
    check "node-b-$role: kontajner sa sám obnovil" wait_for 90 replaced "$role" "$stamp"
  done
  check "B je po obnove znova zdravý" wait_for 120 healthy b
  check "A, B aj C majú stále rovnaký hash" wait_for 60 all_equal
  end_step
fi

# ================================================================ DOPLNOK (--resync)
# Mimo 10 povinných krokov: uzol B príde o celú databázu (aj volume) a musí sa doplniť sám.
# Push cez outbox to nezvládne (A a C už všetko doručili), preto zabezpečí anti-entropy: worker B porovná
# manifesty s peermi a stiahne chýbajúce záznamy cez /internal/records.
wipe_b_db() { # zmaže databázu uzla B vrátane volume a znova ju vytvorí prázdnu
  if [[ $MODE == vm ]]; then
    cmd "limactl shell dsd-a -- sudo docker service scale dsd_node-b-db=0"
    cmd "limactl shell dsd-b -- sudo docker volume rm dsd_db_b" "predtým odstráni zastavené kontajnery starých úloh"
    cmd "limactl shell dsd-a -- sudo docker service scale dsd_node-b-db=1"
    limactl shell dsd-a -- sudo docker service scale --detach=false dsd_node-b-db=0 </dev/null >/dev/null 2>&1 || return 1
    # Swarm si necháva zastavené kontajnery starších úloh (história úloh) a tie volume stále „používajú“.
    limactl shell dsd-b -- sudo sh -c 'docker ps -aq --filter label=com.docker.swarm.service.name=dsd_node-b-db | xargs -r docker rm -f' </dev/null >/dev/null 2>&1 || return 1
    limactl shell dsd-b -- sudo docker volume rm dsd_db_b </dev/null >/dev/null 2>&1 || return 1
    limactl shell dsd-a -- sudo docker service scale --detach=false dsd_node-b-db=1 </dev/null >/dev/null 2>&1 || return 1
  else
    local project
    project=$(docker compose config --format json | jq -r .name) || return 1
    cmd "docker compose rm -sf node-b-db && docker volume rm ${project}_db_b && docker compose up -d --no-deps node-b-db"
    docker compose rm -sf node-b-db >/dev/null 2>&1 || return 1
    docker volume rm "${project}_db_b" >/dev/null 2>&1 || return 1
    docker compose up -d --no-deps node-b-db >/dev/null 2>&1 || return 1  # --no-deps: api a worker sa nevytvoria znova samy
  fi
}
b_db_up()    { [[ $(psql_on b "SELECT 1" 2>/dev/null) == 1 ]]; }
b_db_empty() { [[ -z $(psql_on b "SELECT to_regclass('public.tickets')" 2>/dev/null) ]]; }  # tabuľka ešte neexistuje (schému vytvoria api a worker)
same_count() { [[ $(curl -s -m 10 "$(url a)/api/manifest" | jq .count_total) == "$(curl -s -m 10 "$(url b)/api/manifest" | jq .count_total)" ]]; }
if [[ $RESYNC == 1 ]]; then
  STEP_FAILS=0
  echo; echo "${BOLD}━━ Doplnok – uzol B s úplne novou databázou (anti-entropy, mimo 10 povinných krokov)${RESET}"
  note "zmažeme databázu a volume uzla B, reštartujeme jeho api a worker (vytvoria schému) a čakáme, kým sa B doplní z A a C"
  total_before=$(curl -s -m 10 "$(url a)/api/manifest" | jq .count_total)
  say "záznamov v manifeste A pred zmazaním: $total_before"
  check "databáza uzla B zmazaná (vrátane volume) a znova vytvorená" wipe_b_db
  check "databáza uzla B beží" wait_for 60 b_db_up
  check "databáza uzla B je prázdna (tabuľka tickets neexistuje)" b_db_empty
  check "api a worker uzla B reštartované (vytvoria schému)" restart_b api worker
  check "B je znova zdravý" wait_for 120 healthy b
  t0=$SECONDS
  check "manifest_hash A = B = C (B sa doplnil sám)" wait_for 90 all_equal
  note "zhoda po ~$((SECONDS - t0)) s od zdravého B"
  check "B má rovnaký počet záznamov ako A ($(curl -s -m 10 "$(url b)/api/manifest" | jq .count_total) z $total_before)" same_count
  check "uzol B: prepočítané checksumy zodpovedajú uloženým (checksum_errors je prázdne)" no_checksum_errors b
  if [[ $MODE == compose ]]; then
    note "log workera B: $(docker compose logs node-b-worker 2>/dev/null | grep '"anti_entropy"' | grep -v '"pulled": 0' | tail -2 | cut -d'|' -f2- | tr -s ' ' | paste -sd' ' -)"
  fi
  end_step
fi

# ---------------------------------------------------------------- záver
echo
if [[ $FAILS == 0 ]]; then
  echo "${GREEN}${BOLD}VÝSLEDOK: všetkých 10 krokov PASS${RESET}"; exit 0
else
  echo "${RED}${BOLD}VÝSLEDOK: FAIL ($FAILS zlyhaných kontrol)${RESET}"; exit 1
fi
