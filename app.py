from flask import Flask, request, render_template, send_file, redirect, url_for
import io
import json
import re
import os
import sqlite3
from datetime import datetime
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from dbatu_result_parser import parse_pdf

app = Flask(__name__)

@app.template_filter("from_json")
def from_json_filter(value):
    try:
        return json.loads(value)
    except Exception:
        return {}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
DB_PATH = os.path.join(DATA_DIR, "results.db")
LEGACY_RESULTS = os.path.join(DATA_DIR, "active_results.json")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                stored_filename TEXT NOT NULL,
                created_at TEXT NOT NULL,
                data_json TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        conn.commit()

        # One-time migration of the V7 active dataset.
        count = conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0]
        if count == 0 and os.path.exists(LEGACY_RESULTS):
            try:
                with open(LEGACY_RESULTS, "r", encoding="utf-8") as f:
                    parsed = json.load(f)
                conn.execute(
                    "INSERT INTO datasets(filename, stored_filename, created_at, data_json) VALUES (?, ?, ?, ?)",
                    ("Imported V7 result", "", datetime.now().isoformat(timespec="seconds"), json.dumps(parsed, ensure_ascii=False))
                )
                dataset_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute("INSERT OR REPLACE INTO app_state(key,value) VALUES('active_id',?)", (str(dataset_id),))
                conn.commit()
            except Exception:
                pass


def set_active(dataset_id):
    with db() as conn:
        if conn.execute("SELECT 1 FROM datasets WHERE id=?", (dataset_id,)).fetchone():
            conn.execute("INSERT OR REPLACE INTO app_state(key,value) VALUES('active_id',?)", (str(dataset_id),))
            conn.commit()
            return True
    return False


def get_active_id():
    with db() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key='active_id'").fetchone()
        if row:
            try:
                return int(row["value"])
            except ValueError:
                pass
        row = conn.execute("SELECT id FROM datasets ORDER BY id DESC LIMIT 1").fetchone()
        return row["id"] if row else None


def get_dataset(dataset_id=None):
    dataset_id = dataset_id or get_active_id()
    if dataset_id is None:
        return None
    with db() as conn:
        row = conn.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if not row:
        return None
    data = json.loads(row["data_json"])
    data["_dataset_id"] = row["id"]
    data["_dataset_filename"] = row["filename"]
    data["_created_at"] = row["created_at"]
    return data


def list_datasets():
    with db() as conn:
        return conn.execute("""
            SELECT id, filename, stored_filename, created_at, data_json
            FROM datasets ORDER BY id DESC
        """).fetchall()


def save_dataset(filename, stored_filename, parsed):
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO datasets(filename, stored_filename, created_at, data_json) VALUES (?, ?, ?, ?)",
            (filename, stored_filename, datetime.now().isoformat(timespec="seconds"), json.dumps(parsed, ensure_ascii=False))
        )
        dataset_id = cur.lastrowid
        conn.execute("INSERT OR REPLACE INTO app_state(key,value) VALUES('active_id',?)", (str(dataset_id),))
        conn.commit()
        return dataset_id


def delete_dataset(dataset_id):
    with db() as conn:
        row = conn.execute("SELECT stored_filename FROM datasets WHERE id=?", (dataset_id,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM datasets WHERE id=?", (dataset_id,))
        remaining = conn.execute("SELECT id FROM datasets ORDER BY id DESC LIMIT 1").fetchone()
        if remaining:
            conn.execute("INSERT OR REPLACE INTO app_state(key,value) VALUES('active_id',?)", (str(remaining["id"]),))
        else:
            conn.execute("DELETE FROM app_state WHERE key='active_id'")
        conn.commit()
    stored = row["stored_filename"]
    if stored:
        try:
            os.remove(os.path.join(UPLOAD_DIR, stored))
        except OSError:
            pass
    return True


init_db()


def find_student(query, dataset=None):
    dataset = dataset or get_dataset()
    if not dataset:
        return None
    query = query.strip().lower()
    for student in dataset.get("students", []):
        if str(student.get("prn") or "").lower() == query:
            return student
        if str(student.get("seat_no") or "").lower() == query:
            return student
        if str(student.get("roll_no") or "").lower() == query:
            return student
    return None


def prepare_student(student):
    subjects = student.get("subjects") or []
    passed = failed = au = 0
    display_institute_code = (
        student.get("institute_code")
        or student.get("institute_id")
        or student.get("seat_no")
    )
    for subject in subjects:
        grade = str((subject.get("grade") or {}).get("grade") or "").strip().upper()
        if grade == "FF":
            failed += 1
        elif grade == "AU":
            au += 1
        elif grade:
            passed += 1
        marks = subject.get("marks") or {}
        if marks.get("internal_total") is None:
            ca = marks.get("ca_internal")
            mid = marks.get("mid_internal")
            if isinstance(ca, (int, float)) and isinstance(mid, (int, float)):
                marks["_display_internal_total"] = ca + mid
                marks["_internal_total_derived"] = True
            else:
                marks["_display_internal_total"] = None
                marks["_internal_total_derived"] = False
        else:
            marks["_display_internal_total"] = marks["internal_total"]
            marks["_internal_total_derived"] = False
    student["_display_institute_code"] = display_institute_code
    student["_analytics"] = {
        "subject_count": sum(1 for s in subjects if str((s.get("grade") or {}).get("grade") or "").strip().upper() != "AU"),
        "passed": passed,
        "failed": failed,
        "au": au,
    }
    return student


def clean_filename(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "student")).strip("_") or "student"


def make_result_pdf(student):
    student = prepare_student(student)
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), rightMargin=10*mm, leftMargin=10*mm,
                            topMargin=10*mm, bottomMargin=10*mm,
                            title=f"DBATU Result - {student.get('name', '')}", author="DBATU Results")
    styles = getSampleStyleSheet()
    title = ParagraphStyle("rt", parent=styles["Title"], fontSize=18, leading=22, alignment=TA_CENTER, spaceAfter=4)
    subtitle = ParagraphStyle("sub", parent=styles["Normal"], fontSize=8.5, leading=11, alignment=TA_CENTER, textColor=colors.HexColor("#687386"), spaceAfter=10)
    small = ParagraphStyle("sm", parent=styles["Normal"], fontSize=7.5, leading=9)
    center = ParagraphStyle("ct", parent=small, alignment=TA_CENTER)
    heading = ParagraphStyle("hd", parent=styles["Heading2"], fontSize=11, leading=14, spaceBefore=8, spaceAfter=5)
    story = [Paragraph("DBATU Student Result", title), Paragraph("Bachelor of Technology (Computer Science and Engineering) · Semester II · Summer 2026", subtitle)]
    result = str(student.get("result") or "—")
    result_color = "#16803c" if result.upper() == "PASS" else "#c62828"
    identity = [
        [Paragraph("<b>Name</b>", small), Paragraph(str(student.get("name") or "—"), small), Paragraph("<b>PRN</b>", small), Paragraph(str(student.get("prn") or "—"), small)],
        [Paragraph("<b>Institute Code</b>", small), Paragraph(str(student.get("_display_institute_code") or "—"), small), Paragraph("<b>Result</b>", small), Paragraph(f'<font color="{result_color}"><b>{result}</b></font>', small)],
        [Paragraph("<b>Institute</b>", small), Paragraph(str(student.get("institute") or "—"), small), Paragraph("<b>SGPA</b>", small), Paragraph(str(student.get("sgpa") if student.get("sgpa") is not None else "—"), small)]
    ]
    it = Table(identity, colWidths=[30*mm, 85*mm, 25*mm, 45*mm])
    it.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.4,colors.HexColor("#dfe3ea")), ("BACKGROUND",(0,0),(0,-1),colors.HexColor("#f6f8fb")), ("BACKGROUND",(2,0),(2,-1),colors.HexColor("#f6f8fb")), ("VALIGN",(0,0),(-1,-1),"MIDDLE"), ("LEFTPADDING",(0,0),(-1,-1),6), ("RIGHTPADDING",(0,0),(-1,-1),6), ("TOPPADDING",(0,0),(-1,-1),5), ("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story += [it, Spacer(1, 6)]
    summary = [[Paragraph("<b>Total Marks</b>", center), Paragraph("<b>Grade Points</b>", center), Paragraph("<b>Credits</b>", center)], [Paragraph(str(int(student["total_marks"])) if student.get("total_marks") is not None else "—", center), Paragraph(str(student["total_grade_points"]) if student.get("total_grade_points") is not None else "—", center), Paragraph(str(student["credits_reported"]) if student.get("credits_reported") is not None else "—", center)]]
    st = Table(summary, colWidths=[55*mm,55*mm,55*mm])
    st.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.4,colors.HexColor("#dfe3ea")), ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#f6f8fb")), ("ALIGN",(0,0),(-1,-1),"CENTER"), ("VALIGN",(0,0),(-1,-1),"MIDDLE"), ("TOPPADDING",(0,0),(-1,-1),5), ("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story += [st, Paragraph("Subject-wise Result", heading)]
    headers = ["Subject","Credit","ESE","CA Internal","Mid Internal","Internal Total","Total","Grade","Grade Point","Weighted GP"]
    rows = [[Paragraph(f"<b>{h}</b>", center) for h in headers]]
    for subject in student.get("subjects") or []:
        marks = subject.get("marks") or {}; grade_data = subject.get("grade") or {}; grade = grade_data.get("grade") or "—"; code = str(subject.get("code") or ""); name = str(subject.get("name") or "—")
        ese = "—"
        if marks.get("ese") is not None:
            ese = str(int(marks["ese"])) + ("/" + str(int(marks["ese_max"])) if marks.get("ese_max") else "")
        internal = marks.get("_display_internal_total")
        internal_text = "—" if internal is None else str(int(internal)) + ("*" if marks.get("_internal_total_derived") else "")
        rows.append([Paragraph(f"<b>{name}</b><br/><font size='6.5' color='#687386'>{code}</font>", small), str(subject.get("credit") if subject.get("credit") is not None else "—"), ese, str(int(marks["ca_internal"])) if marks.get("ca_internal") is not None else "—", str(int(marks["mid_internal"])) if marks.get("mid_internal") is not None else "—", internal_text, str(int(marks["total"])) if marks.get("total") is not None else "—", str(grade), str(grade_data.get("grade_point") if grade_data.get("grade_point") is not None else "—"), str(grade_data.get("weighted_grade_point") if grade_data.get("weighted_grade_point") is not None else "—")])
    widths = [67*mm,15*mm,17*mm,22*mm,22*mm,24*mm,17*mm,17*mm,22*mm,24*mm]
    tbl = Table(rows, colWidths=widths, repeatRows=1)
    style = [("GRID",(0,0),(-1,-1),0.35,colors.HexColor("#d9dde5")), ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#eef1f6")), ("VALIGN",(0,0),(-1,-1),"MIDDLE"), ("ALIGN",(1,1),(-1,-1),"CENTER"), ("LEFTPADDING",(0,0),(-1,-1),4), ("RIGHTPADDING",(0,0),(-1,-1),4), ("TOPPADDING",(0,0),(-1,-1),4), ("BOTTOMPADDING",(0,0),(-1,-1),4)]
    for idx, subject in enumerate(student.get("subjects") or [], start=1):
        if str((subject.get("grade") or {}).get("grade") or "").upper() == "FF":
            style += [("BACKGROUND",(0,idx),(-1,idx),colors.HexColor("#fff0f0")), ("TEXTCOLOR",(7,idx),(7,idx),colors.HexColor("#c62828"))]
    tbl.setStyle(TableStyle(style)); story.append(tbl); doc.build(story); buffer.seek(0); return buffer


def page_context(student=None, searched=False, info=None, error=None, dataset=None):
    return render_template("index.html", student=student, searched=searched,
                           exam=(dataset or {}).get("exam", {}), upload_info=info,
                           upload_error=error, datasets=list_datasets(),
                           active_id=(dataset or {}).get("_dataset_id"),
                           active_data=dataset)


@app.route("/", methods=["GET", "POST"])
def index():
    current = get_dataset()
    if request.method == "POST":
        query = request.form.get("query", "").strip()
        if not current or not current.get("students"):
            return page_context(searched=True, error="Please upload and analyse a DBATU result PDF first.", dataset=current)
        student = find_student(query, current)
        if not student:
            return page_context(searched=True, error=f"No student found for: {query}", dataset=current)
        return page_context(prepare_student(student), searched=True, dataset=current)
    return page_context(dataset=current, info=request.args.get("info"), error=request.args.get("error"))


@app.route("/search", methods=["POST"])
def search():
    current = get_dataset()
    query = request.form.get("query", "")
    student = find_student(query, current)
    if not current or not current.get("students"):
        return page_context(searched=True, error="Please upload and analyse a DBATU result PDF first.", dataset=current)
    if not student:
        return page_context(searched=True, error=f"No student found for: {query}", dataset=current)
    return page_context(prepare_student(student), searched=True, dataset=current)


@app.route("/upload", methods=["POST"], endpoint="upload_result_pdf")
def upload():
    file = request.files.get("pdf_file")
    if not file or not file.filename:
        return redirect(url_for("index", error="Please choose a DBATU result PDF first."))
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(file.filename))
    if not filename.lower().endswith(".pdf"):
        return redirect(url_for("index", error="Only PDF files are supported."))
    # Avoid overwriting an existing uploaded PDF.
    stem, ext = os.path.splitext(filename)
    stored = filename; n = 2
    while os.path.exists(os.path.join(UPLOAD_DIR, stored)):
        stored = f"{stem}_{n}{ext}"; n += 1
    path = os.path.join(UPLOAD_DIR, stored)
    try:
        file.save(path)
        parsed = parse_pdf(path)
        save_dataset(filename, stored, parsed)
        info = {"filename": filename, "students": len(parsed.get("students", [])), "subjects": len(parsed.get("subjects", [])), "pages": parsed.get("summary", {}).get("pages", 0)}
        return page_context(info=info, dataset=get_dataset())
    except Exception as exc:
        try: os.remove(path)
        except OSError: pass
        return redirect(url_for("index", error=f"Could not analyse this PDF: {exc}"))


@app.route("/dataset/<int:dataset_id>/use", methods=["POST"])
def use_dataset(dataset_id):
    if not set_active(dataset_id):
        return redirect(url_for("index", error="Result record not found."))
    return redirect(url_for("index"))


@app.route("/dataset/<int:dataset_id>/delete", methods=["POST"])
def remove_dataset(dataset_id):
    if not delete_dataset(dataset_id):
        return redirect(url_for("index", error="Result record not found."))
    return redirect(url_for("index", info="Result record deleted."))


@app.route("/download/<prn>")
def download_result(prn):
    current = get_dataset()
    student = find_student(prn, current)
    if not student:
        return "Student not found", 404
    pdf = make_result_pdf(student)
    filename = f"DBATU_Result_{clean_filename(student.get('name'))}_{clean_filename(student.get('prn'))}.pdf"
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


if __name__ == "__main__":
    app.run(debug=True)
