# 2. odovzdanie – Spark, Wikipedia, PyLucene, vyhodnotenie

Kód: https://github.com/JozefZiduliak/vinf (tag `v0.8.2`), ZIP priložený. Podrobnosti po konzultáciách: `3.konzultacia` (Spark, dump, join), `4.konzultacia` (Lucene), `5.konzultacia` (vyhodnotenie). Táto stránka ich skladá podľa bodov zadania.

## 1. Architektúra distribuovaného spracovania (Apache Spark)

### Prostredie

Spark beží v Dockeri (`apache/spark:4.2.1-python3`, Spark 4.2.1, Java 21), prvá časť ostáva v `uv`. Kontajner stojí, joby sa spúšťajú cez `docker compose exec spark spark-submit --driver-memory 3g src/spark/<job>.py`. Mount `src` a `data` znamená, že úprava kódu nevyžaduje rebuild a výstupy pristanú na disku hostiteľa. Limity: `mem_limit: 5g`, `cpus: 6`, heap 3 GB, jeden job naraz (prvé nastavenie s tromi JVM na 16 GB stroji zamrzlo macOS).

```python
def get_spark(app_name: str) -> SparkSession:
    return (
        SparkSession.builder.appName(app_name)
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", "16")
        .getOrCreate()
    )
```

`shuffle.partitions` znížené z 200 na 16, pri lokálnom behu je 200 partícií len réžia. V klastri sa zmení iba `master`.

### Ako sme rozšírili kód z prvého odovzdania

Parser z prvej časti (`src/parser.py`) beží ako Spark job `src/spark/parse_html.py`: tie isté regexy (importované, `.pattern`), ale namiesto Python cyklu cez súbory beží `regexp_extract` nad DataFrame.

```python
pages = spark.read.text("data/raw/*.html", wholetext=True).select(
    F.input_file_name().alias("path"), F.col("value").alias("html")
)
animals = pages.select(
    slug.alias("slug"),
    F.regexp_extract(html, p.SCIENTIFIC_NAME_RE.pattern, 1).alias("scientific_name"),
    F.map_from_arrays(
        F.regexp_extract_all(html, F.lit(p.TAXONOMY_RE.pattern), 1),
        F.regexp_extract_all(html, F.lit(p.TAXONOMY_RE.pattern), 2),
    ).alias("taxonomy"),
    F.regexp_extract(html, "(?s)" + p.IUCN_RE.pattern, 1).alias("conservation_status"),
    ...
)
animals.write.mode("overwrite").parquet("data/spark/animals.parquet")
```

Rozdiely Java regex vs Python `re`: `re.DOTALL` je prefix `(?s)`, odkaz na skupinu v náhrade je `$1`, nie `\1`. Žiadne Python UDF: regex beží v JVM, dáta neprechádzajú do Pythonu. Overenie: výstup spojený s `animals.jsonl` z prvej časti cez `slug`, 4 239 z 4 239 záznamov zhodných vo všetkých porovnávaných poliach, beh 13 s (prvá časť 40 s).

### Spark joby, v poradí behu

| job | vstup | výstup | čas |
|---|---|---|---|
| `parse_html.py` | `data/raw/*.html` | `animals.parquet` | 13 s |
| `wiki_extract.py` | dump, 71 bz2 | `species.parquet`, `redirects.parquet` | 37 min |
| `taxonomy_extract.py` | dump | `taxonomy.parquet` | 40 min |
| `wiki_ranks.py` | `species` + `taxonomy` | `ranks.parquet` | 4 min |
| `join.py` | `animals` + `species` + `redirects` | `joined.parquet` | 13 s |
| `export_lucene.py` | `animals.jsonl` + `joined` + `species` + `ranks` | `input.json` pre Lucene | 1 min |

## 2. Spracovanie Wikipedia dumpu

### Dump a čítanie

`enwiki-20261001-pages-articles`, 71 súborov bz2, 24,0 GiB, stiahnuté zo zrkadla za 1 h 33 min, md5 overené. Spark 4 má natívny XML zdroj: `rowTag = page` spraví z každého `<page>` jeden riadok, vnorené elementy sú `struct`, atribúty majú prefix `_`. XML zdroj bz2 nedelí, jeden súbor = jeden task, 71 súborov na 6 jadier.

```python
pages = spark.read.format("xml").option("rowTag", "page").load("data/wiki/dump/*.bz2")
articles = pages.filter(F.col("ns") == 0).select(
    F.col("title"),
    F.col("redirect._title").alias("redirect_to"),
    F.col("revision.text._VALUE").alias("text"),
)
redirects = articles.filter(F.col("redirect_to").isNotNull()).select("title", F.col("redirect_to").alias("target"))
species = articles.filter(F.col("redirect_to").isNull() & F.col("text").rlike(TAXOBOX_RE))
```

Výstup je Parquet: pamätá si schému, je stĺpcový (join číta len `title` a `taxon`, nie text) a číta sa v sekundách, kým dump v desiatkach minút.

### Extrakcia polí regexom

Stránka je taxón, ak obsahuje jednu zo štyroch šablón infoboxu. Polia infoboxu majú tvar `| pole = hodnota`, jedna továreň na regex nahradí osem ručne písaných:

```python
TAXOBOX_RE = r"(?i)\{\{\s*(Speciesbox|Taxobox|Automatic taxobox|Subspeciesbox)"

def field_re(name: str) -> str:
    return rf"(?m)^\s*\|\s*{name}\s*=\s*([^<{{|\n]+)"
```

Negovaná trieda `[^<{|\n]+` zastaví hodnotu pred `<ref>`, vnorenou šablónou alebo ďalším poľom, takže `taxon` leva dá `Panthera leo`. Vedecké meno je v infoboxe zapísané štyrmi spôsobmi (`taxon`, `trinomial`, `binomial`, `genus` + `species`), berie sa prvý neprázdny. Dve opravy odhalené číslami: riadok začínajúci medzerou (`^\|` → `^\s*\|`) a `{{speciesbox}}` malým písmenom (`(?i)`), druhá oprava pridala 35 tisíc stránok.

### Čistenie

`authority` a úvodná veta sa čistia reťazcom `regexp_replace` (ref, šablóny, `[[cieľ|text]]` → text, kurzíva). Pre druhé odovzdanie pribudol celý text článku, `clean_article`: tri prechody na šablóny (vnorenie `{{a|{{b}}}}`), komentáre, tabuľky `{| |}`, `[[File:]]`, `[[Category:]]`, nadpisy `== X ==` → `X`, potom `clean_wikitext`, zvyšné html tagy, zbalenie medzier. Výsledok pre leva: `taxon = Panthera leo`, `status = VU`, `authority = (Linnaeus, 1758)`, `lead = The lion (Panthera leo) is a large cat of the genus Panthera...`, `wiki_text` celý článok.

### Taxonómia zo šablón `Template:Taxonomy/`

Nové stránky (`{{Speciesbox}}`) majú v článku len `taxon`. Triedu, rad, čeľaď a kráľovstvo skladá Wikipédia z malých stránok `Template:Taxonomy/<taxón>` (menný priestor 10), jedna na taxón, každá má len `|rank=` a `|parent=` (príklad https://en.wikipedia.org/wiki/Template:Taxonomy/Panthera). Dva joby:

- `taxonomy_extract.py`: druhý prechod cez dump, `ns == 10` a titul `Template:Taxonomy/*`, regex `(?m)^\s*\|\s*rank\s*=\s*([^|}\n]*)` pre `rank` a `parent`, redirect šablóny (pravopisné varianty) dostanú cieľ ako `parent`. 151 495 šablón.
- `wiki_ranks.py`: pre každý článok štart z rodu (prvé slovo `taxon`), opakovaný `join` na tabuľku šablón, `node = parent`, kým `rank` nie je `regnum`. Cestou zapíše `classis`, `ordo`, `familia`. Lev potrebuje 40 krokov, najdlhšia reťaz 67. `localCheckpoint` každých 5 krokov, inak rastie plán dopytu. Skratkové šablóny (`Mammalia/skip`, bez ranku) dostanú rank zo základného mena cez self-join.

Reťaz ide zdola nahor: druh → rod → čeľaď → rad → trieda → kráľovstvo. Kráľovstvo Animalia je filter na zvieratá.

### Štatistika

| | počet |
|---|---|
| stránky v dumpe (`<page>`) | 25 932 290 |
| z toho články (`ns = 0`) | 19 314 502 |
| z toho redirecty | 12 065 403 (62 %) |
| stránky s taxonomickým infoboxom | 480 924 |
| šablóny `Template:Taxonomy/*` | 151 495 |
| stránky s nájdeným kráľovstvom | 466 290 (97 %) |
| z toho Animalia / Plantae / Fungi | 355 255 / 87 310 / 14 283 |
| trieda / rad / čeľaď nájdené | 383 287 / 460 011 / 466 093 |
| wiki druhy a poddruhy Animalia bez ADW účtu | 287 678 |

Bez kráľovstva ostalo 14 634 stránok (3 %): rod bez šablóny, alebo reťaz končí mimo `regnum` (vírusy, protisty).

## 3. Integrácia dát (join)

### Logika a zdôvodnenie

Kľúč je vedecké meno, normalizované (`lower`, `trim`). Je to jediný identifikátor spoločný pre ADW a Wikipédiu: bežné mená sú nejednoznačné (ADW „lion“, wiki „Lion“, ale aj „Mountain lion“), URL slug ADW (`Panthera_leo`) je z vedeckého mena odvodený. Prečo join: obe strany sú tabuľky s tým istým kľúčom, Spark ich spojí v jednom kroku; cyklus „pre každé zviera hľadaj v dumpe“ by bol 4 239 prechodov cez 24 GB.

Dva stupne (`src/spark/join.py`):

1. **Priamo**: `animals.scientific_name == species.taxon`. Väčšina zhôd.
2. **Cez redirect**, len pre zvieratá bez priamej zhody (`left_anti`): ADW používa staršie meno (`Nyctea scandiaca`), wiki stránka Snowy owl má po preradení rodu `taxon = Bubo scandiacus`, ale existuje redirect `Nyctea scandiaca → Snowy owl`. Join `animals.scientific_name == redirects.title`, potom `redirects.target == species.title`.

```python
def join_all(animals, species, redirects):
    direct = join_direct(animals, species)
    rest = animals.join(direct.select("slug"), "slug", "left_anti")
    via = join_via_redirect(rest, species, redirects)
    return direct.select(cols).unionByName(via.select(cols)).dropDuplicates(["slug"])
```

Po pripomienke zo 4. konzultácie (inner join zahadzoval státisíce wiki zvierat) export pre Lucene (`export_lucene.py`) robí dve veci:

- ADW riadky: `animals.jsonl` left join `joined.parquet` cez `slug`, 59 zvierat bez wiki stránky má wiki polia prázdne. IUCN status: wiki hodnota, ak chýba, ADW kód (`coalesce`).
- Wiki riadky: každý druh alebo poddruh (`taxon` má aspoň dve slová) s kráľovstvom Animalia, ktorý nemá ADW účet (`left_anti` cez wiki titul aj slug), premapovaný do tvaru ADW riadku. `unionByName` pod ADW riadky. Pole `source` = `adw` alebo `wiki`.

Pri zvierati na oboch stranách vyhráva ADW (text, taxonómia, tagy), z wiki sa pripoja len polia, ktoré ADW nemá. Jediné zlúčenie dvoch hodnôt je status.

### Štatistika prepojenia

| | počet |
|---|---|
| druhov z ADW | 4 239 |
| spojených priamo cez `taxon` | 3 716 |
| spojených cez redirect | 464 |
| spolu (podiel) | 4 180 (98,6 %) |
| unikátnych wiki stránok pripojených k ADW | 4 173 |
| nespárovaných | 59 |
| wiki zvieratá bez ADW účtu, pridané ako vlastné riadky | 287 678 |
| dokumentov v indexe | 291 917 |

59 zvierat bez wiki stránky sú väčšinou bezstavovce a parazity bez bežného mena. Sedem ADW druhov zdieľa wiki stránku s iným druhom, preto 4 173 a nie 4 180.

### Atribúty z Wikipédie, ktoré indexujeme

| atribút | odkiaľ | prečo |
|---|---|---|
| vedecké meno | `taxon` (infobox) | kľúč joinu; pre wiki riadky aj `scientific_name` a `slug` |
| bežné meno | názov stránky | ľudia hľadajú bežné meno, pre wiki riadky `common_name` |
| IUCN status | `status`, `status_system` | často novší než ADW, filter `status:EN` |
| autorita, rok | `authority` | kto a kedy druh opísal, ADW nemá; rozsahový dopyt `--year` |
| úvodná veta | prvý riadok s `'''` | definícia zvieraťa, vysoká váha pri hľadaní |
| celý text článku | wikitext po `clean_article` | fulltext pre 287 678 zvierat, ktoré ADW nemá |
| trieda, rad, čeľaď, rod, kráľovstvo | reťaz `Template:Taxonomy/` | filtre `family:Felidae` aj pre wiki zvieratá; kráľovstvo vyberá zvieratá |

Wikipédia nemá štruktúrované range, habitat, diet (len próza), tie majú iba ADW riadky.

## 4. Indexovanie (PyLucene)

PyLucene beží v kontajneri `lucene` (`coady/pylucene:10.0`), vstup je JSON zo Sparku (kontajner nemá pyarrow), index v `data/lucene/index/`.

### Schéma indexu

Tri typy polí: `StringField` (jeden presný token, bez analyzéra, filter), `TextField` (cez analyzér, hľadanie po slovách, BM25), `IntPoint` (číslo pre rozsah). Stored = hodnota sa vráti vo výsledku.

| pole | typ | stored | zdroj | prečo |
|---|---|---|---|---|
| `slug` | StringField | áno | ADW, alebo `taxon` s `_` | identifikátor dokumentu |
| `scientific_name` | StringField | áno | ADW / wiki `taxon` | presný dopyt `scientific_name:"Panthera leo"` |
| `scientific_name_text` | TextField | nie | tá istá hodnota | po slovách, `panthera` samostatne |
| `common_name` | TextField | áno | ADW / názov wiki stránky | ľudia hľadajú „chinchilla“ |
| `class`, `order`, `family`, `genus` | StringField | áno | ADW taxonómia / reťaz šablón | filter `family:Felidae`; jedno textové pole by nerozlíšilo rad od čeľade |
| `status` | StringField | áno | wiki, inak ADW | IUCN kód, filter `status:EN` |
| `range`, `habitat`, `diet` | StringField, viac hodnôt | áno | ADW | pevný slovník, každá hodnota samostatný token |
| `text` | TextField | nie | ADW sekcie / celý wiki článok | plný text; neuložený, index by sa zdvojnásobil |
| `wiki_title` | TextField | áno | wiki | názov stránky |
| `authority` | TextField | áno | wiki | kto a kedy druh popísal |
| `year` | IntPoint + StoredField | áno | z `authority` regexom | rozsahový dopyt |
| `lead` | TextField | áno | wiki | prvá veta článku |
| `source` | StringField | áno | export | `adw` alebo `wiki`, filter a ladenie |

Zavrhnutá alternatíva: taxonómia ako jedno `TextField` „Mammalia Carnivora Felidae“; `family:Felidae` potrebuje presný filter a text by matchol aj slovo Felidae v próze.

### Analyzér

`EnglishAnalyzer`: tokenizácia, lowercase, anglické stop slová, Porterov stemmer („lions“ a „lion“ jeden term). Zodpovedá variantu `--stem` indexu z prvej časti, preto je porovnanie férové. Ten istý analyzér pri budovaní aj pri dopyte. Na strane dopytu `PerFieldAnalyzerWrapper`: `EnglishAnalyzer` pre textové polia, `KeywordAnalyzer` pre `StringField`, inak by sa `status:EN` zmenilo na `status:en`.

```python
config = IndexWriterConfig(EnglishAnalyzer())
config.setOpenMode(IndexWriterConfig.OpenMode.CREATE)
writer = IndexWriter(FSDirectory.open(Paths.get(INDEX)), config)
for line in f:
    writer.addDocument(to_document(json.loads(line)))
writer.commit()
```

| | |
|---|---|
| dokumentov | 291 917 (4 239 ADW + 287 678 wiki) |
| čas budovania | 25 s |
| veľkosť indexu | 142 MB |

### Typy dopytov

```
docker compose exec lucene python3 src/lucene/search.py "lions in africa"
docker compose exec lucene python3 src/lucene/search.py "diet:carnivore AND status:EN"
docker compose exec lucene python3 src/lucene/search.py "family:Felidae NOT status:LC"
docker compose exec lucene python3 src/lucene/search.py '"tropical rainforest"'
docker compose exec lucene python3 src/lucene/search.py "cheeta~1"
docker compose exec lucene python3 src/lucene/search.py "family:Felidae" --year 1750-1800
docker compose exec lucene python3 src/lucene/search.py "source:wiki AND order:Carnivora"
```

| typ | dopyt | ako to Lucene rozparsuje |
|---|---|---|
| fulltext, viac polí s váhami | `lions in africa` | `+(wiki_title:lion^3 common_name:lion^3 scientific_name_text:lion^2 lead:lion^2 text:lion) +(... africa ...)` |
| Boolean AND | `diet:carnivore AND status:EN` | `+diet:carnivore +status:EN` |
| Boolean NOT | `family:Felidae NOT status:LC` | `+family:Felidae -status:LC` |
| Phrase | `"tropical rainforest"` | `text:"tropic rainforest"`, slová vedľa seba |
| Fuzzy | `cheeta~1` | `text:cheeta~1`, editačná vzdialenosť 1 |
| Range | `family:Felidae --year 1750-1800` | `+family:Felidae +year:[1750 TO 1800]` |

Holé slovo ide od 5. konzultácie do piatich polí s váhami (`MultiFieldQueryParser`): `wiki_title`, `common_name` 3, `scientific_name_text`, `lead` 2, `text` 1, a každé slovo dopytu musí sedieť (AND). Dôvod: nad 291 917 dokumentmi, kde väčšina sú krátke wiki stuby, BM25 normalizácia dĺžky uprednostnila trojvetový článok komára pred účtom vtákopyska. Zásah v názve alebo v prvej vete váži viac než zásah hocikde v dlhom texte. Pôvodné správanie (len `text`, OR) ostáva ako `--fields text --op or`.

## 5. Vyhodnotenie a porovnanie

### Starý vs. nový index: kvalita a typy dopytov

Starý index: vlastný invertovaný index z prvej časti, TF-IDF, jedno textové pole, 4 239 dokumentov. Nový: Lucene, BM25, polia, 291 917 dokumentov. Rovnaké dopyty, prvých päť výsledkov.

**`lions in africa`**: starý index váži slovo „lion“ a vracia uškatce (Steller sea lion, New Zealand sea lion), nový vracia leva, byvola, leoparda, hyenu, africkú savanu. BM25 saturuje TF, dokumenty s oboma slovami vyhrávajú.

**`carnivore endangered`**, v Lucene `diet:carnivore AND status:EN`: starý index hľadá slovo „endangered“ v texte, prvý výsledok má status Vulnerable. Nový filtruje presne po poliach, všetkých 283 výsledkov má `status:EN` a `diet:carnivore`.

**`"tropical rainforest"`**: starý index nepozná frázu, stačí mu jedno zo slov (Green Vine Snake, len rainforest). Lucene vyžaduje obe slová vedľa seba.

**`cheeta` s preklepom**: starý index nič, `cheeta~1` nájde geparda a ďalej gazely, kde sa gepard spomína.

**`Felidae`**, v Lucene `family:Felidae`: starý index nájde dokumenty, kde sa slovo Felidae vyskytuje v texte (predátor, hostiteľ parazita), ani jedna mačka v prvej päťke. Nový vráti presne 41 druhov čeľade.

Filter, fráza, fuzzy a rozsah starý index nevie vôbec.

### Starý vs. nový index: meranie

Zlatý štandard podľa prednášky: Google obmedzený na naše dve domény (`site:animaldiversity.org OR site:en.wikipedia.org`), prvých 10 výsledkov, z nich len stránky o jednom druhu alebo poddruhu (zoznamy, čeľade a pojmové články ako „Monotreme“ nemôžu byť v indexe druhov). Päť dopytov z prvej konzultácie.

| dopyt | relevantné stránky (Google, len druhy) |
|---|---|
| yellow parrot australia | Pale-headed rosella, Yellow-crested cockatoo, Orange-bellied parrot, Regent parrot, Crimson rosella, Australian ringneck, Eastern rosella, Rainbow lorikeet, Golden-shouldered parrot (9) |
| carnivore africa endangered | ADW účty: Genetta tigrina, Cryptoprocta ferox, Canis simensis, Gyps rueppellii, Propithecus candidus, Eupleres goudotii, Mungotictis decemlineata, Necrosyrtes monachus, Lycaon pictus (9) |
| hibernates during winter | žiadna stránka druhu; všetkých 10 výsledkov sú pojmové články (Hibernation, Winter rest, Torpor, Hibernaculum, Overwintering...) (0) |
| nocturnal desert rodent | Cairo spiny mouse, Jaculus blanfordi, Allactaga euphratica, Jaculus jaculus, Desert woodrat, Arizona pocket mouse, Peromyscus eremicus, Pale kangaroo mouse (8) |
| mammal that lays eggs | Platypus (1) |
| Panthera leo | Lion a ADW účet Panthera leo (ten istý dokument), Panthera leo leo, American lion, Panthera fossilis, Leopard (5) |

Zoznamy overené v prehliadači 29.11.2026. Dopyt „hibernates during winter“ nemá v zlatom štandarde nič, preto je mimo metrík (delilo by sa nulou); v porovnaní s Google a ADW nižšie ostáva. Namiesto neho je v metrikách šiesty dopyt z prvej konzultácie, „Panthera leo“ (presné vedecké meno). Metriky sú teda cez 5 dopytov, 32 relevantných dokumentov, všetky sú v indexe.

Tri systémy: `old` = index z prvej časti (TF-IDF, 4 239 dokumentov), `k4` = nový Lucene index s dopytom ako na 4. konzultácii (len pole `text`, OR), `new` = ten istý index, 5 polí s váhami, AND. Každý dopyt spustený s `--top-k 50`, výstup uložený (`data/eval/runs/`), metriky počíta `src/evaluate.py`.

Metriky: P@10 (relevantné v prvých 10 / 10), R@10 (relevantné v prvých 10 / počet relevantných v zlatom štandarde), AP (priemer precision na pozíciách relevantných dokumentov v 50, nenájdený prispieva 0), MAP (priemer AP cez 5 dopytov so zlatým zoznamom), 11-bodová interpolovaná precision (pre recall 0,0 až 1,0 najlepšia precision pri aspoň takom recalle, priemer cez dopyty).

| dopyt | systém | P@10 | R@10 | AP | zásahy v top 10 |
|---|---|---|---|---|---|
| yellow parrot australia | old | 0.00 | 0.00 | 0.00 | `----------` |
| yellow parrot australia | k4 | 0.00 | 0.00 | 0.04 | `----------` |
| yellow parrot australia | new | 0.10 | 0.11 | 0.18 | `--+-------` |
| carnivore africa endangered | old | 0.00 | 0.00 | 0.01 | `----------` |
| carnivore africa endangered | k4 | 0.00 | 0.00 | 0.00 | `----------` |
| carnivore africa endangered | new | 0.10 | 0.11 | 0.10 | `-+--------` |
| nocturnal desert rodent | old | 0.00 | 0.00 | 0.00 | `----------` |
| nocturnal desert rodent | k4 | 0.00 | 0.00 | 0.00 | `----------` |
| nocturnal desert rodent | new | 0.10 | 0.12 | 0.13 | `--+-------` |
| mammal that lays eggs | old | 0.00 | 0.00 | 0.00 | `----------` |
| mammal that lays eggs | k4 | 0.00 | 0.00 | 0.00 | `----------` |
| mammal that lays eggs | new | 0.10 | 1.00 | 1.00 | `+---------` |
| Panthera leo | old | 0.20 | 0.40 | 0.40 | `++--------` |
| Panthera leo | k4 | 0.10 | 0.20 | 0.15 | `--+-------` |
| Panthera leo | new | 0.40 | 0.80 | 0.54 | `+--+----++` |

| systém | MAP |
|---|---|
| old | 0.082 |
| k4 | 0.038 |
| new | 0.390 |

Príklad výpočtu, „yellow parrot australia“, systém `new`, zlatý štandard 9 stránok, v 50 výsledkoch je 8 z nich na pozíciách 3, 12, 13, 26, 28, 29, 35, 45. P@10 = 1/10, R@10 = 1/9, AP = (1/3 + 2/12 + 3/13 + 4/26 + 5/28 + 6/29 + 7/35 + 8/45) / 9 = 0,18. Pre 11 bodov: recall po zásahoch 0,11 … 0,89, pre každú úroveň X max precision z riadkov s recallom ≥ X, od 0,9 nula (jedna stránka nenájdená).

11-bodová interpolovaná precision, priemer cez 5 dopytov:

| recall | old | k4 | new |
|---|---|---|---|
| 0.0 | 0.21 | 0.09 | 0.63 |
| 0.1 | 0.21 | 0.09 | 0.63 |
| 0.2 | 0.21 | 0.09 | 0.52 |
| 0.3 | 0.20 | 0.06 | 0.42 |
| 0.4 | 0.20 | 0.06 | 0.39 |
| 0.5 | 0.00 | 0.03 | 0.36 |
| 0.6 | 0.00 | 0.03 | 0.36 |
| 0.7 | 0.00 | 0.02 | 0.33 |
| 0.8 | 0.00 | 0.02 | 0.33 |
| 0.9 | 0.00 | 0.00 | 0.29 |
| 1.0 | 0.00 | 0.00 | 0.29 |

![PR krivka](docs/pr_curve.png)

- Starý index má dva stropy. Papagáje z prvého dopytu v ADW väčšinou nie sú, nemá ich ako nájsť. Pri „carnivore africa endangered“ sú všetky zlaté stránky ADW účty a starý index ich má, ale dve nájdené radí až na 40. a 48. miesto.
- Lucene s pôvodným dopytom (`k4`) je nad veľkým indexom horší než starý index (MAP 0,038 oproti 0,082). Rozhodol dopyt „Panthera leo“: starý index má leoparda a leva na 1. a 2. mieste, `k4` dáva pred ne krátke wiki stuby vyhynutých druhov rodu Panthera. Väčší index sám o sebe uškodil: jedno pole, OR, krátke dokumenty vyhrávajú nad dlhými účtami.
- Päť polí s váhami a AND dáva MAP 0,390 a ako jediný systém dosiahne recall 1,0. Pri „mammal that lays eggs“ je vtákopysk prvý, AP 1,0; P@10 je 0,1 len preto, že zlatý štandard má jednu položku.
- Slabina `new`: pri „Panthera leo“ je ADW účet leva až deviaty, pred ním sú wiki stránky poddruhov, ktoré majú obe slová v krátkom názve. Riešením by bola vyššia váha pre presnú zhodu mena alebo pre `source:adw`.
- Zlatý štandard z Google je prísny: Google radí podľa popularity, my podľa slov. Superb parrot je pre textový systém správna odpoveď na „yellow parrot australia“, Google ho v prvej desiatke nemá.

### Rýchlosť

Čas jedného dopytu, nový proces na každý dopyt (starý: `uv run` načíta index z disku; nový: `docker exec` naštartuje JVM), obe strany studený štart.

| dopyt | old (s) | new (s) |
|---|---|---|
| yellow parrot australia | 0.31 | 0.49 |
| carnivore africa endangered | 0.17 | 0.43 |
| hibernates during winter | 0.21 | 0.47 |
| nocturnal desert rodent | 0.18 | 0.43 |
| mammal that lays eggs | 0.18 | 0.47 |
| Panthera leo | 0.20 | 0.47 |

Starý index má 4 239 dokumentov v troch súboroch, nový 291 917 v Lucene segmentoch. Rozdiel je štart JVM, samotný dopyt v Lucene trvá jednotky milisekúnd. Budovanie: starý 1,5 s, nový 25 s.

### Naše riešenie vs. Google a vyhľadávanie ADW

Päť voľných textových dopytov z prvej konzultácie, prvých 5 výsledkov. Google obmedzený na obe domény, len stránky druhov. ADW: pole Search na animaldiversity.org, odpísané ručne 29.11.2026.

| dopyt | náš index (new) | Google | ADW search |
|---|---|---|---|
| yellow parrot australia | Yellow-fronted parrot, Superb parrot, Regent parrot, Ground parrot, Mulga parrot | Pale-headed rosella, Yellow-crested cockatoo, Orange-bellied parrot, Regent parrot, Crimson rosella | eclectus parrot, budgerigar, palm cockatoo, cockatiel (len 4 výsledky) |
| carnivore africa endangered | Long-fingered bat, Ethiopian wolf, Desert monitor, Red steenbras, Geometric tortoise | Genetta tigrina (cape genet), Cryptoprocta ferox (fossa), Canis simensis (Ethiopian wolf), Gyps rueppellii (Rüppell's vulture), Propithecus candidus (silky sifaka) | Carnivora (rad), tongueworm (parazit), four-toed sengi, yellowbelly sea snake, leopard (asi 85 výsledkov) |
| hibernates during winter | Himalayan brown bear, Small tortoiseshell, Northern yellow bat, Pool frog, Common raccoon dog | žiadny druh: Hibernation, Winter rest, Torpor, Hibernaculum, Overwintering | Columbian ground squirrel, Indiana bat, woodland dormouse, Uinta ground squirrel, Olympic marmot |
| nocturnal desert rodent | Desert pygmy mouse, Desert dormouse, Desert woodrat, Desert hedgehog, Desert pocket mouse | Cairo spiny mouse, Jaculus blanfordi, Allactaga euphratica, Jaculus jaculus, Desert woodrat | Noctua pronuba (mora), Bobrinski's jerboa, fat-tailed gerbil, Goldman's woodrat, small five-toed jerboa |
| mammal that lays eggs | Platypus, Ixodes ricinus, Long-crested eagle, Short-beaked echidna, Boat-billed heron | Platypus (jediná stránka druhu; ostatné Monotreme, Echidna, Oviparity) | Mammalia (trieda), greater honeyguide (vták), Prototheria (podtrieda), Culex tarsalis (komár), Hypoderma lineatum (mucha) |

Google radí podľa pojmov a popularity: na „mammal that lays eggs“ dá Monotreme a Platypus, na „hibernates during winter“ len pojmové články a žiadne zviera. My hľadáme slová. Tam, kde sú slová dopytu v názve alebo v prvej vete (desert woodrat, platypus, Ethiopian wolf), sa zhodneme.

Vyhľadávanie ADW sa správa ako náš `k4`: hľadá slová kdekoľvek v texte, stačí jedno (OR), stemuje. Pri „hibernates during winter“ je výborné, slová sú špecifické; tu je doménové vyhľadávanie lepšie než Google obmedzený na doménu. Pri „carnivore africa endangered“ je prvý rad Carnivora a druhý parazit, pri „mammal that lays eggs“ trieda Mammalia, vták, komár a mucha, vtákopysk v prvých 10 nie je. ADW vracia aj stránky radov a tried, náš index má len druhy. Papagáje: ADW má pre dopyt len 4 druhy, všetky sú aj u nás, ale náš index ich dal až za 20. miesto, lebo 287 tisíc wiki stránok papagájov má slová dopytu v názve.

## 6. GitHub a ZIP

- Repozitár: https://github.com/JozefZiduliak/vinf, tag `v0.8.2`.
- ZIP: `git archive --format=zip -o vinf-v0.8.2.zip v0.8.2` (bez `data/`, tá je git-ignored; dump, parquety a index sa dajú zreprodukovať príkazmi v `README.md`).
- Spustenie celej pipeline a všetkých dopytov: `README.md`, sekcie Stage 2, Stage 3, Evaluation.
