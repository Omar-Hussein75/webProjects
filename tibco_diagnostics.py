File "/project/PLATFORM_INTEGRITY/flows/tibco_diagnostics.py", line 291
    print(f"IDs only in new             : {scalar(con, '''SELECT COUNT(*) FROM (SELECT DISTINCT CORRELATION_ID FROM new_out
          ^
SyntaxError: unterminated string literal (detected at line 291)
