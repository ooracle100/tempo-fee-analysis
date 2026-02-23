# scripts/validator_distribution.py

import pandas as pd

PATH = "data/feemanager_views.csv"

fv = pd.read_csv(PATH, dtype=str)

# Ensure collected_int exists
if 'collected_int' not in fv.columns:
    raise SystemExit("collected_int column missing in feemanager_views.csv")

# Convert safely to numeric
fv['collected_int'] = pd.to_numeric(fv['collected_int'], errors='coerce')
fv['collected_int'] = fv['collected_int'].fillna(0)

# Ensure validator column exists
if 'validator' not in fv.columns:
    raise SystemExit("validator column missing")

# Aggregate
byval = (
    fv.groupby('validator')['collected_int']
      .sum()
      .sort_values(ascending=False)
)

total = byval.sum()
top3 = byval.head(3)

print("\nVALIDATOR DISTRIBUTION")
print("----------------------")

print("\nvalidators_with_any:", int((byval > 0).sum()))

print("\nTop 10 validators:")
print(byval.head(10))

if total > 0:
    print("\nTop 3 share:", round(top3.sum() / total * 100, 2), "%")
else:
    print("\nTop 3 share: None (no fees)")
