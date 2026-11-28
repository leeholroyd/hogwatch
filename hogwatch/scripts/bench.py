#!/usr/bin/env python3
"""Seed a throw-away database and time the main pages.

    python scripts/bench.py --hogs 400          # a few seasons of a busy rescue
    python scripts/bench.py --hogs 4000 --reps 5

Reports median latency, SQLite connections and statements per request, and the HTML size
(raw and gzipped). Uses a temp DATA_DIR; your real data is never touched.
"""
import argparse
import datetime
import gzip
import os
import random
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

ap = argparse.ArgumentParser()
ap.add_argument("--hogs", type=int, default=400)
ap.add_argument("--weights", type=int, default=20, help="weights per hog")
ap.add_argument("--reps", type=int, default=7)
args = ap.parse_args()

tmp = tempfile.mkdtemp(prefix="hogwatch-bench-")
os.environ["DATA_DIR"] = tmp
os.environ["BACKUP_ENABLED"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402


def seed(n, per):
    rnd = random.Random(1)
    conn = db.get_conn()
    for h in range(1, 9):
        conn.execute("INSERT INTO hutches(label,created_at) VALUES (?,?)", (f"H{h}", "x"))
    today = datetime.date.today()
    first_in_care = None
    for i in range(1, n + 1):
        intake = today - datetime.timedelta(days=rnd.randint(1, 900))
        in_care = i > n * 0.9  # ~10% in care, as in a real rescue
        status = "in_care" if in_care else rnd.choice(["released", "archived", "archived", "died", "transferred"])
        first_in_care = first_in_care or (i if in_care else None)
        out = None if in_care else (intake + datetime.timedelta(days=30)).isoformat()
        conn.execute(
            """INSERT INTO hedgehogs(tag,name,intake_date,sex,age_class,intake_weight_g,hutch_id,status,
               outcome_date,photo_path,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"HH-{i:04d}", f"Hog{i}", intake.isoformat(), "unknown", "adult", 300,
             rnd.randint(1, 8) if in_care else None, status, out, f"HH-{i:04d}.jpg", "x", "x"))
        for w in range(per):
            conn.execute("INSERT INTO weight_entries(hedgehog_id,weighed_at,grams,note,created_at) VALUES (?,?,?,?,?)",
                         (i, (intake + datetime.timedelta(days=w)).isoformat(), 300 + w * 10,
                          "intake weight" if w == 0 else None, "x"))
        for _ in range(5):
            conn.execute("INSERT INTO care_notes(hedgehog_id,noted_at,type,text,created_at) VALUES (?,?,?,?,?)",
                         (i, intake.isoformat(), "feeding", "fed", "x"))
    conn.commit()
    conn.close()
    return first_in_care


try:
    with TestClient(app) as c:
        in_care_id = seed(args.hogs, args.weights)
        size = os.path.getsize(db.get_conn().execute("PRAGMA database_list").fetchone()[2]) / 1e6
        print(f"{args.hogs} hogs, {args.hogs * args.weights} weights, db {size:.1f} MB\n")
        counters = {"conns": 0, "stmts": 0}
        real = sqlite3.connect

        def counting(*a, **k):
            counters["conns"] += 1
            con = real(*a, **k)
            con.set_trace_callback(lambda _s: counters.__setitem__("stmts", counters["stmts"] + 1))
            return con
        sqlite3.connect = counting

        def bench(label, method, path, **kw):
            times = []
            for _ in range(args.reps):
                counters["conns"] = counters["stmts"] = 0
                t = time.perf_counter()
                r = getattr(c, method)(path, **kw)
                times.append((time.perf_counter() - t) * 1000)
            body = r.content
            print(f"{label:30s} {r.status_code}  {statistics.median(times):7.1f} ms  conns={counters['conns']:3d} "
                  f"stmts={counters['stmts']:4d}  {len(body)/1024:7.1f} KB raw / {len(gzip.compress(body, 6))/1024:6.1f} KB gz")

        bench("GET /  (home)", "get", "/")
        bench("GET /hutches", "get", "/hutches")
        bench("GET /weigh", "get", "/weigh")
        bench("GET /archive", "get", "/archive")
        bench("GET /archive?year= (all)", "get", "/archive?year=")
        bench("GET /hogs/<id> (detail)", "get", f"/hogs/{in_care_id}")
        bench("POST /partials/weight", "post", "/partials/weight", data={"hog_id": in_care_id, "grams": 400})
        bench("GET /export.csv", "get", "/export.csv")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
