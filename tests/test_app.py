import io
from unittest.mock import MagicMock, patch
import app as notes_app


def test_health():
    client = notes_app.app.test_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


def test_ready_db_unavailable():
    client = notes_app.app.test_client()
    with patch.object(notes_app, "get_conn", side_effect=RuntimeError("db down")):
        resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.get_json()["status"] == "db unavailable"


def test_attachment_upload_and_presigned_url():
    client = notes_app.app.test_client()
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_cur.fetchone.side_effect = [(1,), (42,), ("notes/1/test.txt",)]
    mock_conn.__enter__.return_value = mock_conn
    mock_cur.__enter__.return_value = mock_cur
    mock_conn.cursor.return_value = mock_cur

    with patch.object(notes_app, "get_conn", return_value=mock_conn), \
         patch.object(notes_app, "ensure_bucket"), \
         patch.object(notes_app.s3, "upload_fileobj") as mock_up, \
         patch.object(notes_app.s3, "generate_presigned_url", return_value="http://s3/signed") as mock_url:

        up_resp = client.post(
            "/notes/1/attachments",
            data={"file": (io.BytesIO(b"hello cloud"), "test.txt")},
            content_type="multipart/form-data",
        )
        assert up_resp.status_code == 201
        assert up_resp.get_json()["id"] == 42
        mock_up.assert_called_once()

        url_resp = client.get("/attachments/42/url")
        assert url_resp.status_code == 200
        assert url_resp.get_json()["url"] == "http://s3/signed"
        mock_url.assert_called_once()
