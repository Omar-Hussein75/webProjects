filters = {
    "all":                              "TRUE",
    "no PromoEngine":                   "CHANNEL_ID IS DISTINCT FROM 'PromoEngine'",
    "no TIBCO channel":                 "CHANNEL_ID IS DISTINCT FROM 'TIBCO'",
    "no PromoEngine, no TIBCO":         "CHANNEL_ID NOT IN ('PromoEngine', 'TIBCO') OR CHANNEL_ID IS NULL",
    "ACTION not null":                  "ACTION IS NOT NULL",
    "ACTION not null, no PromoEngine":  "ACTION IS NOT NULL AND CHANNEL_ID IS DISTINCT FROM 'PromoEngine'",
    "run date only":                    f"TIMESTAMP = DATE '{run_date_formatted}'",
}
cols = ",\n".join(
    f"COUNT(DISTINCT hash(CORRELATION_ID)) FILTER (WHERE {w}) AS \"{k}\"" for k, w in filters.items())
res = con.execute(f"SELECT {cols} FROM ({tibco_rows})").fetchone()
for k, v in zip(filters, res):
    print(f"  {k:<34} {v:>12,}")
