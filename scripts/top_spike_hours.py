# one-liner file: scripts/top_spike_hours.py
import pandas as pd
df = pd.read_csv("data/tempo_fee_timeseries_hourly.csv", parse_dates=['datetime'])
top3 = df.sort_values('sum', ascending=False).head(3)
top3['avg_per_tx'] = top3['sum'] / top3['count']
print(top3[['datetime','sum','count','avg_per_tx']].to_string(index=False))
