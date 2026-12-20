#!/usr/bin/env python3
"""
TIBCO row-count diagnostics.

Explains why the DuckDB TIBCO query returns more rows (~3.0M) than the legacy
query (~2.1M). Each section isolates one possible cause and prints how many
rows it accounts for.

Usage:
    python tibco_diagnostics.py --path "/data/tibco/2026-12-19/*.csv" --run-date 2026-12-19
    python tibco_diagnostics.py --path ... --run-date ... --legacy legacy_output.csv
    python tibco_diagnostics.py --path ... --run-date ... --out ./tibco_diag

--legacy (optional) is the legacy query's output (CSV or Parquet) with a
CORRELATION_ID column; when given, the two outputs are compared key by key.
"""
import argparse
import os
import sys

import duckdb

# --------------------------------------------------------------------------
# The query under investigation, unchanged except that the output is a view.
# --------------------------------------------------------------------------
NEW_QUERY = """
SELECT DISTINCT
    'TIBCO' AS MONITORING_POINT,
    TRY_CAST('{run_date}' AS DATE) AS RUN_DATE,
    CASE WHEN CONTAINS(TRY_CAST("correlationId" AS VARCHAR), ';')
         THEN SPLIT_PART(TRY_CAST("correlationId" AS VARCHAR), ';', 1)
         ELSE TRY_CAST("correlationId" AS VARCHAR) END AS CORRELATION_ID,
    CASE WHEN TRY_CAST("request_status_code" AS VARCHAR) = '0'
         THEN 'SUCCESS' ELSE 'FAIL' END AS STATUS,
    CASE WHEN TRY_CAST("msisdn" AS VARCHAR) ILIKE '20%' THEN TRY_CAST("msisdn" AS VARCHAR)
         WHEN TRY_CAST("msisdn" AS VARCHAR) ILIKE '1%'  THEN '20' || TRY_CAST("msisdn" AS VARCHAR)
         ELSE '2' || TRY_CAST("msisdn" AS VARCHAR) END AS MSISDN,
    TRY_CAST("timepstamp" AS DATE) AS TIMESTAMP,
    TRY_CAST("action" AS VARCHAR) AS ACTION,
    TRY_CAST("channelId" AS VARCHAR) AS CHANNEL_ID,
    CASE WHEN "fees" IS NULL OR TRY_CAST("fees" AS VARCHAR) = ''
              OR LOWER(TRY_CAST("fees" AS VARCHAR)) = 'null' THEN '0'
         ELSE REPLACE(REPLACE(TRY_CAST("fees" AS VARCHAR), 'EGP', ''), ' ', '') END AS CHARGE,
    CASE WHEN CONTAINS(TRY_CAST("correlationId" AS VARCHAR), ';')
         THEN SPLIT_PART(TRY_CAST("correlationId" AS VARCHAR), ';', 2)
         ELSE NULL END AS PAYMOB_ID,
    SUBSTR(TRY_CAST("message" AS VARCHAR), 1, 700) AS ERROR,
    COUNT(*) AS CORR_ID_COUNT
FROM raw
GROUP BY ALL
"""

OUTPUT_COLS = ["STATUS", "MSISDN", "TIMESTAMP", "ACTION", "CHANNEL_ID",
               "CHARGE", "PAYMOB_ID", "ERROR"]


def q(con, sql, params=None):
    return con.execute(sql, params or []).fetchall()


def scalar(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()[0]


def section(title):
    print("\n" + "=" * 78 + f"\n{title}\n" + "=" * 78)


def table(con, sql, limit=50):
    cur = con.execute(f"SELECT * FROM ({sql}) LIMIT {int(limit)}")
    headers = [d[0] for d in cur.description]
    rows = [["NULL" if v is None else str(v)[:80] for v in r] for r in cur.fetchall()]
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    fmt = "  " + " | ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    print("  " + "-+-".join("-" * w for w in widths))
    for r in rows:
        print(fmt.format(*r))
    if not rows:
        print("  (no rows)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", required=True, help="Same value as {tibco_path} (glob allowed)")
    ap.add_argument("--run-date", required=True, help="Same value as {run_date_formatted}")
    ap.add_argument("--legacy", help="Legacy query output (CSV/Parquet) to compare against")
    ap.add_argument("--out", default="tibco_diag", help="Folder for sample CSVs")
    ap.add_argument("--db", default=":memory:", help="DuckDB file (use one for very large inputs)")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    con = duckdb.connect(args.db)
    path = args.path.replace("'", "''")

    # Raw input, read exactly as the new query reads it (+ a row number).
    con.execute(f"""
        CREATE OR REPLACE TABLE raw AS
        SELECT *
        FROM read_csv_auto('{path}', ignore_errors = TRUE, all_varchar = TRUE, filename = TRUE)
    """)
    con.execute("CREATE OR REPLACE TABLE new_out AS " +
                NEW_QUERY.format(run_date=args.run_date.replace("'", "''")))

    cols = [r[0] for r in q(con, "DESCRIBE raw")]
    expected = ["correlationId", "request_status_code", "msisdn", "timepstamp",
                "action", "channelId", "fees", "message"]
    missing = [c for c in expected if c not in cols]

    # ------------------------------------------------------------------
    section("0. BASELINE")
    raw_rows = scalar(con, "SELECT COUNT(*) FROM raw")
    out_rows = scalar(con, "SELECT COUNT(*) FROM new_out")
    out_sum = scalar(con, "SELECT SUM(CORR_ID_COUNT) FROM new_out")
    distinct_ids = scalar(con, "SELECT COUNT(DISTINCT CORRELATION_ID) FROM new_out")
    print(f"Columns detected          : {cols}")
    if missing:
        print(f"!! Expected columns NOT found (sniffer/header problem): {missing}")
    print(f"Raw rows read             : {raw_rows:,}")
    print(f"New query output rows     : {out_rows:,}")
    print(f"SUM(CORR_ID_COUNT)        : {out_sum:,}   (should equal raw rows)")
    print(f"Distinct CORRELATION_ID   : {distinct_ids:,}")
    print(f"Extra rows from fan-out   : {out_rows - distinct_ids:,}  "
          "(output rows beyond one per correlation ID)")
    print("\nIf the legacy number (~2.1M) is close to 'Distinct CORRELATION_ID', the legacy\n"
          "query produced one row per correlation ID and the extra rows come from\n"
          "GROUP BY ALL splitting an ID over several column values (see section 3).")

    # ------------------------------------------------------------------
    section("1. INPUT FILES (globs picking up extra / duplicate / old files)")
    table(con, """
        SELECT filename, COUNT(*) AS rows,
               MIN(TRY_CAST("timepstamp" AS DATE)) AS min_date,
               MAX(TRY_CAST("timepstamp" AS DATE)) AS max_date,
               COUNT(DISTINCT "correlationId") AS distinct_ids
        FROM raw GROUP BY filename ORDER BY filename
    """, limit=100)
    # Same correlationId+timestamp+message appearing in more than one file => overlapping files.
    overlap = scalar(con, """
        SELECT COUNT(*) FROM (
            SELECT "correlationId", "timepstamp", "message"
            FROM raw GROUP BY ALL HAVING COUNT(DISTINCT filename) > 1)
    """)
    print(f"Identical events present in more than one file: {overlap:,}")

    # ------------------------------------------------------------------
    section("2. DATE SCOPE (legacy may filter on the run date; new query does not)")
    table(con, f"""
        SELECT TRY_CAST("timepstamp" AS DATE) AS event_date,
               COUNT(*) AS raw_rows,
               CASE WHEN TRY_CAST("timepstamp" AS DATE) = DATE '{args.run_date}'
                    THEN 'run date' ELSE '<-- outside run date' END AS note
        FROM raw GROUP BY 1 ORDER BY 1
    """, limit=60)
    out_on_date = scalar(con, f"SELECT COUNT(*) FROM new_out WHERE TIMESTAMP = DATE '{args.run_date}'")
    print(f"Output rows on run date only : {out_on_date:,}  (of {out_rows:,})")
    bad_ts = scalar(con, """SELECT COUNT(*) FROM raw WHERE "timepstamp" IS NOT NULL
                            AND TRY_CAST("timepstamp" AS DATE) IS NULL""")
    print(f"Timestamps that fail TRY_CAST to DATE (become NULL): {bad_ts:,}")
    table(con, """SELECT "timepstamp", COUNT(*) n FROM raw
                  WHERE "timepstamp" IS NOT NULL AND TRY_CAST("timepstamp" AS DATE) IS NULL
                  GROUP BY 1 ORDER BY n DESC""", limit=10)

    # ------------------------------------------------------------------
    section("3. FAN-OUT: which columns split one correlation ID into several rows")
    con.execute("""
        CREATE OR REPLACE TABLE fanout AS
        SELECT CORRELATION_ID, COUNT(*) AS out_rows, """ +
        ", ".join(f"COUNT(DISTINCT COALESCE(CAST({c} AS VARCHAR), '<NULL>')) AS n_{c}"
                  for c in OUTPUT_COLS) + """
        FROM new_out GROUP BY CORRELATION_ID HAVING COUNT(*) > 1
    """)
    ids_fanned = scalar(con, "SELECT COUNT(*) FROM fanout")
    extra = scalar(con, "SELECT COALESCE(SUM(out_rows - 1), 0) FROM fanout")
    print(f"Correlation IDs with >1 output row : {ids_fanned:,}")
    print(f"Extra rows they add                : {extra:,}\n")
    print("Per column: IDs where that column has >1 value, and the extra rows those IDs add")
    print("(an ID can vary on several columns, so these overlap):")
    for c in OUTPUT_COLS:
        n_ids, n_extra = q(con, f"""SELECT COUNT(*), COALESCE(SUM(out_rows - 1), 0)
                                   FROM fanout WHERE n_{c} > 1""")[0]
        print(f"  {c:<11} varies for {n_ids:>12,} IDs   -> {n_extra:>12,} extra rows")

    print("\nWhat-if row counts (how many rows if a column were left out of GROUP BY):")
    for c in OUTPUT_COLS:
        keep = ", ".join(x for x in ["CORRELATION_ID"] + OUTPUT_COLS if x != c)
        n = scalar(con, f"SELECT COUNT(*) FROM (SELECT DISTINCT {keep} FROM new_out)")
        print(f"  without {c:<11}: {n:>12,}   (saves {out_rows - n:,})")
    for label, keep in [("CORRELATION_ID only", "CORRELATION_ID"),
                        ("CORRELATION_ID, STATUS", "CORRELATION_ID, STATUS"),
                        ("CORRELATION_ID, PAYMOB_ID", "CORRELATION_ID, PAYMOB_ID"),
                        ("raw correlationId only", None)]:
        if keep:
            n = scalar(con, f"SELECT COUNT(*) FROM (SELECT DISTINCT {keep} FROM new_out)")
        else:
            n = scalar(con, 'SELECT COUNT(DISTINCT "correlationId") FROM raw')
        print(f"  grouped by {label:<26}: {n:>12,}")

    sample_path = os.path.join(args.out, "fanout_samples.csv")
    con.execute(f"""
        COPY (
            SELECT o.* FROM new_out o
            JOIN (SELECT CORRELATION_ID FROM fanout ORDER BY out_rows DESC LIMIT 200) t
              USING (CORRELATION_ID)
            ORDER BY CORRELATION_ID, TIMESTAMP, STATUS
        ) TO '{sample_path}' (HEADER)
    """)
    print(f"\nSample of 200 most-split IDs with all their rows -> {sample_path}")

    # ------------------------------------------------------------------
    section("4. CORRELATION ID QUALITY (keys that are NULL, junk or near-duplicates)")
    for label, cond in [
        ("NULL correlationId", '"correlationId" IS NULL'),
        ("empty / blank", 'TRIM("correlationId") = \'\''),
        ("literal \'null\' / \'(_N)\' / \'_N\'", 'LOWER(TRIM("correlationId")) IN (\'null\', \'(_n)\', \'_n\')'),
        ("repeated header row", '"correlationId" = \'correlationId\''),
        ("contains \';\' (split into PAYMOB_ID)", 'CONTAINS("correlationId", \';\')'),
        ("leading/trailing whitespace", '"correlationId" <> TRIM("correlationId")'),
    ]:
        n = scalar(con, "SELECT COUNT(*) FROM raw WHERE " + cond)
        print(f"  {label:<40}: {n:>12,}")
    collapse = scalar(con, """
        SELECT COUNT(DISTINCT CORRELATION_ID) - COUNT(DISTINCT LOWER(TRIM(CORRELATION_ID)))
        FROM new_out""")
    print(f"  IDs that merge after TRIM+LOWER        : {collapse:>12,}")

    # ------------------------------------------------------------------
    section("5. VALUE DISTRIBUTIONS behind STATUS / CHARGE / MSISDN")
    print("request_status_code values (everything not exactly '0' becomes FAIL):")
    table(con, """SELECT "request_status_code" AS code,
                         CASE WHEN "request_status_code" = '0' THEN 'SUCCESS' ELSE 'FAIL' END AS mapped,
                         COUNT(*) n FROM raw GROUP BY ALL ORDER BY n DESC""", limit=20)
    print("fees -> CHARGE mapping (top values):")
    table(con, """SELECT "fees", CHARGE_RAW, COUNT(*) n FROM (
                    SELECT "fees", CASE WHEN "fees" IS NULL OR "fees" = '' OR LOWER("fees") = 'null' THEN '0'
                           ELSE REPLACE(REPLACE("fees", 'EGP', ''), ' ', '') END AS CHARGE_RAW FROM raw)
                  GROUP BY ALL ORDER BY n DESC""", limit=20)
    print("Same ID with both '0' and '0.0'/'0.00' style charges:")
    print("  ", scalar(con, """SELECT COUNT(*) FROM (SELECT CORRELATION_ID FROM new_out
                            GROUP BY 1 HAVING COUNT(DISTINCT TRY_CAST(CHARGE AS DOUBLE)) = 1
                                          AND COUNT(DISTINCT CHARGE) > 1)"""))
    print("msisdn shapes (length / first chars):")
    table(con, """SELECT LENGTH("msisdn") AS len, LEFT("msisdn", 2) AS prefix, COUNT(*) n
                  FROM raw GROUP BY ALL ORDER BY n DESC""", limit=15)

    # ------------------------------------------------------------------
    section("6. ERROR / message column")
    n_msgs = scalar(con, "SELECT COUNT(DISTINCT ERROR) FROM new_out")
    print(f"Distinct messages: {n_msgs:,}")
    print("Messages that differ only after the first 100 chars (e.g. embedded ids/timestamps):")
    n_tail = scalar(con, """SELECT COUNT(*) FROM (SELECT CORRELATION_ID FROM new_out
          GROUP BY 1 HAVING COUNT(DISTINCT ERROR) > 1 AND COUNT(DISTINCT LEFT(ERROR, 100)) = 1)""")
    print(f"  IDs affected: {n_tail:,}")
    table(con, "SELECT LEFT(ERROR, 120) AS error_prefix, COUNT(*) n FROM new_out GROUP BY 1 ORDER BY n DESC",
          limit=15)

    # ------------------------------------------------------------------
    section("7. PARSING: rows skipped or mis-split by read_csv_auto")
    # ignore_errors drops bad lines silently (store_rejects does not always see them,
    # e.g. when one dialect sniffed from the first file is applied to the whole glob).
    # Compare physical lines per file with rows actually parsed.
    try:
        con.execute(f"""
            CREATE OR REPLACE TABLE phys AS
            SELECT filename, COUNT(*) - 1 AS data_lines      -- minus header
            FROM read_csv('{path}', columns = {{'line': 'VARCHAR'}}, delim = '\\x01',
                          quote = '', escape = '', header = FALSE, filename = TRUE)
            WHERE line IS NOT NULL AND TRIM(line) <> ''
            GROUP BY filename""")
        table(con, """
            SELECT p.filename, p.data_lines, COALESCE(r.parsed, 0) AS parsed_rows,
                   p.data_lines - COALESCE(r.parsed, 0) AS dropped_or_merged
            FROM phys p LEFT JOIN (SELECT filename, COUNT(*) parsed FROM raw GROUP BY 1) r USING (filename)
            ORDER BY dropped_or_merged DESC, p.filename""", limit=100)
        print("dropped_or_merged > 0: lines silently skipped by ignore_errors, or multi-line\n"
              "quoted messages (several physical lines = one row). Check those files by hand.")
    except Exception as e:
        print(f"(physical line count failed: {e})")
    shifted = scalar(con, """SELECT COUNT(*) FROM raw
                             WHERE "request_status_code" IS NOT NULL
                               AND NOT regexp_full_match(TRIM("request_status_code"), '-?[0-9]+')""")
    print(f"Rows whose status code is not numeric (sign of column shift from unquoted commas/newlines): {shifted:,}")

    # ------------------------------------------------------------------
    if args.legacy:
        section("8. COMPARISON WITH LEGACY OUTPUT")
        lp = args.legacy.replace("'", "''")
        reader = "read_parquet" if lp.lower().endswith(".parquet") else "read_csv_auto"
        con.execute(f"CREATE OR REPLACE TABLE legacy AS SELECT * FROM {reader}('{lp}', all_varchar = TRUE)"
                    if reader == "read_csv_auto" else
                    f"CREATE OR REPLACE TABLE legacy AS SELECT * FROM {reader}('{lp}')")
        leg_rows = scalar(con, "SELECT COUNT(*) FROM legacy")
        leg_ids = scalar(con, "SELECT COUNT(DISTINCT CORRELATION_ID) FROM legacy")
        only_new_n = scalar(con, """SELECT COUNT(*) FROM (
            SELECT DISTINCT CORRELATION_ID FROM new_out
            EXCEPT SELECT DISTINCT CAST(CORRELATION_ID AS VARCHAR) FROM legacy)""")
        only_leg_n = scalar(con, """SELECT COUNT(*) FROM (
            SELECT DISTINCT CAST(CORRELATION_ID AS VARCHAR) FROM legacy
            EXCEPT SELECT DISTINCT CORRELATION_ID FROM new_out)""")
        print(f"Legacy rows                 : {leg_rows:,}")
        print(f"Legacy distinct IDs         : {leg_ids:,}")
        print(f"IDs only in new             : {only_new_n:,}")
        print(f"IDs only in legacy          : {only_leg_n:,}")
        print("Rows per ID, new vs legacy (IDs in both):")
        table(con, """
            SELECT n.c AS new_rows_per_id, l.c AS legacy_rows_per_id, COUNT(*) AS ids
            FROM (SELECT CORRELATION_ID id, COUNT(*) c FROM new_out GROUP BY 1) n
            JOIN (SELECT CAST(CORRELATION_ID AS VARCHAR) id, COUNT(*) c FROM legacy GROUP BY 1) l USING (id)
            GROUP BY ALL ORDER BY ids DESC""", limit=15)
        only_new = os.path.join(args.out, "ids_only_in_new.csv")
        con.execute(f"""COPY (SELECT r.* FROM raw r JOIN (
                           SELECT DISTINCT CORRELATION_ID FROM new_out
                           EXCEPT SELECT DISTINCT CAST(CORRELATION_ID AS VARCHAR) FROM legacy LIMIT 500) x
                         ON SPLIT_PART(r."correlationId", ';', 1) = x.CORRELATION_ID)
                        TO '{only_new}' (HEADER)""")
        print(f"Raw rows for up to 500 IDs found only in new -> {only_new}")

    section("DONE")
    print("Read section 0 and 3 first: they usually explain most of the gap.")


if __name__ == "__main__":
    sys.exit(main())
