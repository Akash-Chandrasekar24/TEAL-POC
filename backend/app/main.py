"""Start the web app:  (from backend/)  python -m app.main [port]   then open http://127.0.0.1:8765"""
import sys

from app.server import main

if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
