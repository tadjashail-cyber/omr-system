"""One-time import of existing data into your Neon database.

    Windows (cmd):   set DATABASE_URL=postgresql://user:password@host/dbname?sslmode=require
    Mac/Linux:       export DATABASE_URL='postgresql://user:password@host/dbname?sslmode=require'

    python import_data.py database/omr.db            # your old local SQLite file
    python import_data.py omr-backup-20261130.json   # a file from the "Download backup" button
    python import_data.py database/omr.db --dry-run  # only show what would be imported (no database needed)

Rules: the target database must be EMPTY (no users / students / exams yet), so nothing is overwritten.
Scan drafts and the scan audit log are temporary and are not imported.
"""
import json
import os
import sqlite3
import sys

# parents before children (foreign keys)
TABLES = ['courses', 'users', 'students', 'exams', 'answer_keys', 'results', 'grade_records',
          'admin_scopes', 'teacher_assignments']
SERIAL_TABLES = TABLES


def read_source(path):
    """Return {table: [row dict, ...]} from a SQLite file or a JSON backup."""
    data = {}
    if path.lower().endswith('.json'):
        raw = json.load(open(path, encoding='utf-8'))
        for t in TABLES + ['settings']:
            data[t] = raw.get(t, [])
        return data
    conn = sqlite3.connect('file:%s?mode=ro' % path.replace('\\', '/'), uri=True)
    conn.row_factory = sqlite3.Row
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'students' not in have:
        sys.exit('This SQLite file has no "students" table (old structure). Start the old version of the app once so it upgrades the file, then run this again.')
    for t in TABLES + ['settings']:
        data[t] = [dict(r) for r in conn.execute('SELECT * FROM %s' % t)] if t in have else []
    conn.close()
    return data


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    dry = '--dry-run' in sys.argv
    if len(args) != 1:
        sys.exit(__doc__)
    data = read_source(args[0])
    print('Found in %s:' % args[0])
    for t in TABLES + ['settings']:
        print('  %-20s %d rows' % (t, len(data[t])))
    if dry:
        return

    url = os.environ.get('DATABASE_URL', '').strip()
    if not url:
        sys.exit('Set DATABASE_URL first (see the top of this file).')
    import models
    models.init_db()                                   # make sure the tables exist
    conn = models.get_db().raw
    cur = conn.cursor()
    try:
        for t in ('users', 'students', 'exams'):
            cur.execute('SELECT COUNT(*) FROM %s' % t)
            if cur.fetchone()[0]:
                sys.exit('The target database already has data in "%s". Import stops so nothing is overwritten.' % t)
        cur.execute('DELETE FROM courses')             # remove the auto-created default course; the real ones come from the file

        for t in TABLES:
            rows = data[t]
            if not rows:
                continue
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s", (t,))
            pgcols = {r[0] for r in cur.fetchall()}
            cols = [c for c in rows[0].keys() if c in pgcols]
            sql = 'INSERT INTO %s(%s) VALUES(%s) ON CONFLICT DO NOTHING' % (t, ','.join(cols), ','.join(['%s'] * len(cols)))
            approved_by = {}
            for r in rows:
                vals = [r.get(c) for c in cols]
                if t == 'users' and r.get('approved_by') is not None:      # self reference: fill in after all users exist
                    approved_by[r['id']] = r['approved_by']
                    vals[cols.index('approved_by')] = None
                cur.execute(sql, vals)
            for uid, by in approved_by.items():
                cur.execute('UPDATE users SET approved_by=%s WHERE id=%s', (by, uid))
            print('imported %-20s %d rows' % (t, len(rows)))

        for r in data['settings']:
            cur.execute('INSERT INTO settings(key,value) VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (r['key'], r['value']))
        print('imported %-20s %d rows' % ('settings', len(data['settings'])))

        for t in SERIAL_TABLES:                        # next new row must not reuse an imported id
            cur.execute("SELECT setval(pg_get_serial_sequence(%s,'id'), GREATEST(COALESCE((SELECT MAX(id) FROM " + t + "),0),1), "
                        "(SELECT MAX(id) FROM " + t + ") IS NOT NULL)", (t,))
        cur.execute("INSERT INTO courses(name) SELECT 'General / Default Course' WHERE NOT EXISTS (SELECT 1 FROM courses)")
        conn.commit()
        print('Done. Everything was imported in one transaction.')
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    main()
