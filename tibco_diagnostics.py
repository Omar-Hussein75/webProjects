import os
import sys
import duckdb


PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..")
)
sys.path.insert(0, PROJECT_ROOT)

from config.duckdb_connection import duckdb_connection


con = duckdb_connection()

run_date = "20261122"
run_date_formatted = (f"{run_date[:4]}-{run_date[4:6]}-{run_date[6:]}")
mismatches = f"/RAIDdata/PI/PI_PRJ/exports/persistent_mismatches_20260810.csv.gz"
billing = f"/RAIDdata/PI/PI_PRJ/exports/bscs_20260808.csv"
adoby_path = f"/RAIDdata/PI/Digital_Journeys/Adobe/AVA_Actions/in_test/decrypted_AVA-Actions2026112*.csv"
tibco_path = f"/RAIDdata/PI/Digital_Journeys/Tibco/in_test/tibco_{run_date}*.csv"

df = con.query(f"""
    SELECT DISTINCT ON (CORRELATION_ID)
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
        SUBSTR(TRY_CAST("message" AS VARCHAR), 1, 700) AS ERROR,
        COUNT(*) AS CORR_ID_COUNT
    FROM read_csv_auto(
        '{tibco_path}',
        ignore_errors = TRUE,
        all_varchar = TRUE,
        filename = TRUE
    )
    GROUP BY ALL
""")

# print(df)   

# row_count = df.aggregate("count(*) AS row_count").fetchone()[0]
# print(f"Row count: {row_count}")

q = con.query(f"""
    SELECT COUNT(*) AS ROWS_NOW , COUNT(DISTINCT CORRELATION_ID) AS DISTINCT_IDs FROM df
""")

print(q)
