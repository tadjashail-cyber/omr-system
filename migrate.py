"""Optional manual migration: backs up database/omr.db, then applies additive upgrades. Safe to run repeatedly.
(The same migration also runs automatically when app.py starts.)"""
import models
models.init_db()
print('Database is up to date. Backups are in database/backups/.')
