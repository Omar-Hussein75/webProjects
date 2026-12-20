import os
import sys
import duckdb


PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..")
)
sys.path.insert(0, PROJECT_ROOT)

from config.duckdb_connection import duckdb_connection


con = duckdb_connection()

# Keep the load on the server low: cap memory and threads, spill to disk above the cap.
con.execute("SET memory_limit = '1GB'")
con.execute("SET threads = 1")
con.execute("SET temp_directory = './duckdb_tmp'")
con.execute("SET preserve_insertion_order = false")

RUN_DIAGNOSTICS = True

run_date = "20261122"
run_date_formatted = (f"{run_date[:4]}-{run_date[4:6]}-{run_date[6:]}")
mismatches = f"/RAIDdata/PI/PI_PRJ/exports/persistent_mismatches_20260810.csv.gz"
billing = f"/RAIDdata/PI/PI_PRJ/exports/bscs_20260808.csv"
adoby_path = f"/RAIDdata/PI/Digital_Journeys/Adobe/AVA_Actions/in_test/decrypted_AVA-Actions2026112*.csv"
tibco_path = f"/RAIDdata/PI/Digital_Journeys/Tibco/in_test/tibco_{run_date}*.csv"

TIBCO_SRC = f"""read_csv_auto(
        '{tibco_path}',
        ignore_errors = TRUE,
        all_varchar = TRUE,
        filename = TRUE
    )"""

# Row-level TIBCO columns (one row per CSV line).
tibco_rows = f"""
    SELECT
        'TIBCO' AS MONITORING_POINT,
        TRY_CAST('{run_date_formatted}' AS DATE) AS RUN_DATE,

        CASE
            WHEN CONTAINS(TRY_CAST("correlationId" AS VARCHAR), ';')
            THEN SPLIT_PART(TRY_CAST("correlationId" AS VARCHAR), ';', 1)
            ELSE TRY_CAST("correlationId" AS VARCHAR)
        END AS CORRELATION_ID,

        CASE
            WHEN TRY_CAST("request_status_code" AS VARCHAR) = '0'
            THEN 'SUCCESS'
            ELSE 'FAIL'
        END AS STATUS,

        CASE
            WHEN TRY_CAST("msisdn" AS VARCHAR) ILIKE '20%'
                THEN TRY_CAST("msisdn" AS VARCHAR)
            WHEN TRY_CAST("msisdn" AS VARCHAR) ILIKE '1%'
                THEN '20' || TRY_CAST("msisdn" AS VARCHAR)
            ELSE '2' || TRY_CAST("msisdn" AS VARCHAR)
        END AS MSISDN,

        TRY_CAST("timepstamp" AS DATE) AS TIMESTAMP,
        TRY_CAST("action" AS VARCHAR) AS ACTION,
        TRY_CAST("channelId" AS VARCHAR) AS CHANNEL_ID,
        CASE
            WHEN "fees" IS NULL
                OR TRY_CAST("fees" AS VARCHAR) = ''
                OR LOWER(TRY_CAST("fees" AS VARCHAR)) = 'null'
            THEN '0'
            ELSE REPLACE(
                    REPLACE(TRY_CAST("fees" AS VARCHAR), 'EGP', ''),
                    ' ',
                    ''
                )
        END AS CHARGE,

        CASE
            WHEN CONTAINS(TRY_CAST("correlationId" AS VARCHAR), ';')
            THEN SPLIT_PART(TRY_CAST("correlationId" AS VARCHAR), ';', 2)
            ELSE NULL
        END AS PAYMOB_ID,
        SUBSTR(TRY_CAST("message" AS VARCHAR), 1, 700) AS ERROR
    FROM {TIBCO_SRC}
"""

# GROUP BY ALL step: one row per distinct combination of all columns.
tibco_grouped = f"SELECT *, COUNT(*) AS CORR_ID_COUNT FROM ({tibco_rows}) GROUP BY ALL"

# Final output: one row per CORRELATION_ID (same result as before).
df = con.query(f"SELECT DISTINCT ON (CORRELATION_ID) * FROM ({tibco_grouped})")

# print(df)


# ---------------------------------------------------------------------------
# Diagnostics: why GROUP BY ALL gives more rows than one per correlation ID.
# Two streaming passes over the CSVs; nothing is stored in memory.
# ---------------------------------------------------------------------------
def run_diagnostics():
    cols = ["STATUS", "MSISDN", "TIMESTAMP", "ACTION", "CHANNEL_ID", "CHARGE", "PAYMOB_ID", "ERROR"]

    # Hash every column except the ID to 8 bytes so the long ERROR text is never held in memory.
    hashed = ", ".join(f"hash({c}) AS h_{c}" for c in cols)
    per_id_cols = ", ".join(f"COUNT(DISTINCT h_{c}) AS n_{c}" for c in cols)
    per_col = ", ".join(
        f"COUNT(*) FILTER (WHERE n_{c} > 1), COALESCE(SUM(n - 1) FILTER (WHERE n_{c} > 1), 0)"
        for c in cols)

    # Pass 1: fan-out per column.
    r = con.execute(f"""
        WITH grouped AS (
            SELECT CORRELATION_ID, {hashed}, COUNT(*) AS raw_rows
            FROM ({tibco_rows})
            GROUP BY ALL
        ),
        per_id AS (
            SELECT CORRELATION_ID, COUNT(*) AS n, SUM(raw_rows) AS raw_rows, {per_id_cols}
            FROM grouped GROUP BY CORRELATION_ID
        )
        SELECT SUM(raw_rows), SUM(n), COUNT(*), COUNT(*) FILTER (WHERE n > 1),
               MAX(n), arg_max(CORRELATION_ID, n), {per_col}
        FROM per_id
    """).fetchone()

    raw_rows, grouped_rows, ids, split_ids, worst_n, worst_id = r[:6]
    print("== TIBCO ROW COUNTS ==")
    print(f"raw CSV rows                  : {raw_rows:,}")
    print(f"GROUP BY ALL rows             : {grouped_rows:,}")
    print(f"distinct CORRELATION_ID (df)  : {ids:,}")
    print(f"extra rows from GROUP BY ALL  : {grouped_rows - ids:,} from {split_ids:,} split IDs")
    print(f"most split ID                 : {worst_id} ({worst_n} rows)")
    print("\ncolumn that varies within one ID -> IDs affected / extra rows (overlapping):")
    for i, c in enumerate(cols):
        print(f"  {c:<11} {r[6 + 2 * i]:>12,} {r[7 + 2 * i]:>14,}")

    # Pass 2: input scope by file and event date.
    print(f"\n== INPUT SCOPE (rows not on {run_date_formatted} or from extra files inflate the count) ==")
    for f, d, n in con.execute(f"""
        SELECT filename, TRY_CAST("timepstamp" AS DATE) AS d, COUNT(*)
        FROM {TIBCO_SRC} GROUP BY ALL ORDER BY 1, 2
    """).fetchall():
        flag = "" if str(d) == run_date_formatted else "   <-- not run date"
        print(f"  {os.path.basename(f):<45} {str(d):<11} {n:>12,}{flag}")


if RUN_DIAGNOSTICS:
    run_diagnostics()
