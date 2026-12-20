# Which actions/channels the IDs belong to (look for ones legacy would exclude)
print(con.execute(f"""
    SELECT ACTION, CHANNEL_ID, COUNT(DISTINCT CORRELATION_ID) AS ids, COUNT(*) AS rows
    FROM ({tibco_rows}) GROUP BY ALL ORDER BY ids DESC LIMIT 30
""").fetchall())

# Which action pairs share one correlation ID (the 245K split IDs)
print(con.execute(f"""
    SELECT actions, COUNT(*) AS ids FROM (
        SELECT CORRELATION_ID, string_agg(DISTINCT ACTION, ' + ' ORDER BY ACTION) AS actions
        FROM ({tibco_rows}) GROUP BY 1 HAVING COUNT(DISTINCT ACTION) > 1)
    GROUP BY 1 ORDER BY ids DESC LIMIT 20
""").fetchall())
