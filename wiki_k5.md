# 5. Konzultácia – Vyhodnotenie, reakcia na pripomienky z K4

Kód: https://github.com/JozefZiduliak/vinf

## Čo sa zmenilo od K4

- Pripomienka z K4: inner join zahodil všetky wiki stránky bez ADW účtu (476 tisíc). Majú ostať a tam, kde ADW nič nemá, doplniť údaje z wiki.
- Problém: v K4 sme nevedeli, ktorá wiki stránka je zviera. `{{Speciesbox}}` má v stránke len `taxon`, kráľovstvo, triedu, rad a čeľaď berie Wikipédia z iných stránok, šablón `Template:Taxonomy/<rod>` (jedna šablóna na taxón, `|rank=genus`, `|parent=Pantherinae`; príklad https://en.wikipedia.org/wiki/Template:Taxonomy/Panthera, wikitext cez `?action=edit`).
- Riešenie: dva nové Spark joby. `taxonomy_extract.py` vytiahne šablóny z dumpu (menný priestor 10). `wiki_ranks.py` ide od rodu po rodičoch nahor, kým nenarazí na `regnum`, a cestou si zapíše `classis`, `ordo`, `familia`.
- Export pre Lucene: riadky ADW ako doteraz, plus každý wiki druh alebo poddruh s kráľovstvom Animalia bez ADW účtu, v tvare ADW riadku. Pole `source` = `adw` alebo `wiki`.
- Čo wiki riadok má: text článku, bežné meno (názov stránky), vedecké meno, trieda, rad, čeľaď, rod, IUCN status, authority, rok. Čo nemá: range, habitat, diet (Wikipédia nemá štruktúrované pole, len prózu).

Odkiaľ je ktoré pole:

| pole | príklad (lev) | ADW (`animals.jsonl`) | wiki v K4 | wiki nové v K5 |
|---|---|---|---|---|
| slug | `Panthera_leo` | z názvu súboru | - | z `taxon`, medzera → `_` |
| scientific_name | `Panthera leo` | regex zo stránky | `taxon` | - |
| common_name | `lion` | regex zo stránky | `wiki_title` | - |
| status (IUCN) | `VU` | tabuľka → kód | `status` | - |
| class, order, family | `Mammalia`, `Carnivora`, `Felidae` | tabuľka Classification | - | **reťaz `Template:Taxonomy/` (`classis`, `ordo`, `familia`)** |
| genus | `Panthera` | tabuľka Classification | - | **prvé slovo `taxon`** |
| kingdom | `Animalia` | vždy Animalia | - | **koniec reťaze (`regnum`), filter na Animalia** |
| range, habitat, diet | `ethiopian`, `savanna`, `carnivore` | zoznamy tagov | - | nie je, wiki nemá štruktúrované pole |
| text | „Lions are the only cats that live in groups..." | spojené sekcie | `lead` (prvá veta) | **celý článok, `clean_article`** |
| authority, year | `Linnaeus, 1758` | - | `authority` | - |
| source | `adw` | `adw` | - | `wiki` |

Tučné = nová informácia z wiki v K5 (taxonómia a celý text); slug a source sú len odvodené. ADW riadok má všetko zo stĺpca ADW plus wiki polia, ak join našiel stránku. Wiki riadok má stĺpce K4 a K5, polia range, habitat, diet ostanú prázdne.

Reťaz ide zdola nahor: druh (`Panthera leo`, v článku) → rod (`Panthera`, prvé slovo) → čeľaď → rad → trieda → kráľovstvo. Od rodu vyššie je každý krok jedna šablóna `Template:Taxonomy/<taxón>` s poľami `rank` a `parent`, lev potrebuje 40 krokov.

Prvý pokus bol jednoduchší a zlyhal: starý `{{Taxobox}}` má `| regnum = Animalia` priamo v stránke, ale má ho už len 627 stránok z 480 924. Heuristika z prvej vety („is a species of beetle") našla kráľovstvo pre 5 %. Preto reťaz šablón.

## Čísla

| | počet |
|---|---|
| wiki stránky s taxoboxom | 480 924 |
| šablóny `Template:Taxonomy/*` | 151 495 |
| stránky s nájdeným kráľovstvom | 466 290 (97 %) |
| z toho Animalia | 355 255 |
| Plantae / Fungi | 87 310 / 14 283 |
| trieda / rad / čeľaď nájdené | 383 287 / 460 011 / 466 093 |
| wiki druhy a poddruhy Animalia bez ADW účtu | 287 678 |
| dokumenty v indexe (4 239 ADW + wiki) | 291 917 |
| index na disku, čas buildu | 142 MB, asi 25 s |
| čas `wiki_ranks.py` (67 krokov nad Parquetom) | asi 4 min |
| priemerná dĺžka wiki textu | asi 1 000 znakov, väčšina stránok sú krátke stuby |

Bez kráľovstva ostalo 14 634 stránok (3 %): rod bez šablóny `Template:Taxonomy/`, alebo reťaz končí mimo `regnum` (vírusy, protisty).

## Ladenie dopytu

V K4 išlo holé slovo len do poľa `text` a stačilo, aby sedelo jedno slovo (OR). Nad 4 239 dokumentmi to stačilo, nad 290 tisíc nie: BM25 normalizuje dĺžku, takže trojvetový stub komára, kde je „mammal" aj „eggs", prebije desaťtisícslovný účet vtákopyska. Dopyt „mammal that lays eggs" vrátil Culex erraticus.

Zmena v `search.py`: `MultiFieldQueryParser` nad piatimi poliami s váhami a default operátor AND.

| pole | váha |
|---|---|
| `wiki_title`, `common_name` | 3 |
| `scientific_name_text`, `lead` | 2 |
| `text` | 1 |

Zásah v názve alebo v prvej vete článku („egg-laying mammal") váži viac než zásah hocikde v dlhom texte. AND: každé slovo dopytu musí byť v niektorom z polí. Výsledok toho istého dopytu: vtákopysk 1., ježura 4. Staré správanie ostáva ako `--fields text --op or` (v tabuľkách nižšie `k4`). Syntax `field:value`, fráza, fuzzy a `--year` fungujú bez zmeny.

```
docker compose exec lucene python3 src/lucene/search.py "mammal that lays eggs"
parsed: +((wiki_title:mammal)^3.0 (common_name:mammal)^3.0 (scientific_name_text:mammal)^2.0 (lead:mammal)^2.0 (text:mammal)^1.0) +(... lai ...) +(... egg ...)
```

## Vyhodnotenie

Postup podľa prednášky: zlatý štandard je Google obmedzený na naše dve domény (`site:animaldiversity.org`, `site:en.wikipedia.org`), prvých 10 výsledkov. Z nich ostávajú len stránky o jednom druhu alebo poddruhu, lebo zoznamy, čeľade a pojmové články („Monotreme", „List of parrots") nemôžu byť v indexe druhov. Päť dopytov z K1.

Príklad, čo ide do Google (jeden reťazec, `site:` obmedzí domény, `OR` spojí obe):

```
mammal that lays eggs site:animaldiversity.org OR site:en.wikipedia.org
```

Z prvých 10 výsledkov ostanú stránky druhov: `en.wikipedia.org/wiki/Platypus`, `en.wikipedia.org/wiki/Short-beaked_echidna`. Von idú `Monotreme`, `Echidna` (čeľaď), `Egg` a stránky ADW mimo `/accounts/<Genus_species>/`.

Metriky, všetky počítané nad prvými 50 výsledkami:

- P@10: koľko z prvých 10 je relevantných, delené 10.
- R@10 (recall): koľko relevantných sme našli v prvých 10, delené počtom relevantných v zlatom štandarde. Relevantné = len tie v štandarde, iné nepoznáme.
- AP: priemer precision na pozíciách, kde sa objaví relevantný dokument; nenájdený relevantný dokument prispieva 0.
- MAP: priemer AP cez 5 dopytov. Jedno číslo na systém.
- 11-bodová krivka: pre recall 0,0 až 1,0 najlepšia precision, akú systém dosiahol pri aspoň takom recalle, priemer cez dopyty.

Postup: `scripts/eval_runs.sh` spustí každý dopyt na troch systémoch s `--top-k 50` (15 behov), výstup (slug na riadok) uložený do `data/eval/runs/<systém>/<dopyt>.txt`. Pozície zlatých stránok sa dajú nájsť v súbore ručne. Metriky z týchto súborov počíta `src/evaluate.py` (precision, recall, AP, 11 bodov, 60 riadkov).

### Zlatý štandard

| dopyt | relevantné stránky (Google, len druhy) |
|---|---|
| yellow parrot australia | Pale-headed rosella, Yellow-tailed black cockatoo, Regent parrot, Sulphur-crested cockatoo, Scaly-breasted lorikeet, Australian king parrot, Rock parrot, Australian ringneck (8) |
| carnivore africa endangered | Ethiopian wolf, African wild dog, Cheetah, Caracal, Striped hyena, Northwest African cheetah, Northeast African cheetah (7) |
| hibernates during winter | Agonopterix umbellana, Southern African hedgehog, European green toad, Cinnamon bear, Tropidoclonion lineatum, Long-toed salamander, Marmota marmota, Pool frog (8) |
| nocturnal desert rodent | Pale kangaroo mouse, Gobi jerboa, Desert woodrat, Dipodomys deserti, Cairo spiny mouse, Maghreb garden dormouse (6) |
| mammal that lays eggs | Platypus, Short-beaked echidna (2) |

Pred opravou redirectov v šablónach chýbalo v indexe 7 z 8 stránok prvého dopytu (papagáje, `Psittacopasserae`); po oprave sú v indexe všetky.

### Výsledky

Systémy: `old` = vlastný index z prvej časti (TF-IDF, 4 239 dokumentov), `k4` = nový Lucene index (291 917) s dopytom ako v K4, len pole `text`, OR, `new` = ten istý index, 5 polí s váhami, AND. Rozdiel `k4` a `new` je teda len ladenie dopytu, index je rovnaký.

Tie isté tri behy ručne, prvých 50 výsledkov:

```
uv run dev search "mammal that lays eggs" --top-k 50                                                      # old
docker compose exec lucene python3 src/lucene/search.py "mammal that lays eggs" --top-k 50 --fields text --op or   # k4
docker compose exec lucene python3 src/lucene/search.py "mammal that lays eggs" --top-k 50                         # new
```

| dopyt | systém | P@10 | R@10 | AP | zásahy v top 10 |
|---|---|---|---|---|---|
| yellow parrot australia | old | 0.00 | 0.00 | 0.00 | `----------` |
| yellow parrot australia | k4 | 0.10 | 0.12 | 0.07 | `-------+--` |
| yellow parrot australia | new | 0.10 | 0.12 | 0.16 | `--+-------` |
| carnivore africa endangered | old | 0.00 | 0.00 | 0.00 | `----------` |
| carnivore africa endangered | k4 | 0.00 | 0.00 | 0.00 | `----------` |
| carnivore africa endangered | new | 0.10 | 0.14 | 0.11 | `-+--------` |
| hibernates during winter | old | 0.10 | 0.12 | 0.03 | `------+---` |
| hibernates during winter | k4 | 0.00 | 0.00 | 0.01 | `----------` |
| hibernates during winter | new | 0.10 | 0.12 | 0.03 | `---+------` |
| nocturnal desert rodent | old | 0.00 | 0.00 | 0.01 | `----------` |
| nocturnal desert rodent | k4 | 0.00 | 0.00 | 0.01 | `----------` |
| nocturnal desert rodent | new | 0.30 | 0.50 | 0.28 | `--+--+---+` |
| mammal that lays eggs | old | 0.00 | 0.00 | 0.00 | `----------` |
| mammal that lays eggs | k4 | 0.00 | 0.00 | 0.00 | `----------` |
| mammal that lays eggs | new | 0.20 | 1.00 | 0.75 | `+--+------` |

| systém | MAP |
|---|---|
| old | 0.008 |
| k4 | 0.018 |
| new | 0.266 |

Príklad výpočtu, dopyt „yellow parrot australia", systém `new`, zlatý štandard 8 stránok. V 50 výsledkoch je 6 z nich:

| zásah | pozícia | stránka | recall (zásah / 8) | precision (zásah / pozícia) |
|---|---|---|---|---|
| 1 | 3 | Regent parrot | 0,125 | 0,33 |
| 2 | 11 | Rock parrot | 0,25 | 0,18 |
| 3 | 14 | Australian king parrot | 0,375 | 0,21 |
| 4 | 25 | Yellow-tailed black cockatoo | 0,50 | 0,16 |
| 5 | 26 | Pale-headed rosella | 0,625 | 0,19 |
| 6 | 28 | Australian ringneck | 0,75 | 0,21 |

P@10 = 1/10, R@10 = 1/8. AP = (0,33 + 0,18 + 0,21 + 0,16 + 0,19 + 0,21) / 8 = 0,16; delí sa 8, dve nenájdené stránky prispejú 0.

11 bodov: pre každú úroveň recallu X vyber riadky s recallom ≥ X a zober najväčšiu precision. X je pevná mriežka, rovnaká pre každý dopyt, preto sa dajú riadky dopytov spriemerovať.

| X | riadky s recallom ≥ X | max precision |
|---|---|---|
| 0,0 a 0,1 | 1 až 6 | 0,33 |
| 0,2 | 2 až 6 | 0,21 |
| 0,3 až 0,5 | 3 až 6, resp. 4 až 6 | 0,21 |
| 0,6 | 5, 6 | 0,21 |
| 0,7 | 6 | 0,21 |
| 0,8 až 1,0 | žiadny, najvyšší recall je 0,75 | 0,00 |

Riadok tohto dopytu v krivke: 0,33 0,33 0,21 0,21 0,21 0,21 0,21 0,21 0 0 0. Priemer takýchto riadkov cez 5 dopytov je krivka `new` v tabuľke a grafe nižšie.

11-bodová interpolovaná precision, priemer cez 5 dopytov:

| recall | old | k4 | new |
|---|---|---|---|
| 0.0 | 0.04 | 0.06 | 0.49 |
| 0.1 | 0.04 | 0.06 | 0.49 |
| 0.2 | 0.02 | 0.04 | 0.35 |
| 0.3 | 0.00 | 0.04 | 0.34 |
| 0.4 | 0.00 | 0.04 | 0.34 |
| 0.5 | 0.00 | 0.04 | 0.32 |
| 0.6 | 0.00 | 0.00 | 0.22 |
| 0.7 | 0.00 | 0.00 | 0.22 |
| 0.8 | 0.00 | 0.00 | 0.18 |
| 0.9 | 0.00 | 0.00 | 0.10 |
| 1.0 | 0.00 | 0.00 | 0.10 |

Tá istá tabuľka ako graf (`uv run python -m src.plot_pr`, `docs/pr_curve.png`):

![PR krivka](docs/pr_curve.png)

Čo z toho vyplýva:

- Starý index nemôže nájsť wiki stránky, ktoré v ADW nie sú (Agonopterix umbellana, Gobi jerboa, Pool frog). Jeho strop je nižší už pre dáta, nie len pre scoring.
- Lucene s pôvodným dopytom (`k4`) je len o málo lepší než starý index (MAP 0,018 oproti 0,008), hoci má 70-krát viac dokumentov a zlaté stránky v indexe sú. Väčší index sám o sebe nepomohol: jedno pole, OR, krátke stuby vyhrávajú nad dlhými účtami.
- Päť polí s váhami a AND dáva MAP 0,266. Pri „mammal that lays eggs" recall 1,0 (obe relevantné stránky v top 10), precision 0,2 len preto, že zlatý štandard má 2 položky.
- Zlatý štandard z Google je prísny: Google ukazuje známe druhy s dlhými článkami, náš index má 290 tisíc stubov s rovnakými slovami.

### Rýchlosť

Čas jedného dopytu, nový proces na každý dopyt (starý: `uv run` načíta index z disku; nový: `docker exec` naštartuje JVM). Obe strany studený štart.

| dopyt | old (s) | new (s) |
|---|---|---|
| yellow parrot australia | 0.31 | 0.49 |
| carnivore africa endangered | 0.17 | 0.43 |
| hibernates during winter | 0.21 | 0.47 |
| nocturnal desert rodent | 0.18 | 0.43 |
| mammal that lays eggs | 0.18 | 0.47 |

Starý index má 4 239 dokumentov v troch súboroch (`docs.tsv`, `terms.tsv`, `postings.bin`), nový 291 917 dokumentov v Lucene segmentoch. Rozdiel v čase je štart JVM, nie vyhľadávanie. Samotný dopyt v Lucene trvá jednotky milisekúnd.

## Porovnanie s Google a vyhľadávaním ADW

Prvých 5 výsledkov. Google obmedzený na obe domény, len stránky druhov. Stĺpec ADW je vyhľadávanie na animaldiversity.org (pole Search, Everything), odpísané ručne 29.11.2026.

| dopyt | náš index (new) | Google | ADW search |
|---|---|---|---|
| yellow parrot australia | Yellow-fronted parrot, Superb parrot, Regent parrot, Ground parrot, Mulga parrot | Pale-headed rosella, Yellow-tailed black cockatoo, Regent parrot, Sulphur-crested cockatoo, Scaly-breasted lorikeet | eclectus parrot, budgerigar, palm cockatoo, cockatiel (len 4 výsledky) |
| carnivore africa endangered | Long-fingered bat, Ethiopian wolf, Desert monitor, Red steenbras, Geometric tortoise | Ethiopian wolf, African wild dog, Cheetah, Caracal, Striped hyena | Carnivora (rad), tongueworm (parazit), four-toed sengi, yellowbelly sea snake, leopard (asi 85 výsledkov) |
| hibernates during winter | Himalayan brown bear, Small tortoiseshell, Northern yellow bat, Pool frog, Common raccoon dog | Agonopterix umbellana, Southern African hedgehog, European green toad, Cinnamon bear, Tropidoclonion lineatum | Columbian ground squirrel, Indiana bat, woodland dormouse, Uinta ground squirrel, Olympic marmot |
| nocturnal desert rodent | Desert pygmy mouse, Desert dormouse, Desert woodrat, Desert hedgehog, Desert pocket mouse | Pale kangaroo mouse, Gobi jerboa, Desert woodrat, Dipodomys deserti, Cairo spiny mouse | Noctua pronuba (mora), Bobrinski's jerboa, fat-tailed gerbil, Goldman's woodrat, small five-toed jerboa |
| mammal that lays eggs | Platypus, Ixodes ricinus, Long-crested eagle, Short-beaked echidna, Boat-billed heron | Platypus, Short-beaked echidna | Mammalia (trieda), greater honeyguide (vták), Prototheria (podtrieda), Culex tarsalis (komár), Hypoderma lineatum (mucha) |

Google rozumie pojmom (vie, že ježura je cicavec, ktorý kladie vajcia), my hľadáme slová. Tam, kde sú slová dopytu v názve alebo v prvej vete (desert woodrat, platypus), sme na tom rovnako.

Vyhľadávanie ADW sa správa ako náš `k4`: hľadá slová kdekoľvek v texte, stačí jedno (OR), stemuje (hibernate, hibernation). Preto:

- Pri „hibernates during winter" je výborné, všetkých 5 sú hibernujúce druhy. Slová dopytu sú špecifické, OR nevadí.
- Pri „carnivore africa endangered" je prvý rad Carnivora a druhý parazit tongueworm, leopard až piaty. Pri „mammal that lays eggs" je prvá trieda Mammalia, potom vták, podtrieda, komár a mucha; vtákopysk v prvých 10 nie je. Presne to, čo robil náš index pred ladením dopytu.
- ADW vracia aj stránky radov a tried (Carnivora, Mammalia, Prototheria), náš index má len druhy.
- Papagáje: ADW má pre dopyt len 4 druhy, všetky sú aj u nás, ale náš index ich dal až za 20. miesto, lebo 287 tisíc wiki stránok papagájov má slová dopytu v názve.

## Čo ostáva do odovzdania

- Zlatý štandard overiť v prehliadači.
- Prezentácia, stránka `2.odovzdanie` z K3 + K4 + K5, ZIP.
