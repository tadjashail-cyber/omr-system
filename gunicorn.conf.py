# Read automatically by gunicorn, even when the Render Start Command is only "gunicorn app:app".
import os

bind = '0.0.0.0:' + os.environ.get('PORT', '8000')
workers = 1                 # free plan has 512 MB of memory
worker_class = 'gthread'
threads = 4                 # other users are not blocked while one request is busy
timeout = 120
