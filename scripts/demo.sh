#!/usr/bin/env bash
# Scenár obhajoby ("jednotný test") – 10 krokov v poradí zo zadania, každý končí PASS alebo FAIL.
#
#   scripts/demo.sh            lokálne (Docker Compose): uzly A/B/C na portoch 8001–8003
#   scripts/demo.sh --vm       3 virtuálne stroje (Docker Swarm): porty 18001–18003
#   scripts/demo.sh --pause    počká na Enter pred každým krokom (na obhajobu); dá sa spojiť s --vm
#
# Požiadavky: bash, curl, jq, docker (a limactl pre --vm). Skript NEMAŽE dáta (žiadne `down -v`).
# Exit kód: 0 = všetko PASS, 1 = aspoň jeden FAIL.
set -uo pipefail
cd "$(dirname "$0")/.."

MODE=compose; PAUSE=0
for arg in "$@"; do
  case "$arg" in
    --vm) MODE=vm ;;
    --pause) PAUSE=1 ;;
    -h|--help) sed -n 2,9p "$0"; exit 0 ;;
    *) echo "Neznámy prepínač: $arg (použi --vm, --pause)" >&2; exit 2 ;;
  esac
done
command -v jq >/dev/null || { echo "Chýba jq (brew install jq)" >&2; exit 2; }

# ---------------------------------------------------------------- nastavenie podľa režimu
if [[ $MODE == vm ]]; then
  PORT_BASE=18000; DOZZLE=19999
  CUT=(deploy/partition-vm.sh cut b);  HEAL=(deploy/partition-vm.sh heal b)
else
  PORT_BASE=8000; DOZZLE=9999
  CUT=(scripts/partition.sh cut b);    HEAL=(scripts/partition.sh heal b)
fi
# Port uzla: A = základ+1, B = základ+2, C = základ+3
url() { case "$1" in a) echo "http://localhost:$((PORT_BASE + 1))";; b) echo "http://localhost:$((PORT_BASE + 2))";; c) echo "http://localhost:$((PORT_BASE + 3))";; esac; }

# Reštart uzla B (kontajnery api, db a worker); db sa reštartuje spolu s volume, dáta musia prežiť.
restart_node_b() {
  if [[ $MODE == vm ]]; then
    for svc in dsd_node-b-db dsd_node-b-api dsd_node-b-worker; do
      limactl shell dsd-a -- sudo docker service update --force --detach=false "$svc" </dev/null >/dev/null 2>&1 || return 1
    done
  else
    docker compose restart node-b-api node-b-db node-b-worker >/dev/null 2>&1
  fi
}

# ---------------------------------------------------------------- farby a výpisy
if [[ -t 1 || -n ${FORCE_COLOR:-} ]]; then
  GREEN=$'\033[32m'; RED=$'\033[31m'; BOLD=$'\033[1m'; DIM=$'\033[2m'; RESET=$'\033[0m'
else
  GREEN=''; RED=''; BOLD=''; DIM=''; RESET=''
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
  [[ -n ${3:-} ]] && args+=(-H 'Content-Type: application/json' -d "$3")
  CODE=$(curl "${args[@]}" "$2" 2>/dev/null) || CODE=000
  BODY=$(cat "$TMPD/body")
}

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
create()     { http POST "$(url "$1")/api/tickets" "$2"; jq -r .id <<<"$BODY"; }                   # create uzol JSON -> id
has_ticket() { http GET "$(url "$1")/api/tickets/$2"; [[ $CODE == 200 && $(jq -r .version <<<"$BODY") == "$3" ]]; }  # uzol id verzia
lacks_ticket() { http GET "$(url "$1")/api/tickets/$2"; [[ $CODE == 404 ]]; }                              # uzol id: záznam tam (ešte) nie je
outbox_empty() { [[ $(pending_on a) == 0 && $(pending_on b) == 0 && $(pending_on c) == 0 ]]; }
ids_unique()   { curl -s -m 10 "$(url "$1")/api/manifest" | jq -e '[.items[].id] | length == (unique | length)' >/dev/null; }
pending_on() { curl -s -m 5 "$(url "$1")/api/status?quick=true" | jq '[.peers[].pending] | add'; }

# sync_on UZOL -> POST /api/sync; 409 ("už beží") nie je chyba, po 1 s sa opakuje. Nastaví CODE a BODY.
sync_on() {
  local i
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
  note "docker compose up -d"
  docker compose up -d >/dev/null 2>&1 || fail "docker compose up -d zlyhal"
else
  note "VM: stack je už nasadený (deploy/deploy.sh), čakám len na /health"
fi
for n in a b c; do
  check "uzol $(up "$n") je zdravý ($(url $n)/health)" wait_for 120 healthy "$n"
done
say "UI: A $(url a)   B $(url b)   C $(url c)   stavový panel: $(url a)/status   logy (Dozzle): http://localhost:$DOZZLE"
end_step

# ================================================================ KROK 2
step 2 "Vytvorenie záznamu na A a overenie replikácie na B a C" \
     "Zápis ide len do lokálnej DB uzla A + outboxu; worker ho do ~2 s doručí ostatným."
T1=$(create a '{"title":"Demo: nefunguje tlačiareň","priority":"vysoka","assignee":"Ján"}')
say "vytvorené na A, ID $T1"
if [[ -z $T1 || $T1 == null ]]; then fail "záznam sa nepodarilo vytvoriť na A"; fi
t0=$SECONDS
check "záznam je na B (verzia 1)" wait_for 20 has_ticket b "$T1" 1
check "záznam je na C (verzia 1)" wait_for 20 has_ticket c "$T1" 1
note "replikácia trvala ~$((SECONDS - t0)) s"
end_step

# ================================================================ KROK 3
step 3 "Odpojenie uzla B od siete" \
     "Odpojíme B od medziuzlovej siete. Jeho UI a databáza ostávajú, uzol len nevidí A a C."
"${CUT[@]}" </dev/null >/dev/null 2>&1; CUT_ACTIVE=1
check "B stále odpovedá lokálne (/health)" healthy b
peer_b_online() { [[ $(curl -s -m 5 "$(url a)/api/status" | jq -r '.peers.B.online') == false ]]; }
check "A vidí uzol B ako offline" wait_for 15 peer_b_online
end_step

# ================================================================ KROK 4
step 4 "Rozdielne údaje na A aj B počas výpadku" \
     "A: nový záznam + úprava existujúceho (v2). B: vlastný nový záznam. Každý uzol pracuje len s lokálnou DB."
T2=$(create a '{"title":"Demo: nová požiadavka z A","priority":"stredna"}')
http PUT "$(url a)/api/tickets/$T1" '{"status":"riesi_sa"}'
update_code=$CODE; update_ver=$(jq -r .version <<<"$BODY")
check "A: úprava záznamu $T1 -> verzia 2 (HTTP $update_code)" [ "$update_code" = 200 -a "$update_ver" = 2 ]
T3=$(create b '{"title":"Demo: nová požiadavka z B (počas výpadku)","priority":"nizka"}')
say "A vytvoril $T2, B vytvoril $T3"
check "B ukladá lokálne: vidí svoj záznam" has_ticket b "$T3" 1
check "A zatiaľ nevidí záznam z B (nie je spojenie)" lacks_ticket a "$T3"
check "B zatiaľ nevidí nový záznam z A" lacks_ticket b "$T2"
say "čakajúce operácie v outboxe – A: $(pending_on a), B: $(pending_on b)"
check "B má v outboxe čakajúce operácie" [ "$(pending_on b)" -gt 0 ]
end_step

# ================================================================ KROK 5
step 5 "Synchronizácia počas výpadku musí bezpečne zlyhať" \
     "POST /api/sync na B (a na A) musí vrátiť 503; operácie ostávajú v outboxe a nič sa nestratí."
sync_on b
say "B: POST /api/sync -> HTTP $CODE: $(jq -r '.detail // empty' <<<"$BODY")"
check "B vrátil 503" [ "$CODE" = 503 ]
sync_on a
say "A: POST /api/sync -> HTTP $CODE: $(jq -r '.detail // empty' <<<"$BODY")"
check "A vrátil 503 (B je nedostupný)" [ "$CODE" = 503 ]
check "operácie ostali v outboxe B (nestratili sa)" [ "$(pending_on b)" -gt 0 ]
check "B stále drží svoj záznam" has_ticket b "$T3" 1
end_step

# ================================================================ KROK 6
step 6 "Obnovenie spojenia" "Pripojíme B naspäť k medziuzlovej sieti."
"${HEAL[@]}" </dev/null >/dev/null 2>&1; CUT_ACTIVE=0
check "B je znova zdravý" wait_for 30 healthy b
end_step

# ================================================================ KROK 7
step 7 "Doplnenie všetkých chýbajúcich operácií" \
     "Worker po obnovení sám doručí čakajúce operácie (opakuje s oneskorením max. 10 s). Čakáme na zhodu manifestov."
t0=$SECONDS
check "manifest_hash je rovnaký na A, B aj C" wait_for 90 all_equal
note "zhoda po ~$((SECONDS - t0)) s"
check "B má záznam $T2 z A (v1)"  has_ticket b "$T2" 1
check "B má upravený $T1 (v2)"    has_ticket b "$T1" 2
check "A má záznam $T3 z B (v1)"  has_ticket a "$T3" 1
check "C má záznam $T3 z B (v1)"  has_ticket c "$T3" 1
check "C má upravený $T1 (v2)"    has_ticket c "$T1" 2
check "outbox všetkých uzlov je prázdny (všetko potvrdené)" wait_for 20 outbox_empty
end_step

# ================================================================ KROK 8
step 8 "Opakovaná synchronizácia – žiadne duplicity" \
     "Dvakrát spustíme POST /api/sync na každom uzle. Idempotencia (inbox podľa op_id) zabráni duplicitám."
before=$(for n in a b c; do jq -c '[.count_total, .manifest_hash]' < <(curl -s "$(url $n)/api/manifest"); done)
for round in 1 2; do
  for n in a b c; do
    sync_on "$n"
    if [[ $CODE == 200 ]]; then
      pass "kolo $round, uzol $(up "$n"): sync HTTP 200 (nové doručené operácie: $(jq '[.results[].acked] | add' <<<"$BODY"))"
    else
      fail "kolo $round, uzol $(up "$n"): sync HTTP $CODE"
    fi
  done
done
after=$(for n in a b c; do jq -c '[.count_total, .manifest_hash]' < <(curl -s "$(url $n)/api/manifest"); done)
check "počty záznamov a hashe sa nezmenili" [ "$before" = "$after" ]
for n in a b c; do
  check "uzol $(up "$n"): každé ID je v manifeste práve raz" ids_unique "$n"
done
end_step

# ================================================================ KROK 9
step 9 "Porovnanie manifestov, počtov, ID, verzií a kontrolných súčtov" \
     "Manifest = zoznam (ID, pôvod, verzia, tombstone, checksum) + manifest_hash. Zhodné uzly majú zhodný hash."
show_manifests() {
  local n total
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
          --arg demo "$T1 $T2 $T3" '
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
end_step
HASH_BEFORE=$ha

# ================================================================ KROK 10
step 10 "Reštart uzla B a zachovanie údajov" \
     "Reštartujeme kontajnery api, db a worker uzla B. Dáta ležia vo volume, takže po štarte musí byť hash rovnaký."
note "reštart: $([[ $MODE == vm ]] && echo 'docker service update --force dsd_node-b-{db,api,worker}' || echo 'docker compose restart node-b-api node-b-db node-b-worker')"
check "reštart uzla B prebehol" restart_node_b
check "B je po reštarte znova zdravý" wait_for 120 healthy b
hb2=$(hash_of b)
say "hash B pred reštartom ${HASH_BEFORE:0:12}, po reštarte ${hb2:0:12}"
check "manifest_hash B sa po reštarte nezmenil" [ "$hb2" = "$HASH_BEFORE" ]
check "záznam $T3 vytvorený počas výpadku na B stále existuje" has_ticket b "$T3" 1
check "A, B aj C majú stále rovnaký hash" wait_for 30 all_equal
end_step

# ---------------------------------------------------------------- záver
echo
if [[ $FAILS == 0 ]]; then
  echo "${GREEN}${BOLD}VÝSLEDOK: všetkých 10 krokov PASS${RESET}"; exit 0
else
  echo "${RED}${BOLD}VÝSLEDOK: FAIL ($FAILS zlyhaných kontrol)${RESET}"; exit 1
fi
