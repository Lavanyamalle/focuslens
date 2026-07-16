import duckdb
result = duckdb.sql("SELECT 'FocusLens toolchain OK' AS status, 40 + 2 AS answer").fetchall()
print(result)