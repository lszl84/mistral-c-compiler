#include <sqlite3.h>
#include <stdio.h>

int main(void) {
    sqlite3 *db = 0;
    sqlite3 *db2 = 0;
    sqlite3_stmt *stmt = 0;
    char *error = 0;
    int rc = sqlite3_open(":memory:", &db);
    if (rc != SQLITE_OK) return 1;

    rc = sqlite3_exec(db, "CREATE TABLE t(x); INSERT INTO t VALUES(42);",
                      0, 0, &error);
    if (rc != SQLITE_OK) return 2;

    rc = sqlite3_prepare_v2(db, "SELECT x FROM t;", -1, &stmt, 0);
    if (rc != SQLITE_OK) return 3;
    rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) return 4;
    if (sqlite3_column_int(stmt, 0) != 42) return 5;

    printf("sqlite %s query -> %d\n", sqlite3_libversion(),
           sqlite3_column_int(stmt, 0));
    sqlite3_finalize(stmt);
    if (sqlite3_close(db) != SQLITE_OK) return 6;

    if (sqlite3_open(":memory:", &db2) != SQLITE_OK) return 7;
    if (sqlite3_close_v2(db2) != SQLITE_OK) return 8;
    return 0;
}
