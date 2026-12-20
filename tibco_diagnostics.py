#!/usr/bin/env python3
"""
Lightweight TIBCO row-count diagnostics (why the new query returns more rows
than the legacy one). Streams the CSVs twice, stores nothing, and caps
DuckDB's memory and threads so it is safe to run on a shared server.

    python tibco_diagnostics.py --path "/path/*.csv" --run-date 2026-12-19
    python tibco_diagnostics.py --path ... --run-date ... --memory 1GB --threads 1
"""
import argparse
import os

import duckdb

ap = argparse.ArgumentParser()
ap.add_argument("--path", required=True, help="same value as {tibco_path}; try one file first")
ap.add_argument("--run-date", required=True, help="YYYY-MM-DD")
ap.add_argument("--memory", default="1GB", help="DuckDB memory cap (spills to disk above it)")
ap.add_argument("--threads", type=int, default=1)
ap.add_argument("--tmp", default="./duckdb_tmp", help="spill folder")
a = ap.parse_args()

os.makedirs(a.tmp, exist_ok=True)
con = duckdb.connect()
con.execute(f"SET memory_limit = '{a.memory}'")
con.execute(f"SET threads = {a.threads}")
con.execute(f"SET temp_directory = '{a.tmp}'")
con.execute("SET preserve_insertion_order = false")

path = a.path.replace("'", "''")
SRC = f"read_csv_auto('{path}', ignore_errors = TRUE, all_varchar = TRUE, filename = TRUE)"

# Same columns as the new query. Every grouping column except the ID is hashed
# to 8 bytes, so the long ERROR text never has to be held in memory.
ROWS = f"""
SELECT DISTINCT
    SPLIT_PART("correlationId", ';', 1)                              AS id,
    hash(CASE WHEN "request_status_code" = '0' THEN 'S' ELSE 'F' END) AS h_status,
    hash(CASE WHEN "msisdn" ILIKE '20%' THEN "msisdn"
              WHEN "msisdn" ILIKE '1%'  THEN '20' || "msisdn"
              ELSE '2' || "msisdn" END)                              AS h_msisdn,
    hash(TRY_CAST("timepstamp" AS DATE))                             AS h_timestamp,
    hash("action")                                                   AS h_action,
    hash("channelId")                                                AS h_channel,
    hash(CASE WHEN "fees" IS NULL OR "fees" = '' OR LOWER("fees") = 'null' THEN '0'
              ELSE REPLACE(REPLACE("fees", 'EGP', ''), ' ', '') END) AS h_charge,
    hash(CASE WHEN CONTAINS("correlationId", ';')
              THEN SPLIT_PART("correlationId", ';', 2) END)          AS h_paymob,
    hash(SUBSTR("message", 1, 700))                                  AS h_error
FROM {SRC}
"""
COLS = ["status", "msisdn", "timestamp", "action", "channel", "charge", "paymob", "error"]

# ---- Pass 1: fan-out, i.e. which columns split one correlation ID into many rows
per_col = ",\n".join(
    f"COUNT(*) FILTER (WHERE n_{c} > 1), COALESCE(SUM(n - 1) FILTER (WHERE n_{c} > 1), 0)"
    for c in COLS)
r = con.execute(f"""
WITH rows AS ({ROWS}),
per_id AS (
    SELECT id, COUNT(*) AS n,
           {", ".join(f"COUNT(DISTINCT h_{c}) AS n_{c}" for c in COLS)}
    FROM rows GROUP BY id)
SELECT SUM(n), COUNT(*), COUNT(*) FILTER (WHERE n > 1), MAX(n), arg_max(id, n),
       {per_col}
FROM per_id
""").fetchone()

out_rows, ids, split_ids, worst_n, worst_id = r[:5]
print("== FAN-OUT (GROUP BY ALL makes one row per distinct combination) ==")
print(f"new query rows        : {out_rows:,}")
print(f"distinct correlation  : {ids:,}   <- compare with legacy ~2.1M")
print(f"extra rows            : {out_rows - ids:,} from {split_ids:,} split IDs")
print(f"most split ID         : {worst_id} ({worst_n} rows)")
print("\ncolumn that varies within one ID -> IDs affected / extra rows they add (overlapping):")
for i, c in enumerate(COLS):
    print(f"  {c:<10} {r[5 + 2 * i]:>12,} {r[6 + 2 * i]:>14,}")

# ---- Pass 2: input scope, by file and event date
print(f"\n== INPUT SCOPE (rows outside {a.run_date} or from extra files inflate the count) ==")
for f, d, n in con.execute(f"""
    SELECT filename, TRY_CAST("timepstamp" AS DATE) d, COUNT(*)
    FROM {SRC} GROUP BY ALL ORDER BY 1, 2""").fetchall():
    flag = "" if str(d) == a.run_date else "   <-- not run date"
    print(f"  {os.path.basename(f):<45} {str(d):<11} {n:>12,}{flag}")
