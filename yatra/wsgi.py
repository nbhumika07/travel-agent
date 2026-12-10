"""WSGI entry point for production servers.

Linux/macOS:  gunicorn wsgi:app --workers 1 --threads 8 --timeout 120 --bind 0.0.0.0:8000
Windows:      waitress-serve --threads=8 --listen=127.0.0.1:8000 wsgi:app

Use ONE worker process: planning jobs and their live progress are kept in that process
(trips themselves are in SQLite). Raise --threads for more simultaneous visitors.
"""
from app import create_app

app = create_app()
