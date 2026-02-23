#!/usr/bin/env python3
# scripts/fix_pie_labels.py
import pandas as pd
import matplotlib.pyplot as plt
import os

IN = "data/token_fee_summary.csv"
OUT_CSV = "data/token_fee_summary.named.csv"
OUT_PNG = "data/token_fee_share_named.png"

# map known tempo stable tokens to friendly names
NAME_MAP = {
    "0x20c0000000000000000000000000000000000000": "PathUSD",
    "0x20c0000000000000000000000000000000000001": "AlphaUSD",
    "0x20c0000000000000000000000000000000000002": "BetaUSD",
    "0x20c0000000000000000000000000000000000003": "ThetaUSD",
}

if not os.path.exists(IN):
    raise SystemExit(f"Input not found: {IN}")

# read the CSV robustly: if the addr is the index column (no header for index), pandas will have created a column name.
df = pd.read_csv(IN, dtype=str)

# find the address column: prefer fee_token_addr_norm, otherwise assume first column is the addr
addr_col = None
for c in ["fee_token_addr_norm", "fee_token_addr", "index", df.columns[0]]:
    if c in df.columns:
        addr_col = c
        break
if addr_col is None:
    # fallback: use the first column
    addr_col = df.columns[0]

# normalize
df['fee_token_addr_norm'] = df[addr_col].fillna('').astype(str).str.strip().str.lower()
# convert totals to numeric if present
if 'total_fee' in df.columns:
    df['total_fee_num'] = pd.to_numeric(df['total_fee'], errors='coerce').fillna(0.0)
else:
    # if the CSV was saved from a Series, it might have been written under a different column name; use the next numeric column
    numeric_cols = [c for c in df.columns if c not in ['fee_token_addr_norm'] and pd.api.types.is_numeric_dtype(df[c])]
    if numeric_cols:
        df['total_fee_num'] = pd.to_numeric(df[numeric_cols[0]], errors='coerce').fillna(0.0)
    else:
        # try to coerce any column that looks numeric
        for c in df.columns:
            if c == addr_col: 
                continue
            try:
                df['total_fee_num'] = pd.to_numeric(df[c], errors='coerce').fillna(0.0)
                break
            except Exception:
                pass
        if 'total_fee_num' not in df.columns:
            df['total_fee_num'] = 0.0

# map friendly names where possible
df['token_name'] = df['fee_token_addr_norm'].map(NAME_MAP).fillna(df['fee_token_addr_norm'])

# write named CSV
df.to_csv(OUT_CSV, index=False)
print(f"Wrote: {OUT_CSV}")

# Build pie for top 10 tokens
top = df.groupby(['token_name'], sort=False)['total_fee_num'].sum().sort_values(ascending=False).head(10)
if top.sum() <= 0:
    print("No numeric fee totals found to plot. CSV written; skipping PNG.")
else:
    fig, ax = plt.subplots(figsize=(8, 8))
    labels = top.index.tolist()
    values = top.values
    ax.pie(values, labels=labels, autopct='%1.1f%%')
    ax.set_title("Top 10 fee token share (named)")
    plt.tight_layout()
    plt.savefig(OUT_PNG, dpi=150)
    plt.close(fig)
    print(f"Wrote pie PNG: {OUT_PNG}")
