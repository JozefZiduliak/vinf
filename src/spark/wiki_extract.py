import sys

from pyspark.sql import functions as F

from src.spark.session import get_spark

DEV_PATH = "data/wiki/dump/enwiki-20261001-pages-articles1.xml-p1p41242.bz2"


def field_re(name: str) -> str:
    """Value of an infobox line '| <name> = ...', up to the first <, {, | or end of line."""
    return rf"(?m)^\s*\|\s*{name}\s*=\s*([^<{{|\n]+)"


# (?i): template names are case-insensitive on Wikipedia, {{speciesbox}} is common
TAXOBOX_RE = r"(?i)\{\{\s*(Speciesbox|Taxobox|Automatic taxobox|Subspeciesbox)"
TAXON_RE = field_re("taxon")
BINOMIAL_RE = field_re("binomial")  # old {{Taxobox}} pages
TRINOMIAL_RE = field_re("trinomial")  # old {{Taxobox}} subspecies pages
GENUS_RE = field_re("genus")
SPECIES_FIELD_RE = field_re("species")
SUBSPECIES_RE = field_re(
    "subspecies"
)  # {{Subspeciesbox}}: genus + species + subspecies
ABBREVIATED_GENUS_RE = r"^[A-Z][a-z]?\.\s*"  # "P. leo" -> "leo"
STATUS_RE = field_re("status")
STATUS_SYSTEM_RE = field_re("status_system")
# ranks are written in the page only by the old {{Taxobox}}; {{Speciesbox}} pages
# take them from Template:Taxonomy/* pages, so these stay empty there
REGNUM_RE = field_re("regnum")
CLASSIS_RE = field_re("classis")
ORDO_RE = field_re("ordo")
FAMILIA_RE = field_re("familia")
# lead sentence fallback for the kingdom: "is a species of [[flowering plant]]"
PLANT_LEAD_RE = (
    r"(?i)\b(plants?|flowering|fungus|fungi|mushroom|lichen|moss|mosses|alga|algae"
    r"|fern|tree|shrub|grass|orchid|bacteri)"
)
ANIMAL_LEAD_RE = (
    r"(?i)\b(animal|mammal|bird|fish|insect|beetle|moth|butterfl|spider|snake|lizard"
    r"|frog|reptile|amphibian|rodent|bat|shark|crab|snail|worm|wasp|bee|ant|fly|flies)"
)
AUTHORITY_RE = r"(?m)^\s*\|\s*authority\s*=\s*(.*)$"
LEAD_RE = (
    r"(?m)^([A-Za-z][^\n]*'''[^\n]*)$"  # first prose line with bold = lead sentence
)

# wikitext cleanup, applied with regexp_replace (Java syntax: group reference is $1)
REF_RE = r"<ref[^>]*/>|<ref[^>]*>.*?</ref>"
PIPED_LINK_RE = r"\[\[[^\]|]*\|([^\]]*)\]\]"  # [[target|label]] -> label
PLAIN_LINK_RE = r"\[\[([^\]]*)\]\]"  # [[target]] -> target
TEMPLATE_RE = r"\{\{[^{}]*\}\}"  # {{...}} without nesting
QUOTES_RE = r"'{2,}"  # '' and ''' markup


def clean_name(col):
    """Scientific name fields: ''[[Panthera]]'' -> Panthera, '''''P. leo''''' -> P. leo."""
    col = F.regexp_replace(col, PIPED_LINK_RE, "$1")
    col = F.regexp_replace(col, PLAIN_LINK_RE, "$1")
    col = F.regexp_replace(col, QUOTES_RE, "")
    col = F.regexp_replace(col, r"\s*\([^)]*\)", "")  # "Donax (bivalve)" -> "Donax"
    return F.trim(col)


def clean_wikitext(col):
    col = F.regexp_replace(col, REF_RE, "")
    col = F.regexp_replace(col, TEMPLATE_RE, "")
    col = F.regexp_replace(col, PIPED_LINK_RE, "$1")
    col = F.regexp_replace(col, PLAIN_LINK_RE, "$1")
    col = F.regexp_replace(col, QUOTES_RE, "")
    col = F.regexp_replace(
        col, r"\(\s*[;,]\s*", "("
    )  # "(; Orycteropus afer)" after a dropped {{IPAc-en}}
    return F.trim(col)


def clean_article(col):
    """Whole article to plain text: drop infobox and other templates, files,
    categories, refs, comments, headings and tables, then unwrap links."""
    for _ in range(3):  # TEMPLATE_RE has no nesting, three passes peel {{a|{{b}}}}
        col = F.regexp_replace(col, TEMPLATE_RE, "")
    col = F.regexp_replace(col, r"(?s)<!--.*?-->", "")
    col = F.regexp_replace(col, r"(?s)\{\|.*?\|\}", "")  # tables
    col = F.regexp_replace(col, r"\[\[(?:File|Image|Category):[^\]]*\]\]", "")
    col = F.regexp_replace(col, r"(?m)^=+\s*(.*?)\s*=+$", "$1")  # == Heading ==
    col = clean_wikitext(col)
    col = F.regexp_replace(col, r"<[^>]+>", " ")  # leftover html tags
    return F.trim(F.regexp_replace(col, r"\s+", " "))


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DEV_PATH
    spark = get_spark("vinf-project")

    pages = spark.read.format("xml").option("rowTag", "page").load(path)

    articles = pages.filter(F.col("ns") == 0).select(
        F.col("title"),
        F.col("redirect._title").alias("redirect_to"),
        F.col("revision.text._VALUE").alias("text"),
    )

    redirects = articles.filter(F.col("redirect_to").isNotNull()).select(
        "title", F.col("redirect_to").alias("target")
    )

    species = articles.filter(
        F.col("redirect_to").isNull() & F.col("text").rlike(TAXOBOX_RE)
    )

    species = (
        species.withColumn("taxon", clean_name(F.regexp_extract("text", TAXON_RE, 1)))
        .withColumn("binomial", clean_name(F.regexp_extract("text", BINOMIAL_RE, 1)))
        .withColumn("trinomial", clean_name(F.regexp_extract("text", TRINOMIAL_RE, 1)))
        .withColumn("genus", clean_name(F.regexp_extract("text", GENUS_RE, 1)))
        .withColumn(
            "subspecies", clean_name(F.regexp_extract("text", SUBSPECIES_RE, 1))
        )
        .withColumn(
            "species_epithet",
            F.regexp_replace(
                clean_name(F.regexp_extract("text", SPECIES_FIELD_RE, 1)),
                ABBREVIATED_GENUS_RE,
                "",
            ),
        )
        .withColumn("status", F.trim(F.regexp_extract("text", STATUS_RE, 1)))
        .withColumn(
            "status_system", F.trim(F.regexp_extract("text", STATUS_SYSTEM_RE, 1))
        )
        .withColumn("regnum", clean_name(F.regexp_extract("text", REGNUM_RE, 1)))
        .withColumn("classis", clean_name(F.regexp_extract("text", CLASSIS_RE, 1)))
        .withColumn("ordo", clean_name(F.regexp_extract("text", ORDO_RE, 1)))
        .withColumn("familia", clean_name(F.regexp_extract("text", FAMILIA_RE, 1)))
    )

    # subspecies pages need the three-word name, otherwise "Caucasian moose" and
    # "Moose" both become "Alces alces" and the join cannot tell them apart
    species = species.withColumn(
        "taxon",
        F.when(F.col("taxon") != "", F.col("taxon"))
        .when(F.col("trinomial") != "", F.col("trinomial"))
        .when(F.col("binomial") != "", F.col("binomial"))
        # concat_ws skips NULL but not "", so trim the trailing space when
        # species or subspecies is empty ("Ursus arctos " -> "Ursus arctos")
        .otherwise(F.trim(F.concat_ws(" ", "genus", "species_epithet", "subspecies"))),
    )

    species = species.withColumn(
        "authority", clean_wikitext(F.regexp_extract("text", AUTHORITY_RE, 1))
    ).withColumn("lead", clean_wikitext(F.regexp_extract("text", LEAD_RE, 1)))

    # kingdom: the old {{Taxobox}} says it; otherwise guess from the lead sentence
    species = species.withColumn(
        "kingdom",
        F.when(F.col("regnum") != "", F.col("regnum"))
        .when(F.col("lead").rlike(PLANT_LEAD_RE), F.lit("Plantae?"))
        .when(F.col("lead").rlike(ANIMAL_LEAD_RE), F.lit("Animalia?"))
        .otherwise(F.lit("")),
    )
    species = species.withColumn("wiki_text", clean_article(F.col("text")))

    redirects.write.mode("overwrite").parquet("data/wiki/redirects.parquet")
    species.select(
        "title",
        "taxon",
        "status",
        "status_system",
        "authority",
        "lead",
        "regnum",
        "classis",
        "ordo",
        "familia",
        "kingdom",
        "wiki_text",
    ).write.mode("overwrite").parquet("data/wiki/species.parquet")

    # stats from the written parquet: fast, no second pass over the dump
    redirects = spark.read.parquet("data/wiki/redirects.parquet")
    species = spark.read.parquet("data/wiki/species.parquet")
    print("redirects:", redirects.count(), "species:", species.count())
    print("empty taxon:", species.filter(F.col("taxon") == "").count())
    print(
        "binomial:",
        species.filter(F.col("taxon").rlike(r"^[A-Z][a-z]+ [a-z]+$")).count(),
    )
    for col in ("regnum", "classis", "ordo", "familia"):
        print(f"{col}:", species.filter(F.col(col) != "").count())
    species.groupBy("kingdom").count().orderBy(F.desc("count")).show(10)
    species.filter(F.col("title") == "Lion").show(vertical=True, truncate=120)

    spark.stop()
