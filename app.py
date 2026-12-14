import logging
import os
import sys
import time
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from flask import Flask, jsonify, request
import psycopg2
from werkzeug.utils import secure_filename

logging.basicConfig(
    stream=sys.stdout,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("notes-app")

app = Flask(__name__)

s3 = boto3.client(
    "s3",
    endpoint_url=os.environ.get("S3_ENDPOINT") or None,
    aws_access_key_id=os.environ.get("S3_KEY", "notesadmin"),
    aws_secret_access_key=os.environ.get("S3_SECRET", "NotesS3Pass2026"),
    region_name=os.environ.get("AWS_REGION", "us-east-1"),
    config=Config(signature_version="s3v4"),
)
BUCKET = os.environ.get("S3_BUCKET", "notes-bucket")

_db_initialized = False


def get_conn(retries=3, delay=0.3):
    global _db_initialized
    dsn = os.environ["DATABASE_URL"]
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            conn = psycopg2.connect(dsn, connect_timeout=10)
            if not _db_initialized:
                with conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS notes (
                            id SERIAL PRIMARY KEY,
                            text TEXT NOT NULL,
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        );
                        CREATE TABLE IF NOT EXISTS attachments (
                            id SERIAL PRIMARY KEY,
                            note_id INT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
                            s3_key TEXT NOT NULL
                        );
                        """
                    )
                _db_initialized = True
            return conn
        except Exception as exc:
            last_err = exc
            logger.warning("DB connection attempt %s/%s failed: %s", attempt, retries, exc)
            if attempt < retries:
                time.sleep(delay)
    raise last_err


def ensure_bucket():
    try:
        s3.head_bucket(Bucket=BUCKET)
    except ClientError:
        s3.create_bucket(Bucket=BUCKET)


@app.get("/")
def index():
    return jsonify(service="notes-app", status="running", pod=os.environ.get("HOSTNAME", "local"))


@app.get("/health")
def health():
    return jsonify(status="ok"), 200


@app.get("/ready")
def ready():
    try:
        with get_conn(retries=1) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
        return jsonify(status="ready"), 200
    except Exception as exc:
        logger.error("Readiness check failed: %s", exc)
        return jsonify(status="db unavailable"), 503


@app.get("/notes")
def list_notes():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, text FROM notes ORDER BY id DESC LIMIT 50")
        rows = cur.fetchall()
    return jsonify([{"id": r[0], "text": r[1]} for r in rows]), 200


@app.post("/notes")
def create_note():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify(error="text is required"), 400
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO notes (text) VALUES (%s) RETURNING id, text", (text,))
        row = cur.fetchone()
    logger.info("Created note id=%s", row[0])
    return jsonify(id=row[0], text=row[1]), 201


@app.post("/notes/<int:note_id>/attachments")
def attach(note_id):
    if "file" not in request.files:
        return jsonify(error="file is required"), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify(error="empty filename"), 400

    ensure_bucket()
    key = f"notes/{note_id}/{uuid.uuid4()}-{secure_filename(f.filename)}"
    s3.upload_fileobj(f, BUCKET, key)

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM notes WHERE id = %s", (note_id,))
        if cur.fetchone() is None:
            return jsonify(error="note not found"), 404
        cur.execute(
            "INSERT INTO attachments (note_id, s3_key) VALUES (%s, %s) RETURNING id",
            (note_id, key),
        )
        att_id = cur.fetchone()[0]

    logger.info("Uploaded attachment id=%s for note_id=%s key=%s", att_id, note_id, key)
    return jsonify(id=att_id, key=key), 201


@app.get("/attachments/<int:att_id>/url")
def attachment_url(att_id):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT s3_key FROM attachments WHERE id = %s", (att_id,))
        row = cur.fetchone()
    if row is None:
        return jsonify(error="not found"), 404
    url = s3.generate_presigned_url(
        "get_object", Params={"Bucket": BUCKET, "Key": row[0]}, ExpiresIn=300
    )
    return jsonify(url=url), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
