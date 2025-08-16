
from __future__ import annotations
from flask import Flask, render_template, request, redirect, url_for, send_file, flash
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
import csv
import io

APP_DIR = Path(__file__).parent
DB_PATH = APP_DIR / "habits.db"

app = Flask(__name__)
app.secret_key = "replace-this-secret-for-prod"

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS habits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                target_per_day INTEGER NOT NULL DEFAULT 1,
                start_date TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                habit_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(habit_id, day),
                FOREIGN KEY(habit_id) REFERENCES habits(id) ON DELETE CASCADE
            );
            """
        )
        conn.commit()

def today_iso():
    return date.today().isoformat()

def find_habit(conn, habit_id):
    cur = conn.execute("SELECT * FROM habits WHERE id = ?;", (habit_id,))
    return cur.fetchone()

def get_habits(include_archived=False):
    with get_conn() as conn:
        if include_archived:
            cur = conn.execute("SELECT * FROM habits ORDER BY archived, name;")
        else:
            cur = conn.execute("SELECT * FROM habits WHERE archived = 0 ORDER BY name;")
        return cur.fetchall()

def ensure_log(conn, habit_id, iso_day):
    conn.execute("INSERT OR IGNORE INTO logs (habit_id, day, count) VALUES (?, ?, 0);", (habit_id, iso_day))

def get_count(conn, habit_id, iso_day):
    cur = conn.execute("SELECT count FROM logs WHERE habit_id = ? AND day = ?;", (habit_id, iso_day))
    row = cur.fetchone()
    return row["count"] if row else 0

def set_count(conn, habit_id, iso_day, count):
    ensure_log(conn, habit_id, iso_day)
    conn.execute("UPDATE logs SET count = ? WHERE habit_id = ? AND day = ?;", (count, habit_id, iso_day))

def compute_streaks(conn, habit_id, target, upto_date):
    # current streak ending at upto_date
    cur = 0
    d = upto_date
    while True:
        c = get_count(conn, habit_id, d.isoformat())
        if c >= target:
            cur += 1
            d -= timedelta(days=1)
        else:
            break
    # best in last 365 days
    best = 0
    run = 0
    for i in range(365):
        dd = upto_date - timedelta(days=i)
        c = get_count(conn, habit_id, dd.isoformat())
        if c >= target:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return cur, best

@app.route("/")
def index():
    init_db()
    habits = get_habits(include_archived=False)
    today = date.today().isoformat()
    # Fetch today's counts
    with get_conn() as conn:
        counts = {}
        for h in habits:
            counts[h["id"]] = get_count(conn, h["id"], today)
    return render_template("index.html", habits=habits, counts=counts, today=today)

@app.route("/add", methods=["POST"])
def add_habit():
    name = request.form.get("name","").strip()
    target = int(request.form.get("target","1") or "1")
    if not name:
        flash("Habit name cannot be empty.","error")
        return redirect(url_for("index"))
    if target < 1:
        flash("Target must be at least 1.","error")
        return redirect(url_for("index"))
    with get_conn() as conn:
        try:
            conn.execute(
                "INSERT INTO habits (name, target_per_day, start_date) VALUES (?, ?, ?);",
                (name, target, today_iso())
            )
            conn.commit()
            flash(f'Added "{name}" with target {target}/day.','ok')
        except sqlite3.IntegrityError:
            flash("A habit with that name already exists.","error")
    return redirect(url_for("index"))

@app.route("/log", methods=["POST"])
def log_today():
    today = today_iso()
    with get_conn() as conn:
        for key, val in request.form.items():
            if key.startswith("habit_"):
                try:
                    habit_id = int(key.split("_")[1])
                    n = int(val or "0")
                except:
                    continue
                set_count(conn, habit_id, today, max(n,0))
        conn.commit()
    flash("Saved today's progress.","ok")
    return redirect(url_for("index"))

@app.route("/habits")
def habits_page():
    habits = get_habits(include_archived=True)
    return render_template("habits.html", habits=habits)

@app.route("/toggle/<int:habit_id>")
def toggle_archive(habit_id):
    with get_conn() as conn:
        row = conn.execute("SELECT archived FROM habits WHERE id = ?;", (habit_id,)).fetchone()
        if not row:
            flash("Habit not found.","error")
            return redirect(url_for("habits_page"))
        new_val = 0 if row["archived"] else 1
        conn.execute("UPDATE habits SET archived = ? WHERE id = ?;", (new_val, habit_id))
        conn.commit()
    flash("Updated habit archive state.","ok")
    return redirect(url_for("habits_page"))

@app.route("/history/<int:habit_id>")
def history(habit_id):
    with get_conn() as conn:
        h = find_habit(conn, habit_id)
        if not h:
            flash("Habit not found.","error")
            return redirect(url_for("index"))
        target = h["target_per_day"]
        today_d = date.today()
        days = int(request.args.get("days","30") or "30")
        rows = []
        for i in range(days):
            dd = today_d - timedelta(days=(days-1-i))
            c = get_count(conn, habit_id, dd.isoformat())
            rows.append((dd.isoformat(), c, c >= target))
        cur_streak, best = compute_streaks(conn, habit_id, target, today_d)
    return render_template("history.html", habit=h, rows=rows, cur_streak=cur_streak, best_streak=best)

@app.route("/stats/<int:habit_id>")
def stats(habit_id):
    with get_conn() as conn:
        h = find_habit(conn, habit_id)
        if not h:
            flash("Habit not found.","error")
            return redirect(url_for("index"))
        target = h["target_per_day"]
        # last 14 days for chart
        today_d = date.today()
        labels, data = [], []
        for i in range(14):
            dd = today_d - timedelta(days=(13 - i))
            labels.append(dd.strftime("%d %b"))
            data.append(get_count(conn, habit_id, dd.isoformat()))
        cur_streak, best = compute_streaks(conn, habit_id, target, today_d)
    return render_template("stats.html", habit=h, labels=labels, data=data, target=target, cur_streak=cur_streak, best_streak=best)

@app.route("/export/<int:habit_id>.csv")
def export_csv(habit_id):
    with get_conn() as conn:
        h = find_habit(conn, habit_id)
        if not h:
            flash("Habit not found.","error")
            return redirect(url_for("index"))
        # dump all logs
        cur = conn.execute("SELECT day, count FROM logs WHERE habit_id = ? ORDER BY day;", (habit_id,))
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["habit_name","target_per_day","day","count"])
        for row in cur.fetchall():
            writer.writerow([h["name"], h["target_per_day"], row["day"], row["count"]])
        mem = io.BytesIO(output.getvalue().encode("utf-8"))
        mem.seek(0)
        return send_file(mem, as_attachment=True, download_name=f'{h["name"].replace(" ","_")}.csv', mimetype="text/csv")

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)
