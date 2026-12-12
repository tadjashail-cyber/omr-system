"""Bring back students deleted by Year-end Cleanup (online version).

    python restore_backup.py          list the saved copies
    python restore_backup.py 3        restore copy number 3

Needs DATABASE_URL. It only ADDS rows that are missing; existing rows are never changed."""
import json
import sys

from models import BACKUP_TABLES, get_db


def main():
    conn = get_db()
    try:
        if len(sys.argv) < 2:
            for r in conn.execute('SELECT id,label,created_at FROM db_backups ORDER BY id DESC').fetchall():
                print(r['id'], r['created_at'], r['label'])
            return
        row = conn.execute('SELECT data FROM db_backups WHERE id=?', (int(sys.argv[1]),)).fetchone()
        if not row:
            sys.exit('No backup with that number.')
        data = json.loads(row['data'])
        for table in BACKUP_TABLES:
            added = 0
            for item in data.get(table, []):
                cols = ','.join(item)
                marks = ','.join('?' * len(item))
                cur = conn.execute('INSERT OR IGNORE INTO %s(%s) VALUES(%s)' % (table, cols, marks), list(item.values()))
                added += max(cur.rowcount, 0)
            print(table, 'restored:', added)
        conn.commit()      # all or nothing
    finally:
        conn.close()


if __name__ == '__main__':
    main()
