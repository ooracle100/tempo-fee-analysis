#!/usr/bin/env python3
# unify_by_txhash.py
# Reads tempo_transactions_raw.copy.csv and writes tempo_transactions_raw.unified.csv
# Keeps, per tx_hash (col index 3), the row with the most fields.

import csv
from collections import defaultdict
import sys
import os

INPUT = "./data/tempo_transactions_raw.copy.csv"
OUT = "./data/tempo_transactions_raw.unified.csv"

if not os.path.exists(INPUT):
    print("Input not found:", INPUT)
    sys.exit(1)

# store best row per tx_hash
best = {}          # tx_hash -> (num_fields, row_list)
counts = defaultdict(int)

with open(INPUT, "r", newline="", encoding="utf-8") as f:
    reader = csv.reader(f)
    try:
        header = next(reader)
    except StopIteration:
        print("Empty file")
        sys.exit(1)

    header_fields = len(header)
    print(f"Source header fields: {header_fields}")
    # we'll treat header as data only if its tx_hash position exists; but we use rows as authoritative
    line_no = 1
    for row in reader:
        line_no += 1
        n = len(row)
        counts[n] += 1

        # guard: skip rows too short to have tx_hash at index 3
        if n <= 3:
            continue

        tx_hash = row[3].strip()
        if not tx_hash:
            continue

        prev = best.get(tx_hash)
        if prev is None or n > prev[0]:
            # keep this row as best (more fields)
            best[tx_hash] = (n, row)

# If we kept nothing, abort
if not best:
    print("No rows recovered.")
    sys.exit(1)

# Determine max fields among best rows
max_fields = max(n for n, r in best.values())
print(f"Recovered {len(best):,} unique txs. Max fields in best rows = {max_fields}")
print("Field-count distribution (source):")
for k in sorted(counts.keys(), reverse=True):
    print(f"  {counts[k]:6d} rows have {k} fields")

# Build generated header col_0...col_{max_fields-1}
gen_header = [f"col_{i}" for i in range(max_fields)]

# Write unified CSV — pad rows shorter than max_fields with empty strings
with open(OUT, "w", newline="", encoding="utf-8") as fout:
    writer = csv.writer(fout)
    writer.writerow(gen_header)
    written = 0
    for tx_hash, (n, row) in best.items():
        if len(row) < max_fields:
            row = row + [""] * (max_fields - len(row))
        else:
            # if row longer (shouldn't be), truncate
            row = row[:max_fields]
        writer.writerow(row)
        written += 1

print(f"Wrote unified CSV: {OUT} ({written:,} rows)")
