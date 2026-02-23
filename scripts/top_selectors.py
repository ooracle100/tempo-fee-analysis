# scripts/top_selectors.py
import pandas as pd
from collections import Counter
df = pd.read_csv("data/tempo_transactions_repaired.norm.csv", dtype=str)
sel = df['input_data'].fillna('0x').str[2:10].str.lower()
counts = sel.value_counts().head(40)
# map common selectors
known = {'a9059cbb':'transfer', '23b872dd':'transferFrom', '095ea7b3':'approve'}
print(counts.head(20).to_string())
print("Known examples:", known)

