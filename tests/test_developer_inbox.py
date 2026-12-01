from getpass import GetPassWarning
from hashlib import sha256
import json
import re
import sqlite3
import warnings

import pytest

from game_state import new_round
from repair import developer, storage
from repair.diagnostics import capture_snapshot
from repair.reporting import ReportService
from scripts import developer_inbox


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    # A provisioned credential independent of the initialization implementation.
    credential_path = tmp_path / "developer-key.json"
    key = "ggi_dev_" + "a" * 64
    credential_path.write_text(json.dumps({
        "schema_version": 1, "key_sha256": sha256(key.encode("ascii")).hexdigest(),
    }), encoding="utf-8")
    db_path = tmp_path / "reports # inbox.sqlite3"
    monkeypatch.setattr(developer, "DEFAULT_CREDENTIAL_PATH", credential_path)
    monkeypatch.setattr(storage, "DEFAULT_DB_PATH", db_path)
    monkeypatch.setattr(developer_inbox, "getpass", lambda prompt: key)
    return db_path, credential_path, key


@pytest.fixture
def reports(inbox):
    db_path, _, _ = inbox
    service = ReportService(storage.ReportStore(db_path))
    codes = [service.create_identity(), service.create_identity()]
    snapshot = capture_snapshot(new_round(randint=lambda low, high: 50), [], {
        "revision": "a" * 40, "digest": "b" * 64,
    })
    rows = [service.submit_report(
        code, submission_id="first", description=description,
        expected_behavior="Point toward the secret", snapshot=snapshot,
    ) for code, description in zip(codes, ["Wrong hint 🎮\n\x1b[31m", "Wrong score"])]
    # Equal timestamps exercise deterministic ordering independently of clock speed.
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE reports SET created_at = '2026-11-25T12:00:00+00:00'")
    for row in rows:
        row["created_at"] = "2026-11-25T12:00:00+00:00"
    return codes, rows, snapshot


def test_init_displays_key_only_after_persisting_its_hash(inbox, capsys):
    db_path, credential_path, _ = inbox
    credential_path.unlink()
    assert developer_inbox.main(["init"]) == 0
    output = capsys.readouterr()
    keys = re.findall(r"ggi_dev_[0-9a-f]{64}", output.out)
    assert len(keys) == 1
    document = json.loads(credential_path.read_text(encoding="utf-8"))
    assert document == {
        "schema_version": 1, "key_sha256": sha256(keys[0].encode("ascii")).hexdigest(),
    }
    assert keys[0] not in credential_path.read_text(encoding="utf-8")
    assert output.err == ""
    assert not db_path.exists(), "Key setup must not create the reports database"


def test_init_does_not_replace_existing_key(inbox, capsys):
    _, credential_path, key = inbox
    original = credential_path.read_bytes()
    assert developer_inbox.main(["init"]) == 1
    output = capsys.readouterr()
    assert "already" in output.err
    assert output.out == ""
    assert key not in output.err
    assert credential_path.read_bytes() == original


def test_init_creates_missing_credential_directory(inbox, monkeypatch, capsys):
    _, credential_path, _ = inbox
    target = credential_path.parent / "new-local" / "developer-key.json"
    monkeypatch.setattr(developer, "DEFAULT_CREDENTIAL_PATH", target)
    assert developer_inbox.main(["init"]) == 0
    assert target.is_file()
    assert "ggi_dev_" in capsys.readouterr().out


def test_init_failure_does_not_print_a_key(inbox, monkeypatch, capsys):
    _, credential_path, _ = inbox
    # A file cannot be the parent directory of a new credential.
    monkeypatch.setattr(developer, "DEFAULT_CREDENTIAL_PATH", credential_path / "key.json")
    assert developer_inbox.main(["init"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "credential" in output.err.lower()
    assert "ggi_dev_" not in output.err


def test_list_all_owners_has_only_summary_fields(inbox, reports, capsys):
    _, _, key = inbox
    _, rows, _ = reports
    assert developer_inbox.main(["list"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == sorted(rows, key=lambda row: row["id"], reverse=True)
    assert output.err == ""
    assert key not in output.out
    assert "\x1b" not in output.out, "Untrusted report text must not control the terminal"


def test_show_returns_exact_snapshot_without_internal_fields(inbox, reports, capsys):
    _, rows, snapshot = reports
    assert developer_inbox.main(["show", rows[0]["id"]]) == 0
    assert json.loads(capsys.readouterr().out) == {**rows[0], "snapshot": snapshot}


def test_list_orders_by_time_before_id(inbox, reports, capsys):
    db_path, _, _ = inbox
    _, rows, _ = reports
    older, newer = sorted(rows, key=lambda row: row["id"], reverse=True)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE reports SET created_at = ? WHERE id = ?",
                   ("2026-11-26T12:00:00+00:00", newer["id"]))
    assert developer_inbox.main(["list"]) == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)] == [newer["id"], older["id"]]


def test_empty_database_returns_empty_list(inbox, capsys):
    storage.ReportStore(inbox[0])
    assert developer_inbox.main(["list"]) == 0
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.parametrize("entered", ["", "invalid PRIVATE", "ggi_dev_" + "b" * 64,
                                   "ggi_" + "a" * 64])
def test_invalid_key_is_rejected_before_database_access(inbox, monkeypatch, capsys, entered):
    monkeypatch.setattr(developer_inbox, "getpass", lambda prompt: entered)
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: pytest.fail("Opened database before authentication"))
    assert developer_inbox.main(["list"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == "Developer key is invalid."


def test_real_player_code_cannot_open_developer_inbox(inbox, reports, monkeypatch, capsys):
    codes, _, _ = reports
    monkeypatch.setattr(developer_inbox, "getpass", lambda prompt: codes[0])
    assert developer_inbox.main(["list"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == "Developer key is invalid."


@pytest.mark.parametrize("content", [None, "PRIVATE not json", "[]", '{}',
    '{"schema_version":2,"key_sha256":"' + '0' * 64 + '"}',
    '{"schema_version":true,"key_sha256":"' + '0' * 64 + '"}',
    '{"schema_version":1,"key_sha256":"bad"}', "x" * 2048])
def test_missing_or_malformed_credentials_fail_closed(inbox, monkeypatch, capsys, content):
    _, credential_path, _ = inbox
    if content is None:
        credential_path.unlink()
    else:
        credential_path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: pytest.fail("Read reports with unusable credentials"))
    assert developer_inbox.main(["list"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "credential" in output.err.lower()
    assert "PRIVATE" not in output.err


def test_missing_database_is_not_created(inbox, capsys):
    assert developer_inbox.main(["list"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "storage" in output.err.lower()
    assert not inbox[0].exists()


@pytest.mark.parametrize("version", [0, 1, storage.DATABASE_VERSION + 1, 99])
def test_schema_version_is_rejected_without_migration(inbox, capsys, version):
    db_path, _, _ = inbox
    storage.ReportStore(db_path)
    with sqlite3.connect(db_path) as db:
        db.execute(f"PRAGMA user_version = {version}")
    before = db_path.read_bytes()
    assert developer_inbox.main(["list"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "schema" in output.err.lower()
    assert db_path.read_bytes() == before


def test_reads_use_read_only_connection_and_preserve_database(inbox, reports, monkeypatch, capsys):
    db_path, _, _ = inbox
    _, rows, _ = reports
    before = db_path.read_bytes()
    connect = sqlite3.connect
    connections = []

    def connect_and_try_write(*args, **kwargs):
        db = connect(*args, **kwargs)
        try:
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                db.execute("CREATE TABLE forbidden_write (value TEXT)")
        except BaseException:
            db.close()
            raise
        connections.append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", connect_and_try_write)
    assert developer_inbox.main(["list"]) == 0
    assert developer_inbox.main(["show", rows[1]["id"]]) == 0
    capsys.readouterr()
    assert len(connections) == 2
    for db in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            db.execute("SELECT 1")
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("report_id", ["missing", "' OR 1=1 --", " ", "x" * 129])
def test_unavailable_report_returns_no_data(inbox, reports, capsys, report_id):
    assert developer_inbox.main(["show", report_id]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == "Report unavailable."


@pytest.mark.parametrize("kind", ["corrupt_database", "missing_table", "corrupt_snapshot"])
def test_storage_failure_does_not_leak_backend_data(inbox, reports, capsys, kind):
    db_path, _, _ = inbox
    _, rows, _ = reports
    if kind == "corrupt_database":
        db_path.write_bytes(b"PRIVATE not sqlite")
    else:
        with sqlite3.connect(db_path) as db:
            if kind == "missing_table":
                db.execute("DROP TABLE reports")
            else:
                db.execute("UPDATE reports SET snapshot_json = 'PRIVATE broken JSON'")
    before = db_path.read_bytes()
    assert developer_inbox.main(["show", rows[0]["id"]]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "storage" in output.err.lower()
    assert "PRIVATE" not in output.err
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("failure", [EOFError, OSError, GetPassWarning, KeyboardInterrupt])
def test_private_prompt_failures(inbox, monkeypatch, capsys, failure):
    def unavailable(prompt):
        assert prompt == "Developer key: "
        if failure is GetPassWarning:
            warnings.warn("PRIVATE cannot hide input", GetPassWarning)
            pytest.fail("Must stop before falling back to echoed input")
        raise failure("PRIVATE input failure")

    monkeypatch.setattr(developer_inbox, "getpass", unavailable)
    assert developer_inbox.main(["list"]) == (130 if failure is KeyboardInterrupt else 1)
    output = capsys.readouterr()
    assert output.out == ""
    assert ("cancelled" if failure is KeyboardInterrupt else "interactive terminal") in output.err
    assert "PRIVATE" not in output.err


def test_key_replacement_invalidates_old_key(inbox, reports, monkeypatch, capsys):
    _, credential_path, old_key = inbox
    credential_path.unlink()
    assert developer_inbox.main(["init"]) == 0
    match = re.search(r"ggi_dev_[0-9a-f]{64}", capsys.readouterr().out)
    assert match is not None, "Key initialization must print the new key"
    new_key = match.group()
    assert new_key != old_key
    assert developer_inbox.main(["list"]) == 1
    assert "invalid" in capsys.readouterr().err
    monkeypatch.setattr(developer_inbox, "getpass", lambda prompt: new_key)
    assert developer_inbox.main(["list"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
