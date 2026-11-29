from pyspark.sql import functions as F

from src.spark.session import get_spark

SPECIES = "data/wiki/species.parquet"
TAXONOMY = "data/wiki/taxonomy.parquet"
OUTPUT = "data/wiki/ranks.parquet"

RANKS = {"regnum": "kingdom", "classis": "class", "ordo": "order", "familia": "family"}
MAX_HOPS = 80
CHECKPOINT_EVERY = 5


def clean(col):
    col = F.regexp_replace(col, r"<!--.*?-->", "")
    col = F.regexp_replace(col, r"\[\[([^\]|]*)(?:\|[^\]]*)?\]\]", "$1")
    col = F.regexp_replace(col, r"\}\}.*$", "")
    return F.regexp_replace(col, r"^\s+|\s+$", "")


if __name__ == "__main__":
    spark = get_spark("wiki-ranks")

    taxonomy = spark.read.parquet(TAXONOMY).select(
        F.col("taxon").alias("node"),
        F.nullif(clean("rank"), F.lit("")).alias("rank"),
        F.nullif(clean("parent"), F.lit("")).alias("parent"),
    )


    taxonomy = taxonomy.withColumn("base", F.regexp_replace("node", r"/.*$", ""))
    base_rank = taxonomy.select(
        F.col("node").alias("base"), F.col("rank").alias("base_rank")
    )
    taxonomy = (
        taxonomy.join(base_rank, "base", "left")
        .withColumn("rank", F.coalesce("rank", "base_rank"))
        .drop("base_rank")
    )


    state = spark.read.parquet(SPECIES).select(
        "title",
        "taxon",
        F.regexp_extract("taxon", r"^(\S+)", 1).alias("genus"),
    )
    state = state.withColumn("node", F.col("genus"))
    for col in RANKS.values():
        state = state.withColumn(col, F.lit(""))

    for hop in range(1, MAX_HOPS + 1):
        step = state.join(taxonomy, "node", "left")
        for rank, col in RANKS.items():
            step = step.withColumn(
                col, F.when(F.col("rank") == rank, F.col("base")).otherwise(F.col(col))
            )

        state = step.withColumn(
            "node", F.when(F.col("rank") == "regnum", None).otherwise(F.col("parent"))
        ).drop("rank", "parent", "base")
        if hop % CHECKPOINT_EVERY == 0:
            state = state.localCheckpoint()
        open_chains = state.filter(F.col("node").isNotNull()).count()
        print(f"hop {hop}: {open_chains} chains still open")
        if open_chains == 0:
            break

    ranks = state.select("title", "taxon", *RANKS.values(), "genus")
    ranks.write.mode("overwrite").parquet(OUTPUT)

    ranks = spark.read.parquet(OUTPUT)
    print("species:", ranks.count())
    for col in RANKS.values():
        print(f"{col:8s} {ranks.filter(F.col(col) != '').count()}")
    ranks.groupBy("kingdom").count().orderBy(F.desc("count")).show(10)
    ranks.filter(F.col("title").isin("Lion", "Aardvark", "Colorado potato beetle")).show(
        truncate=False
    )
    spark.stop()
