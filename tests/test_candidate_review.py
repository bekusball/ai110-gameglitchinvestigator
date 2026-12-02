from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from repair.developer import DeveloperReportService, InvalidDeveloperKeyError, ReviewError, initialize_developer_key
from repair.jobs import RepairQueue
from repair.previews import load_validated_artifact
from repair.reporting import ReportService
from repair.storage import ReportStore
from repair.verification import VerificationStore
from repair_test_support import RUN_ID, player_report_records, records, snapshot, verified_records


@pytest.mark.parametrize(("record_fixture", "edited_file"), [
    ("verified_records", "logic_utils.py"),
    ("player_report_records", "app.py"),
])
def test_developer_can_review_and_decide_for_confirmed_candidate(request, record_fixture, edited_file):
    verified_records: Path = request.getfixturevalue(record_fixture)
    store = ReportStore(verified_records / "reports.sqlite3")
    service = ReportService(store)
    player = service.create_identity()
    report_id = service.submit_report(
        player, submission_id="legacy", description="Hint points the wrong way", snapshot=snapshot(),
    )["id"]
    artifact = load_validated_artifact(RUN_ID, local_root=verified_records)
    queue = RepairQueue(store)
    claim = queue.claim_next()
    assert claim and queue.dispatch(claim)
    assert queue.finish(claim, "validated", investigation_id=RUN_ID, candidate_digest=artifact.digest)

    key_path = verified_records / "developer-key.json"
    key = initialize_developer_key(key_path)
    inbox = DeveloperReportService(store.path, credential_path=key_path, local_root=verified_records)
    with pytest.raises(InvalidDeveloperKeyError):
        inbox.record_decision(player, report_id, "approved")

    service.start_preview(player, report_id)
    previews = VerificationStore(store)
    request = previews.claim()
    assert request and previews.ready(request.id, "test-password")
    service.save_feedback(player, report_id, request.id, "resolved")
    assert service.preview_state(player, report_id)["decision"] is None
    shown = inbox.get_report(key, report_id)
    assert shown["candidate"]["feedback"] == "resolved"
    assert edited_file in shown["candidate"]["diff"]
    approved = inbox.record_decision(key, report_id, "approved")
    assert approved["candidate_digest"] == artifact.digest
    assert service.preview_state(player, report_id)["decision"] == "approved"
    assert service.preview_state(service.create_identity(), report_id) is None
    assert inbox.record_decision(key, report_id, "approved") == approved
    with pytest.raises(ReviewError, match="different decision"):
        inbox.record_decision(key, report_id, "rejected")

    # Simulate reopening the previous MVP's v6 database, which has the
    # same review tables but predates the player's AI submission notice.
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("ALTER TABLE candidate_reviews RENAME TO saved_reviews")
        ReportStore._add_developer_reviews(db)
        db.execute("INSERT INTO candidate_reviews SELECT * FROM saved_reviews")
        db.execute("DROP TABLE saved_reviews")
        db.execute("ALTER TABLE reports DROP COLUMN ai_notice_version")
        db.execute("ALTER TABLE candidate_previews DROP COLUMN audience")
        db.execute("PRAGMA user_version = 6")
    upgraded = ReportStore(store.path)
    with upgraded._connection(read_only=True) as db:
        assert db.execute("SELECT ai_notice_version FROM reports WHERE id = ?", (report_id,)).fetchone()[0] == 0
    assert inbox.record_decision(key, report_id, "approved") == approved

    with upgraded._connection() as db:
        db.execute("UPDATE candidate_reviews SET candidate_digest = ? WHERE report_id = ?", ("f" * 64, report_id))
    assert service.preview_state(player, report_id)["decision"] is None


@pytest.mark.parametrize(("decision", "feedback", "visible"), [
    ("approved", "resolved", "approved"),
    ("approved", "still_broken", None),
    ("rejected", "resolved", None),
    ("rejected", "still_broken", None),
])
def test_developer_decision_before_feedback_stays_private(verified_records, decision, feedback, visible):
    store = ReportStore(verified_records / "reports.sqlite3")
    service = ReportService(store)
    player = service.create_identity()
    report_id = service.submit_report(
        player, submission_id="early-review", description="Hint points the wrong way", snapshot=snapshot(),
    )["id"]
    artifact = load_validated_artifact(RUN_ID, local_root=verified_records)
    queue = RepairQueue(store)
    claim = queue.claim_next()
    assert claim and queue.dispatch(claim)
    assert queue.finish(claim, "validated", investigation_id=RUN_ID, candidate_digest=artifact.digest)
    credential_path = verified_records / "developer-key.json"
    key = initialize_developer_key(credential_path)
    inbox = DeveloperReportService(store.path, credential_path=credential_path, local_root=verified_records)
    assert inbox.record_decision(key, report_id, decision)["decision"] == decision
    with pytest.raises(ReviewError, match="changed"):
        inbox.record_decision(key, report_id, decision, expected_digest="f" * 64)
    assert service.preview_state(player, report_id)["decision"] is None

    service.start_preview(player, report_id)
    previews = VerificationStore(store)
    request = previews.claim()
    assert request and previews.ready(request.id, "test-password")
    service.save_feedback(player, report_id, request.id, feedback)
    assert service.preview_state(player, report_id)["decision"] == visible
    assert service.preview_state(service.create_identity(), report_id) is None
