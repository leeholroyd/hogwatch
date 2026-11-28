import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import db, seed

if __name__ == "__main__":
    db.init_db()
    seed.run()
    print("seeded")
