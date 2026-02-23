
import pandas as pd
import csv
import io

# The new schema has 34 columns. 
# We need to manually define them to force pandas to read the extended rows correctly.
# Based on tempo_collector.py extract_transaction_data() keys + basic fields
# Standard fields (17) + Block/Time (3) + Fees/Flags (14) = 34
COLUMNS = [
    # Basic
    'block_number', 'timestamp', 'datetime', 'tx_hash', 'from_address', 'to_address', 
    'value', 'gas_limit', 'gas_price', 'gas_used', 'effective_gas_price', 'nonce', 
    'status', 'logs_count', 'contract_address', 'input_data', 'input_length',
    
    # Fee Data (Old + New)
    'fee_token_addr', 'fee_payer', 'fee_token_symbol', 'fee_token_decimals', 
    'fee_token_amount_by_decimals', # Renamed in invalid header rows
    'fee_token_amount_onchain_raw', 'fee_token_amount_onchain', 
    'fee_token_amount_validator', 'fee_token_amount_estimated', 
    'fee_token_usd', 'fee_anomaly',
    
    # Flags
    'is_contract_creation', 'is_token_transfer', 'is_batch_call', 
    'is_sponsored', 'has_memo', 'is_failed'
]

# Robust read: only keep lines with 34 columns
valid_rows = []
total_lines = 0
try:
    with open("data/tempo_transactions_raw.csv", "r", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        for row in reader:
            total_lines += 1
            if len(row) == 34:
                # Map extracted fields manually to avoid index confusion
                # 22: onchain_raw, 25: estimated
                # Clean up empty strings to None/0
                row[22] = row[22] if row[22] else 0
                row[25] = row[25] if row[25] else 0
                valid_rows.append(row)
            elif len(row) == 30:
                 # Pad old rows to 34
                 # old row index 21 was 'fee_token_amount' (estimated)
                 # New schema index 25 is 'fee_token_amount_estimated'
                 # We move col 21 to 25, and zero out the authoritative fields (22, 23, 24)
                 old_est = row[21]
                 new_row = row + [None] * 4 # extend range
                 # Remap:
                 new_row[25] = old_est # move estimate to new slot
                 new_row[22] = 0 # no onchain raw
                 valid_rows.append(new_row)

    print(f"\nScanned {total_lines} lines.")
    print(f"Index size: {len(valid_rows)} rows available for analysis.")

    if not valid_rows:
        print("No valid rows found.")
        exit(0)

    df = pd.DataFrame(valid_rows, columns=COLUMNS)

except Exception as e:
    print(f"Error reading SCV manually: {e}")
    exit(1)


print("\n--- 1. Basic Counts ---")
print(f"Rows: {len(df)}")
print(f"Unique Tx: {df['tx_hash'].nunique()}")
print(f"Unique Blocks: {df['block_number'].nunique()}")

print("\n--- 2. Fee Coverage ---")
# Convert to numeric
df['fee_token_amount_onchain_raw'] = pd.to_numeric(df['fee_token_amount_onchain_raw'], errors='coerce').fillna(0)
df['fee_token_amount_estimated'] = pd.to_numeric(df['fee_token_amount_estimated'], errors='coerce').fillna(0)

onchain_cov = (df['fee_token_amount_onchain_raw'] > 0).mean() * 100
est_cov = (df['fee_token_amount_estimated'] > 0).mean() * 100

print(f"Transactions with Authoritative On-Chain Fee: {onchain_cov:.2f}%")
print(f"Transactions with Estimated Fee (Fallback):   {est_cov:.2f}%")

print("\n--- 3. Fee Anomalies ---")
# Convert to boolean/string match
df['fee_anomaly'] = df['fee_anomaly'].astype(str)
anomaly_count = df['fee_anomaly'].isin(['True', 'TRUE', '1']).sum()
anomaly_pct = (anomaly_count / len(df) * 100) if len(df) > 0 else 0
print(f"Count: {anomaly_count}")
print(f"Percentage: {anomaly_pct:.2f}%")

print("\n--- 4. Fee Token Distribution (Top 10) ---")
print(df['fee_token_addr'].fillna('UNKNOWN').value_counts().head(10))

print("\n--- 5. Top 20 Power Users ---")
df['value'] = pd.to_numeric(df['value'], errors='coerce').fillna(0)
print("\n[By Volume (Native Token)]")
print(df.groupby('from_address')['value'].sum().sort_values(ascending=False).head(20))

print("\n[By Estimated Fees Paid]")
print(df.groupby('from_address')['fee_token_amount_estimated'].sum().sort_values(ascending=False).head(20))

print("\n--- 6. Transaction Type Breakdown ---")
cols = ['is_contract_creation','is_token_transfer','is_batch_call','is_sponsored','is_failed']
for c in cols:
    # Coerce to string then map
    df[c] = df[c].astype(str).map({'True': 1, 'False': 0, '1': 1, '0': 0}).fillna(0)
print(df[cols].sum())
