"""Last Spark job: one JSONL row per animal for the Lucene builder.

Two kinds of rows, told apart by `source`:
  adw   the 4 239 ADW accounts, wiki fields attached where the join found a page
  wiki  every other Wikipedia species page whose taxonomy chain ends in Animalia

    docker compose exec spark spark-submit --driver-memory 3g src/spark/export_lucene.py
"""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from src.spark.join import ADW_STATUS_CODE, WIKI_COLS
from src.spark.session import get_spark

ANIMALS = "data/animals.jsonl"
JOINED = "data/wiki/joined.parquet"
SPECIES = "data/wiki/species.parquet"
RANKS = "data/wiki/ranks.parquet"
OUTPUT = "data/lucene/input.json"


def adw_rows(spark) -> DataFrame:
    animals = spark.read.json(ANIMALS)
    wiki = spark.read.parquet(JOINED).select("slug", *WIKI_COLS, "match")
    out = animals.join(wiki, "slug", "left")  # 59 without a page keep null wiki fields

    # one IUCN code per animal: wiki value is newer, ADW fills the gaps
    adw_code = F.create_map(*[F.lit(x) for kv in ADW_STATUS_CODE.items() for x in kv])
    out = out.withColumn(
        "status",
        F.coalesce(F.nullif("wiki_status", F.lit("")), adw_code[F.col("conservation_status")]),
    )
    return out.withColumn("source", F.lit("adw"))


def wiki_rows(spark, covered: DataFrame) -> DataFrame:
    """Wikipedia animals that have no ADW account, in the shape of an ADW row."""
    # species.parquet also carries the old regnum/lead guess of the kingdom; the
    # walked chain in ranks.parquet replaces it, so take only the text fields here
    species = spark.read.parquet(SPECIES).select(
        "title", "taxon", "status", "status_system", "authority", "lead", "wiki_text"
    )
    ranks = spark.read.parquet(RANKS).select(
        "title", "kingdom", "class", "order", "family", "genus"
    )
    wiki = (
        species.join(ranks, "title")
        .filter(F.col("kingdom") == "Animalia")
        # species and subspecies only: genus, family and class pages ("Mammalia")
        # have a taxobox too, but they are not the unit of this index
        .filter(F.col("taxon").rlike(r"^\S+ \S+"))
        .join(covered.select(F.col("wiki_title").alias("title")), "title", "left_anti")
    )
    # same struct as the ADW taxonomy column, so the two sides can be unioned
    taxonomy = F.struct(
        F.nullif("class", F.lit("")).alias("Class"),
        F.nullif("family", F.lit("")).alias("Family"),
        F.nullif("genus", F.lit("")).alias("Genus"),
        F.lit("Animalia").alias("Kingdom"),
        F.nullif("order", F.lit("")).alias("Order"),
        F.lit(None).cast("string").alias("Phylum"),
        F.lit(None).cast("string").alias("Subphylum"),
    )
    return wiki.select(
        F.regexp_replace("taxon", " ", "_").alias("slug"),
        F.col("taxon").alias("scientific_name"),
        F.col("title").alias("common_name"),
        taxonomy.alias("taxonomy"),
        F.col("wiki_text").alias("text"),
        F.col("title").alias("wiki_title"),
        "taxon",
        F.col("status").alias("wiki_status"),
        "status_system",
        "authority",
        "lead",
        F.nullif("status", F.lit("")).alias("status"),
        F.lit("wiki").alias("match"),
        F.lit("wiki").alias("source"),
    )


if __name__ == "__main__":
    spark = get_spark("export-lucene")

    adw = adw_rows(spark)
    wiki = wiki_rows(spark, spark.read.parquet(JOINED))
    # an ADW slug wins over a wiki page with the same scientific name
    wiki = wiki.join(adw.select("slug"), "slug", "left_anti").dropDuplicates(["slug"])
    out = adw.unionByName(wiki, allowMissingColumns=True)

    # one part file, nulls written explicitly so the Lucene builder sees every key
    out.coalesce(1).write.mode("overwrite").option("ignoreNullFields", False).json(
        OUTPUT
    )

    out = spark.read.json(OUTPUT)
    print("rows:", out.count())
    out.groupBy("source").count().show()
    print("with wiki page:", out.filter(F.col("wiki_title").isNotNull()).count())
    out.filter(F.col("source") == "wiki").select(
        "slug", "common_name", "taxonomy", "status", "authority"
    ).show(5, truncate=40)
    spark.stop()
