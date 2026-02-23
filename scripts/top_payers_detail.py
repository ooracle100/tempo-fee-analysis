# scripts/top_payers_detail.py
import pandas as pd
from collections import Counter
df = pd.read_csv("data/tempo_transactions_repaired.norm.csv", dtype=str)
top10 = pd.read_csv("data/charts/top_payers.csv", header=None).iloc[:,0].tolist()  # adjust if your file differs
out = []
for addr in top10:
    sel = df[df['from_address'].str.lower()==addr.lower()]
    tx_count = len(sel)
    # first 4 bytes (selector)
    sel['selector'] = sel['input_data'].fillna('0x').str[2:10].str.lower().fillna('')
    top_selectors = Counter(sel['selector']).most_common(10)
    is_contract = any(df['to_address'].str.lower()==addr.lower())  # simple heuristic
    out.append((addr, tx_count, top_selectors[:5], is_contract))
for row in out:
    print(row)

