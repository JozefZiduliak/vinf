#!/usr/bin/env bash
# Run every gold query against the old (Stage 1, TF-IDF) and the new (Lucene,
# BM25) index, keep the top 50 slugs per query and the wall time of each call.
#   old: uv run dev search            (loads data/index on every call)
#   new: docker compose exec lucene   (starts a JVM on every call)
# Both times are cold, one process per query, so they compare like for like.
set -euo pipefail
cd "$(dirname "$0")/.."

TOP=50
mkdir -p data/eval/runs/old data/eval/runs/new
printf 'system\tquery\tseconds\n' > data/eval/timing.tsv

now() { perl -MTime::HiRes=time -e 'printf "%.3f", time'; }

# slug, wiki title, scientific name, source of every indexed document: the
# evaluator maps gold entries (titles) to slugs through this table
python3 -c '
import glob, json
with open("data/eval/titles.tsv", "w") as out:
    for line in open(glob.glob("data/lucene/input.json/part-*.json")[0]):
        r = json.loads(line)
        cells = (r["slug"], r.get("wiki_title") or "", r["scientific_name"], r["source"])
        out.write("\t".join(c.replace("\t", " ") for c in cells) + "\n")
'

python3 -c '
import json
for qid, q in json.load(open("data/eval/gold.json")).items():
    if not qid.startswith("_"):
        print(qid + "\t" + q["query"])
' | while IFS=$'\t' read -r qid query; do
    t0=$(now)
    # </dev/null: neither command may eat the loop's stdin (the query list)
    uv run --quiet dev search "$query" --top-k $TOP </dev/null \
        | awk '/^[0-9]/ {print $2}' > "data/eval/runs/old/$qid.txt"
    t1=$(now)
    docker compose exec -T lucene python3 src/lucene/search.py "$query" --top-k $TOP </dev/null 2>/dev/null \
        | awk '/^[0-9]/ {print $2}' > "data/eval/runs/new/$qid.txt"
    t2=$(now)
    # K4 behaviour: full text only, any term may match
    mkdir -p data/eval/runs/k4
    docker compose exec -T lucene python3 src/lucene/search.py "$query" --top-k $TOP --fields text --op or </dev/null 2>/dev/null \
        | awk '/^[0-9]/ {print $2}' > "data/eval/runs/k4/$qid.txt"
    printf 'old\t%s\t%s\n' "$qid" "$(echo "$t1 - $t0" | bc)" >> data/eval/timing.tsv
    printf 'new\t%s\t%s\n' "$qid" "$(echo "$t2 - $t1" | bc)" >> data/eval/timing.tsv
    echo "$qid done: old $(wc -l < data/eval/runs/old/$qid.txt) new $(wc -l < data/eval/runs/new/$qid.txt) k4 $(wc -l < data/eval/runs/k4/$qid.txt)"
done
