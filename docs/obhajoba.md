# Ťahák na obhajobu

Projekt: distribuovaná evidencia servisných požiadaviek, variant 2 (kontajnerizovaný distribuovaný IS).
Podrobnosti a mapovanie na bodovanie: [README.md](../README.md).

## Elevator pitch (30 sekúnd)

Máme tri rovnocenné uzly A, B, C. Každý beží z toho istého Docker obrazu a líši sa len `NODE_ID`; má vlastný kontajner
aplikácie, vlastný worker a vlastnú PostgreSQL databázu na vlastnom volume. Každá zmena sa najprv uloží lokálne spolu
s operáciou v *outboxe* (jedna transakcia) a worker ju potom posiela ostatným uzlom, kým ju nepotvrdia. Príjemca si
pamätá spracované operácie v *inboxe*, takže opakované doručenie neurobí duplicitu. Keď sa uzol odpojí, pracuje ďalej
a po pripojení sa všetko samo dorovná. Zhodu overujeme manifestom a jeho hashom. Beží na jednom počítači (Compose)
aj na troch VM (Swarm s overlay sieťou).

## Kto čo prezentuje

| | Témy |
|---|---|
| **Študent 1** | architektúra, dátový model (tickets, outbox, inbox), replikácia (outbox, inbox, verzie, tombstone, pravidlo vlastníka), integrita (checksum, manifest). Kroky 2, 4, 7, 8, 9 |
| **Študent 2** | kontajnery (Dockerfile, Compose), siete, volumes, healthchecks, nasadenie na 3 VM (Swarm, overlay), logy (Dozzle), spúšťanie dema. Kroky 1, 3, 5, 6, 10 |

Odpovede na otázky: kto je na rade podľa témy, druhý dopĺňa.

## Pred obhajobou (5 minút)

```bash
docker compose up -d --build          # lokálne; na VM: deploy/deploy.sh
docker compose ps                     # všetko (healthy)
scripts/demo.sh                       # skúška nasucho; na VM: scripts/demo.sh --vm
```

Otvorené okná: `http://localhost:8001/status` (panel), `http://localhost:9999` (logy), terminál s `scripts/demo.sh --pause`.
**Mac na nabíjačke a v termináli `caffeinate -dimsu &`** (inak po 10 min zaspí a VM sa zastavia). Pred behom pre istotu
`deploy/partition-vm.sh heal b` (idempotentné). VM počas dema nevypínať. V pauze pred krokom 10 nič nevytvárať
(krok 10 porovnáva hash pred a po reštarte). `deploy.sh` na obhajobe nespúšťať (build potrebuje internet).
Na VM porty 18001/18002/18003 a Dozzle 19999. Dáta zo skúšky nevadia, skript ich nemaže.

## Scenár (`scripts/demo.sh --pause`, v Enter-och medzi krokmi)

Skript pri každej akcii vypíše modrý riadok `$ …` s príkazom, ktorý práve posiela (curl na API, docker, psql). Keď sa vyučujúci spýta, čo sa deje, prečítaj ho; dá sa skopírovať a pustiť ručne.

**Krok 1 – Spustenie uzlov A, B, C** (Študent 2)
Povieme: „Tri uzly z jedného obrazu, líšia sa len `NODE_ID` a `PEERS`. Každý má api, worker a databázu s vlastným volume;
všetko má healthcheck, preto `docker compose ps` ukazuje healthy.“ Ukážeme `/status`: tri uzly online.

**Krok 2 – Záznam na A sa objaví na B a C** (Študent 1)
Povieme: „Zápis na A je jedna transakcia: záznam, operácia v outboxe a riadky doručenia pre B a C. Worker ju do dvoch
sekúnd pošle; B a C ju overia checksumom a uložia.“ Skript vytvorí dva záznamy: T1 (upravíme ho) a T0 (zmažeme ho
v kroku 4). Prípadne vytvoríme záznam aj cez UI.

**Krok 3 – Odpojenie B** (Študent 2)
Povieme: „Odpojili sme kontajnery uzla B od medziuzlovej siete. UI a databáza B bežia ďalej, len nevidí A ani C; panel
na A ukazuje B ako offline.“ (Na VM zahadzujeme overlay prevádzku firewallom.)

**Krok 4 – Rozdielne údaje na A a B počas výpadku** (Študent 1)
Povieme: „A vytvoril nový záznam, upravil T1 (verzia 2) a zmazal T0 (tombstone, verzia 2). B si vytvoril vlastný záznam
a keď sa pokúsil upraviť T1 od A, dostal 403: meniť smie len vlastník. Každý uzol pracuje len s lokálnou databázou,
preto výpadok nevadí. Operácie čakajú v outboxe.“

**Krok 5 – Synchronizácia počas výpadku zlyhá** (Študent 2)
Povieme: „Manuálna sync vráti 503, lebo peer nie je dostupný. Zlyhanie je bezpečné: operácia sa nemaže, len sa zvýši
počet pokusov a uloží dôvod; v paneli ju vidno ako čakajúcu. Vráti 503 aj keď pre nedostupný uzol nič nečaká.
Počas výpadku skript reštartuje databázu a worker uzla B: outbox je v databáze na volume, takže počet čakajúcich
operácií je pred reštartom aj po ňom rovnaký a API sa po reštarte DB samo znova pripojí (pool zahadzuje pokazené spojenia).“

**Krok 6 – Obnovenie spojenia** (Študent 2)
Povieme: „Pripojíme B naspäť. Nič iné nerobíme, žiadne ručné spúšťanie.“

**Krok 7 – Doplnenie chýbajúcich operácií** (Študent 1)
Povieme: „Worker na A a B sám pošle všetko, čo čakalo. Hash manifestu je teraz na všetkých troch rovnaký, outboxy sú
prázdne. Zmazaný T0 vracia na všetkých uzloch 404, ale v manifeste je ako tombstone (`deleted: true`, verzia 2).“

**Krok 8 – Opakovaná sync, žiadne duplicity** (Študent 1)
Povieme: „Outboxy boli prázdne, tak sme najprv simulovali stratenú potvrdenku: v outboxe A sme zrušili `delivered_at` u
operácií z tohto behu. Sync ich poslal B a C znova, tie ich podľa `op_id` v inboxe len potvrdili (inbox sa nezväčšil).
Počty aj hash sa nezmenili, zmazaný T0 ostal zmazaný a každé ID je v manifeste práve raz.“ (Operácie mohol znova poslať aj
worker; skript preto dôkaz berie z databázy: `delivered_at` je novší než čas resetu.) Ak sa spýtajú, či je to len simulácia:
skutočné dvojité doručenie tej istej dávky overuje test `pytest tests -k test_replay_same_batch_is_idempotent`.

**Krok 9 – Porovnanie manifestov** (Študent 1)
Povieme: „Tabuľka ukazuje pre každý uzol počty, `manifest_hash`, ID a verzie. Hashe sú rovnaké, takže zhoduje aj každý
záznam, jeho verzia a checksum. Checksum v manifeste sa prepočítava z polí záznamu, preto `checksum_errors` je prázdne.“

**Krok 10 – Reštart uzla** (Študent 2)
Povieme: „Reštartujeme api, worker aj databázu uzla B. Dáta ležia vo volume, po štarte je hash rovnaký a záznam
vytvorený počas výpadku tam je.“ (Na VM: `docker service update --force`.)
Ak sa spýtajú, či dáta prežijú aj **nový** kontajner (nielen reštart toho istého): `docker compose up -d --force-recreate node-b-db node-b-api node-b-worker` a potom porovnať `manifest_hash` na `/status`.
Ak sa spýtajú na **stratu celej databázy uzla**: ukážeme doplnok `scripts/demo.sh --resync` (lokálne alebo s `--vm`; najprv prebehne všetkých 10 krokov, ~2–3 min, alebo ukážeme uložený výstup `docs/dokumentacia/demo-vm-vystup.txt`). Zmaže DB uzla B aj s volume, B sa spustí prázdny a worker ho cez anti-entropy (porovnanie manifestov, `POST /internal/records`) sám doplní; v logu workera B je `{"event": "anti_entropy", "peer": "A", "pulled": N}`.

**Obnova kontajnera po páde** (voliteľne, mimo 10 krokov: `scripts/demo.sh --recovery`)
Ukážeme: `docker compose exec node-b-api python -c "import os,signal; os.kill(1, signal.SIGTERM)"` a potom
`docker compose ps`: kontajner sa sám obnovil (`restart: unless-stopped`). Pozor, `docker kill` v Compose kontajner
**neobnoví**, lebo politika `unless-stopped` ho berie ako ručné zastavenie. Na VM `docker kill` stačí, úlohu nahradí Swarm.

## Dôkaz, že uzly bežia na 3 VM (nie v kontajneroch na jednom stroji)

Postupne od najjednoduchšieho po najpresvedčivejší:

1. **3 samostatné virtuálne stroje** (vlastné CPU, RAM, disk, virtualizácia Apple `vz`):
   ```bash
   limactl list
   ```
2. **Každá VM je iný počítač** – iný hostname, vlastné Linux jadro a IP adresa (Mac je Darwin):
   ```bash
   for n in a b c; do limactl shell dsd-$n -- bash -c 'echo "$(hostname) | $(uname -sr) | $(hostname -I | cut -d" " -f1)"'; done
   ```
   → `lima-dsd-a | Linux … | 192.168.104.1`, `lima-dsd-b … .3`, `lima-dsd-c … .4`
3. **Swarm má 3 Docker hostiteľov** a každý uzol aplikácie beží na inom z nich (stĺpec NODE):
   ```bash
   limactl shell dsd-a -- sudo docker node ls
   limactl shell dsd-a -- sudo docker stack ps dsd --filter desired-state=running --format 'table {{.Name}}\t{{.Node}}'
   ```
   (to isté automaticky vypíše `scripts/demo.sh --vm` v kroku 1)
4. **Na VM B sú len kontajnery uzla B** (+ Dozzle):
   ```bash
   limactl shell dsd-b -- sudo docker ps --format '{{.Names}}'
   ```
5. **Overlay sieť spája 3 rôzne IP adresy** (VXLAN tunel medzi VM):
   ```bash
   limactl shell dsd-a -- sudo docker network inspect dsd_cluster --verbose --format '{{range .Peers}}{{.Name}} {{.IP}}{{"\n"}}{{end}}'
   ```
6. **Najpresvedčivejšie – vypnúť celý počítač B:** `limactl stop dsd-b`. A a C bežia ďalej, panel
   http://localhost:18001/status ukáže B offline, `docker node ls` ukáže `lima-dsd-b Down`.
   Po `limactl start dsd-b` sa B sám vráti a dorovná (asi do minúty). Nikdy nevypínaj `dsd-a` (jediný Swarm manager).

## 15 pravdepodobných otázok

**1. Prečo outbox?**
Zmena dát a operácia na odoslanie sa musia uložiť naraz. Keby sme posielali priamo, pri výpadku by sa zmena uložila a
operácia stratila (alebo naopak). Outbox je v tej istej transakcii, takže buď existuje oboje, alebo nič, a prežije aj
reštart, lebo je v databáze na volume.

**2. Prečo inbox?**
Odosielateľ môže tú istú operáciu poslať viackrát (chýbalo potvrdenie). Inbox si pamätá `op_id` spracovaných operácií,
takže druhé doručenie sa len potvrdí a nič sa nezmení. Je to idempotencia.

**3. At-least-once vs. exactly-once?**
Sieť nevie zaručiť, že správa príde práve raz. My zaručujeme *aspoň raz* (opakujeme do potvrdenia) a „práve raz“
dosahujeme účinkom: duplicitné doručenie inbox ignoruje.

**4. Prečo nevznikajú konflikty?**
Záznam smie meniť a mazať len uzol, kde vznikol (`origin_node`); inde vráti 403. Každý záznam má teda jediného
„pisateľa“ a jeho verzie idú jedna za druhou. Vytvárať môže ktokoľvek, a ID sú UUID, takže sa nezrazia.

**5. Čo pri súbežnej úprave?**
Dve úpravy toho istého záznamu môžu prísť len na uzol vlastníka a tam ich serializuje zámok riadku (`SELECT … FOR UPDATE`):
každá zvýši verziu o 1, vyhrá posledná. Z iného uzla úprava nie je možná (403). Nie je to riešenie konfliktov, ale ich vylúčenie.

**6. Ako funguje tombstone?**
Mazanie nezmaže riadok, nastaví `deleted = true` a zvýši verziu. Táto zmena sa replikuje ako každá iná, takže zmazanie
dorazí aj na uzly, ktoré boli offline. Keby sme riadok vymazali, ostatné uzly by nevedeli, že sa mal zmazať.

**7. Prečo verzie?**
Operácie môžu prísť v nesprávnom poradí (v2 pred v1). Príjemca prijme len vyššiu verziu ako lokálnu; staršiu zapíše do
inboxu ako ignorovanú. Výsledok je rovnaký bez ohľadu na poradie doručenia.

**8. Čo ak worker spadne uprostred?**
Operácie sú v databáze, nie v pamäti workera. Potvrdenie doručenia sa zapíše hneď po odpovedi peera; ak worker spadne
pred zápisom, dávka sa pošle znova a inbox ju ignoruje. Kontajner sa sám reštartuje (`restart`), healthcheck sleduje
„heartbeat“ workera.

**9. Ako overíte integritu?**
Každý záznam má `checksum` (SHA-256 z kanonického JSON polí) a príjemca ho pred uložením prepočíta; nesedí = operáciu
odmietne (aj ak nesúhlasí pôvod: `source_node` musí byť `origin_node` záznamu a pôvod už uloženého záznamu sa nesmie meniť;
a `source_node` musí byť uzol, ktorý požiadavku podpísal). Uzol ďalej vie vypísať manifest (ID, verzia,
tombstone, checksum zoradené podľa ID) a z neho `manifest_hash`. Checksum v manifeste sa **prepočíta** z polí záznamu,
nie z uloženého stĺpca.
*Čo ak niekto zmení `title` priamo v databáze?* Uložený checksum už nesedí s prepočítaným, takže ID záznamu sa objaví
v `checksum_errors` (stavový panel ukáže počet červeno) a `manifest_hash` takého uzla sa líši od ostatných. Uzol sa tým
nevylieči (nevie, ktorá verzia je správna), ale poškodenie sa neprehliadne.
Rovnaký hash na všetkých uzloch znamená rovnaké dáta.

**10. Prečo vlastná DB pre každý uzol?**
Je to distribuovaný systém: uzol musí fungovať, keď nevidí ostatných, a nesmie mať spoločný bod zlyhania. Spoločná
databáza by bola jediným bodom zlyhania a nešlo by simulovať výpadok. Databáza je v internej sieti uzla, ostatné uzly
sa na ňu nedostanú; komunikujú len cez API.

**11. Čo je overlay sieť?**
Virtuálna sieť Docker Swarmu, ktorá spája kontajnery na viacerých hostiteľoch cez VXLAN tunel (UDP 4789), takže
`node-b-api` na jednej VM dosiahne `node-a-api` na druhej podľa názvu. Na jednom počítači stačí obyčajná bridge sieť.
Výpadok uzla na VM robíme zahodením UDP 4789.

**12. Čo robí healthcheck?**
Docker v intervale spúšťa príkaz v kontajneri: api volá `/health` (overí aj databázu), db `pg_isready`, worker kontroluje
čerstvosť heartbeat súboru. Stav je `healthy`/`unhealthy`; vďaka `depends_on: service_healthy` sa api nespustí pred databázou
a `restart` politika kontajner obnoví po páde.
*Reštartuje Compose aj `unhealthy` kontajner?* Nie, Compose reštartuje len spadnutý proces. Kontajner, ktorý beží, ale je
`unhealthy`, nahradí novým až Swarm (na 3 VM); preto je výpadok procesu v demo kroku `--recovery` riešený pádom (`kill`).

**13. Ako sa uzly navzájom overujú?**
Každá medziuzlová požiadavka (`/internal/replicate`, `/internal/records`) je podpísaná HMAC-SHA256 zdieľaným kľúčom `NODE_TOKEN` nad `X-Node-Id`, `X-Timestamp` a surovým telom. Príjemca podpis overí v konštantnom čase, odmietne požiadavku s časom mimo okna ±5 minút (`MAX_CLOCK_SKEW`, ochrana proti zopakovaniu) a neznámy alebo vlastný `X-Node-Id`. Samotný kľúč po sieti nejde, zmenené telo = 401.

**14. Čo keď uzol príde o celú databázu?**
Outbox doručí len operácie, ktoré ešte nečakajú na potvrdenie, takže prázdny uzol by bez ďalšieho mechanizmu dostal len nové zmeny. Preto máme **anti-entropy**: worker pri štarte a každých 15 s porovná `manifest_hash` s peermi a pri rozdiele stiahne záznamy, ktoré mu chýbajú alebo má staršie (platí checksum, nemenný pôvod existujúceho záznamu a vyššia verzia). Ukážka: `scripts/demo.sh --resync`.

**15. Monitoring?**
Stavový panel `/status`, `GET /api/status`, healthchecky, Dozzle (logy všetkých kontajnerov) a `GET /metrics` vo formáte Prometheus (počty záznamov, čakajúce operácie per peer, inbox, outbox, chyby checksumu).

## Ďalšie otázky (teória a „prečo nie X“)

**CAP – aký máte konzistenčný model?**
AP s eventual consistency. Pri rozdelení siete každý uzol číta a zapisuje do lokálnej DB (krok 4). Po obnove spojenia
outbox doručí operácie a anti-entropy dorovná zvyšok. Čítanie nemusí byť najnovšie (počas výpadku B vidí starú verziu T0).
Cenou za bezkonfliktnosť je, že cudzí záznam sa počas výpadku nedá meniť (403).

**Čo keď príde v2 skôr ako v1?**
Payload nesie celý stav záznamu, nie rozdiel. Príjemca zapíše v2 a neskoršiu v1 ignoruje (nižšia verzia). Záznam má jediného
pisateľa, takže stačí poradie v rámci záznamu; outbox navyše posiela podľa `seq`.

**Prečo nie last-write-wins podľa času?**
Poradie určuje verzia, nie hodiny; `updated_at` je len súčasť checksumu. Pri rozídených hodinách by LWW stratilo zápis.
Hodiny používame len v okne HMAC podpisu (±300 s).

**Split-brain?**
Vzniká pri zdieľanom zápise, ktorý nemáme: záznam mení len vlastník, takže obe strany rozdelenia nemôžu zapísať ten istý
záznam. Vytvárať môžu obe (UUID), po spojení sa stavy zlejú bez konfliktu.

**Je príjem atomický?**
Áno, zmena záznamu aj riadok v inboxe idú v jednej transakcii; súbežné dávky pre ten istý záznam serializuje advisory zámok.
Na strane odosielateľa sa záznam aj outbox potvrdia jedným commitom pred odpoveďou 201.

**Čo keď vlastník záznamu padne natrvalo?**
Záznamy ostanú čitateľné na ostatných uzloch, ale nikto ich nezmení, kým sa vlastník nevráti. Vedomý kompromis; prenos
vlastníctva (lease, konsenzus) nemáme.

**Čo keď padne manager Swarmu (`dsd-a`)?**
Máme jediného managera, je to jediný bod zlyhania *riadenia*. Kontajnery na b a c bežia ďalej a replikácia ide cez našu
aplikáciu, ale Swarm nenaplánuje nové úlohy ani nevymení spadnuté. Uzol A beží na `dsd-a`, padne s ním. V ostrej prevádzke
by boli manageri 3 (Raft kvórum 2 z 3). (Neskúšať naživo.)

**Prečo nie Kafka/RabbitMQ?**
Broker by bol ďalší centrálny bod zlyhania a vlastný klaster. Outbox v tej istej DB dáva atomicitu zmeny a odoslania bez 2PC;
idempotentný inbox a anti-entropy by sme potrebovali aj s brokerom.

**Prečo nie Raft, CRDT alebo multi-master DB?**
Raft dáva silnú konzistenciu za cenu odmietnutých zápisov v menšinovej časti siete – opak toho, čo zadanie chce (autonómna
práca pri výpadku). Jediný pisateľ dáva konvergenciu bez konsenzu. CRDT by riešilo súbežnú úpravu toho istého záznamu
(rozšírenie). Zdieľaná DB by bola spoločný bod zlyhania.

**Je HMAC odolný proti replay?**
Okno je ±5 minút; opakovanie v okne prejde, ale je neškodné vďaka idempotencii (inbox, verzie). Checksum je SHA-256 bez
kľúča – chráni pred poškodením, nie pred útočníkom. Uzol so zdieľaným kľúčom by mohol podvrhnúť záznam cez anti-entropy
(pri novom ID sa neoveruje, od koho prišiel, lebo legitímne môže pochádzať z tretieho uzla). Riešenie: kľúč per uzol a TLS.

**Ako to škáluje na N uzlov?**
Každá zmena = N−1 riadkov doručenia; anti-entropy porovnáva celý manifest (O(počet záznamov)) každých 15 s s každým peerom.
`NODE_ID` je dnes pevne A/B/C. Nový uzol by dostal dáta cez anti-entropy. Pre veľké objemy Merkle strom a sharding.

**Čo s tombstonmi a outboxom/inboxom?**
Nečistíme ich. Bezpečné mazanie tombstonu vyžaduje dôkaz, že ho videli všetky uzly; v rozsahu projektu sme to nerobili.

**Poison message (operácia, ktorú príjemca stále odmieta)?**
Ostane v outboxe s `attempts` a `last_error`, panel ju ukáže ako čakajúcu. Dead-letter fronta nie je (známe obmedzenie).

**Zaseknutý (nie spadnutý) worker?**
Starý heartbeat označí kontajner `unhealthy`. Compose reštartuje len skončený proces; unhealthy úlohu nahradí Swarm (na VM).
Chyby v slučke worker chytá a pokračuje.

## Známe obmedzenia (povieme ich sami a úprimne)

- **Bez prihlasovania používateľov** – zadanie to nevyžaduje, rozhranie je určené pre dôveryhodnú sieť. Proti CSRF chráni
  kontrola `Origin`/`Referer` pri POST formulároch (cudzí pôvod = 403) a bezpečnostné hlavičky (`X-Frame-Options`, `nosniff`).
- **Jeden zdieľaný kľúč uzlov** (`NODE_TOKEN`, predvolene `dev-token`) – požiadavky sú podpísané HMAC s časovým oknom, ale
  kľúč majú všetky uzly spoločný a prevádzka nie je šifrovaná; v ostrej prevádzke by sme pridali TLS a kľúč pre každý uzol.
- **Dozzle bez prihlásenia** – každý, kto sa dostane na jeho port, vidí logy a cez Docker socket aj zoznam
  kontajnerov (`:ro` na sockete nechráni Docker API, preto je port len lokálny). V Compose je port 9999 viazaný len na `127.0.0.1` (dostupný len z tohto počítača); v Swarme je 19999
  publikovaný na VM, takže je dostupný z jej siete.
- **Pravidlo vlastníka namiesto riešenia konfliktov** – záznam mení len uzol, kde vznikol. Súbežná úprava toho istého
  záznamu na dvoch uzloch preto nie je možná (druhý uzol dostane 403), ale ani nie je riešená (napr. slučovaním zmien).
- **Úplná replikácia** – každý uzol drží všetky záznamy, bez shardingu; veľké objemy dát by to neznášali.
- **Uzol sa nedoplní z ostatných, kým je odpojený** – anti-entropy potrebuje spojenie; záznamy, ktoré vznikli len na uzle
  a stratili sa s jeho DB skôr, než ich poslal, sa obnoviť nedajú (žiadny iný uzol ich nemá).
- **`docker kill` v Compose kontajner neobnoví** – Docker ho berie ako ručné zastavenie (overené aj s `restart: always`).
  Obnovu po páde ukazujeme cez `kill` PID 1 zvnútra (`--recovery`); vo Swarme `docker kill` stačí.
- **Outbox a inbox rastú** – potvrdené operácie sa nečistia (žiadna archivácia ani mazanie starých riadkov), tombstony tiež;
  operácia, ktorú príjemca trvalo odmieta, sa opakuje bez limitu (bez dead-letter).
- **Vlastník záznamu je jediný pisateľ** – keď padne natrvalo, jeho záznamy už nikto nezmení.
- **Jeden Swarm manager** (`dsd-a`) – bez neho Swarm nenahradí spadnuté úlohy.
- **Compose nereštartuje `unhealthy` kontajner** – len spadnutý; nahradenie unhealthy úlohy robí Swarm.
- **Výpadok uzla je simulovaný** (odpojenie siete, firewall); nerobili sme testy napr. pádu hostiteľa.

## Ak niečo nejde

| Problém | Riešenie |
|---|---|
| Krok 7 trvá dlhšie | worker po chybe čaká až 10 s; počkať, alebo `POST /api/sync` (tlačidlo v paneli odošle čakajúce operácie, `POST /api/sync` navyše stiahne chýbajúce záznamy) |
| `409` pri sync | sync práve beží (worker), skript to zopakuje sám |
| B zostal odpojený po prerušení dema | `scripts/partition.sh heal b` (VM: `deploy/partition-vm.sh heal b`) |
| Kontajner po `docker kill` nenabehol (Compose) | je to očakávané (`unless-stopped`); `docker compose start <služba>`. Obnovu ukazujeme cez `kill` PID 1 zvnútra, viď Obnova kontajnera po páde (`--recovery`) |
| Kontajner `unhealthy` | `docker compose logs node-b-api`, alebo Dozzle |
| Prerušené `--resync` (B bez DB) | Compose: `docker compose up -d node-b-db && docker compose restart node-b-api node-b-worker`; VM: `limactl shell dsd-a -- sudo docker service scale dsd_node-b-db=1`, potom rovnako `sudo docker service update --force dsd_node-b-api` a `… dsd_node-b-worker`. Zvyšok doplní anti-entropy |
| Mac zaspal / VM sa prebudili | porovnať `date -u` a `limactl shell dsd-b -- date -u` (rozdiel > 300 s = 401 pri podpise); otvoriť `localhost:18001-18003/health` |
| Úplný reset (zmaže dáta!) | `docker compose down -v && docker compose up -d --build` |
