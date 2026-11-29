# pyright: reportMissingImports=false  (PyLucene exists only inside the container)
"""Query the Lucene index. Runs inside the lucene container:

docker compose exec lucene python3 src/lucene/search.py "lions in africa"
docker compose exec lucene python3 src/lucene/search.py "diet:carnivore AND status:EN"
docker compose exec lucene python3 src/lucene/search.py '"tropical rainforest"'
docker compose exec lucene python3 src/lucene/search.py "cheeta~"
docker compose exec lucene python3 src/lucene/search.py "family:Felidae" --year 1750-1800
"""

import argparse

import lucene
from java.lang import Float
from java.nio.file import Paths
from java.util import HashMap
from org.apache.lucene.analysis.core import KeywordAnalyzer
from org.apache.lucene.analysis.en import EnglishAnalyzer
from org.apache.lucene.analysis.miscellaneous import PerFieldAnalyzerWrapper
from org.apache.lucene.document import IntPoint
from org.apache.lucene.index import DirectoryReader
from org.apache.lucene.queryparser.classic import MultiFieldQueryParser, QueryParser
from org.apache.lucene.search import BooleanClause, BooleanQuery, IndexSearcher
from org.apache.lucene.store import FSDirectory

INDEX = "data/lucene/index"
DEFAULT_FIELD = "text"  # "lion" alone searches the full text
# K5 tuning: a bare word searches several fields, a hit in the name or in the
# lead sentence counts more than one somewhere in a long article
BOOSTS = {"wiki_title": 3.0, "common_name": 3.0, "scientific_name_text": 2.0, "lead": 2.0, "text": 1.0}
# StringFields hold one exact token, the query side must not stem or lowercase them
EXACT = [
    "slug",
    "scientific_name",
    "status",
    "class",
    "order",
    "family",
    "genus",
    "range",
    "habitat",
    "diet",
    "source",
]


def query_analyzer():
    """EnglishAnalyzer for text fields, KeywordAnalyzer for the exact ones."""
    per_field = HashMap()
    for name in EXACT:
        per_field.put(name, KeywordAnalyzer())
    return PerFieldAnalyzerWrapper(EnglishAnalyzer(), per_field)


def build_query(text: str, year: str | None, fields: list[str], op: str):
    # QueryParser syntax: AND OR NOT, field:value, "phrase", fuzzy~, (grouping)
    if fields == [DEFAULT_FIELD]:
        parser = QueryParser(DEFAULT_FIELD, query_analyzer())
    else:
        boosts = HashMap()
        for name in fields:
            boosts.put(name, Float(BOOSTS.get(name, 1.0)))
        parser = MultiFieldQueryParser(fields, query_analyzer(), boosts)
    # AND: every query word must appear (in any of the fields); OR: any word
    parser.setDefaultOperator(QueryParser.Operator.AND if op == "and" else QueryParser.Operator.OR)
    # PyLucene: MultiFieldQueryParser's static parse() overloads hide the
    # instance method, so the instance is passed explicitly
    query = MultiFieldQueryParser.parse(parser, text)
    if year is None:
        return query
    lo, hi = (int(y) for y in year.split("-"))
    lo, hi = min(lo, hi), max(lo, hi)  # "1800-1750" would be an empty interval
    both = BooleanQuery.Builder()
    both.add(query, BooleanClause.Occur.MUST)
    both.add(IntPoint.newRangeQuery("year", lo, hi), BooleanClause.Occur.MUST)
    return both.build()


def search(query, top_k: int) -> list[tuple[float, dict]]:
    reader = DirectoryReader.open(FSDirectory.open(Paths.get(INDEX)))
    searcher = IndexSearcher(reader)  # BM25 by default
    stored = searcher.storedFields()
    rows = []
    for hit in searcher.search(query, top_k).scoreDocs:
        doc = stored.document(hit.doc)
        rows.append(
            (
                hit.score,
                {
                    name: doc.get(name)
                    for name in ("slug", "common_name", "order", "family", "status", "year", "source")
                },
            )
        )
    reader.close()
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--top-k", type=int, default=10)
    ap.add_argument("--year", help="range on the description year, e.g. 1750-1800")
    ap.add_argument(
        "--fields",
        default=",".join(BOOSTS),
        help="fields a bare word searches, comma separated (K4 behaviour: --fields text)",
    )
    ap.add_argument("--op", choices=["and", "or"], default="and", help="default operator between words")
    args = ap.parse_args()

    lucene.initVM()
    query = build_query(args.query, args.year, args.fields.split(","), args.op)
    print("parsed:", query.toString())
    for score, d in search(query, args.top_k):
        print(
            f"{score:.4f}  {d['slug']:28s} {d['common_name'] or '-':26s} "
            f"{d['order'] or '-'}/{d['family'] or '-':14s} {d['status'] or '-':4s} {d['year'] or '-':5s} {d['source']}"
        )
