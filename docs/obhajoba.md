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
Na VM porty 18001/18002/18003 a Dozzle 19999. Dáta z skúšky nevadia, skript ich nemaže.

## Scenár (`scripts/demo.sh --pause`, v Enter-och medzi krokmi)

**Krok 1 – Spustenie uzlov A, B, C** (Študent 2)
Povieme: „Tri uzly z jedného obrazu, líšia sa len `NODE_ID` a `PEERS`. Každý má api, worker a databázu s vlastným volume;
všetko má healthcheck, preto `docker compose ps` ukazuje healthy.“ Ukážeme `/status`: tri uzly online.

**Krok 2 – Záznam na A sa objaví na B a C** (Študent 1)
Povieme: „Zápis na A je jedna transakcia: záznam, operácia v outboxe a riadky doručenia pre B a C. Worker ju do dvoch
sekúnd pošle; B a C ju overia checksumom a uložia.“ Prípadne vytvoríme záznam aj cez UI.

**Krok 3 – Odpojenie B** (Študent 2)
Povieme: „Odpojili sme kontajnery uzla B od medziuzlovej siete. UI a databáza B bežia ďalej, len nevidí A ani C; panel
na A ukazuje B ako offline.“ (Na VM zahadzujeme overlay prevádzku firewallom.)

**Krok 4 – Rozdielne údaje na A a B počas výpadku** (Študent 1)
Povieme: „A vytvoril nový záznam a upravil starý (verzia 2), B si vytvoril vlastný. Každý uzol pracuje len s lokálnou
databázou, preto výpadok nevadí. Operácie čakajú v outboxe.“

**Krok 5 – Synchronizácia počas výpadku zlyhá** (Študent 2)
Povieme: „Manuálna sync vráti 503, lebo peer nie je dostupný. Zlyhanie je bezpečné: operácia sa nemaže, len sa zvýši
počet pokusov a uloží dôvod; v paneli ju vidno ako čakajúcu.“

**Krok 6 – Obnovenie spojenia** (Študent 2)
Povieme: „Pripojíme B naspäť. Nič iné nerobíme, žiadne ručné spúšťanie.“

**Krok 7 – Doplnenie chýbajúcich operácií** (Študent 1)
Povieme: „Worker na A a B sám pošle všetko, čo čakalo. Hash manifestu je teraz na všetkých troch rovnaký, outboxy sú
prázdne.“

**Krok 8 – Opakovaná sync, žiadne duplicity** (Študent 1)
Povieme: „Spustili sme sync dvakrát na každom uzle. Príjemca pozná `op_id` v inboxe, takže operáciu ignoruje; počty aj
hash sa nezmenili a každé ID je v manifeste práve raz.“

**Krok 9 – Porovnanie manifestov** (Študent 1)
Povieme: „Tabuľka ukazuje pre každý uzol počty, `manifest_hash`, ID a verzie. Hashe sú rovnaké, takže zhoduje aj každý
záznam, jeho verzia a checksum.“

**Krok 10 – Reštart uzla** (Študent 2)
Povieme: „Reštartujeme api, worker aj databázu uzla B. Dáta ležia vo volume, po štarte je hash rovnaký a záznam
vytvorený počas výpadku tam je.“ (Na VM: `docker service update --force`.)

## 12 pravdepodobných otázok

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
odmietne. Uzol ďalej vie vypísať manifest (ID, verzia, tombstone, checksum zoradené podľa ID) a z neho `manifest_hash`.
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

## Známe obmedzenia (povieme ich sami a úprimne)

- **Bez prihlasovania používateľov a bez CSRF ochrany** – je to školský projekt a zadanie to nevyžaduje. Rozhranie je
  určené pre dôveryhodnú sieť.
- **Zdieľaný token uzlov** (`NODE_TOKEN`, predvolene `dev-token`) – uzly sa overujú jedným tajomstvom; v ostrej prevádzke by
  sme použili TLS a samostatný kľúč pre každý uzol.
- **Dozzle bez prihlásenia** – každý, kto sa dostane na port 9999 (19999), vidí logy a cez Docker socket (len na čítanie)
  aj zoznam kontajnerov.
- **Pravidlo vlastníka namiesto riešenia konfliktov** – záznam mení len uzol, kde vznikol. Súbežná úprava toho istého
  záznamu na dvoch uzloch preto nie je možná (druhý uzol dostane 403), ale ani nie je riešená (napr. slučovaním zmien).
- **Úplná replikácia** – každý uzol drží všetky záznamy, bez shardingu; veľké objemy dát by to neznášali.
- **Výpadok uzla je simulovaný** (odpojenie siete, firewall); nerobili sme testy napr. pádu hostiteľa.

## Ak niečo nejde

| Problém | Riešenie |
|---|---|
| Krok 7 trvá dlhšie | worker po chybe čaká až 10 s; počkať, alebo `POST /api/sync` (tlačidlo v paneli) |
| `409` pri sync | sync práve beží (worker), skript to zopakuje sám |
| B zostal odpojený po prerušení dema | `scripts/partition.sh heal b` (VM: `deploy/partition-vm.sh heal b`) |
| Kontajner `unhealthy` | `docker compose logs node-b-api`, alebo Dozzle |
| Úplný reset (zmaže dáta!) | `docker compose down -v && docker compose up -d --build` |
