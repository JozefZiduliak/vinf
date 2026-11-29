import sys

from pyspark.sql import functions as F

from src.spark.session import get_spark
from src.spark.wiki_extract import DEV_PATH

OUTPUT = "data/wiki/taxonomy.parquet"
TEMPLATE_NS = 10
PREFIX = "Template:Taxonomy/"


def template_field(name: str) -> str:
    """Value of '|name=...', up to the next |, the closing }} or end of line."""
    return rf"(?m)^\s*\|\s*{name}\s*=\s*([^|}}\n]*)"


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DEV_PATH
    spark = get_spark("taxonomy-extract")

    pages = spark.read.format("xml").option("rowTag", "page").load(path)
    templates = pages.filter(
        (F.col("ns") == TEMPLATE_NS) & F.col("title").startswith(PREFIX)
    ).select(
        F.expr(f"substring(title, {len(PREFIX) + 1})").alias("taxon"),
        F.col("revision.text._VALUE").alias("text"),
        F.regexp_replace(F.col("redirect._title"), f"^{PREFIX}", "").alias("redirect_to"),
    )

    taxonomy = templates.select(
        "taxon",
        F.trim(F.regexp_extract("text", template_field("rank"), 1)).alias("rank"),
        F.coalesce(
            F.col("redirect_to"),
            F.trim(F.regexp_extract("text", template_field("parent"), 1)),
        ).alias("parent"),
    )
    taxonomy.write.mode("overwrite").parquet(OUTPUT)

    taxonomy = spark.read.parquet(OUTPUT)
    print("taxonomy templates:", taxonomy.count())
    print("empty parent:", taxonomy.filter(F.col("parent") == "").count())
    taxonomy.groupBy("rank").count().orderBy(F.desc("count")).show(15)
    taxonomy.filter(F.col("taxon").isin("Panthera", "Felidae", "Carnivora")).show()
    spark.stop()
