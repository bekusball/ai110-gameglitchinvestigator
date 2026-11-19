"""Streamlit controls for submitting and recovering player reports."""

from uuid import uuid4

import streamlit as st

from repair.diagnostics import capture_snapshot
from repair.reporting import InvalidRecoveryCodeError, ReportService
from repair.storage import ReportStore, StorageError, SubmissionConflictError


def _create_identity() -> None:
    try:
        code = ReportService(ReportStore()).create_identity()
    except StorageError:
        st.error("Could not create your recovery code. Try again to open the report form.")
        return
    st.session_state["report_code"] = code
    st.session_state["show_report_code"] = True


def _report_form(draft, code: str) -> None:
    st.caption(
        "This report includes game state and recent gameplay from when you opened the form. "
        "Please leave out personal information and recovery codes."
    )
    submission_id = draft["submission_id"]
    with st.form(f"bug_report_{submission_id}"):
        description = st.text_area(
            "What went wrong?", help="Required. Up to 2,000 characters.",
        )
        expected = st.text_area(
            "What did you expect?", help="Optional. Up to 1,000 characters.",
        )
        submitted = st.form_submit_button("Submit report")

    if not submitted:
        return

    try:
        report = ReportService(ReportStore()).submit_report(
            code, submission_id=submission_id, description=description,
            expected_behavior=expected, snapshot=draft["snapshot"],
        )
    except SubmissionConflictError:
        st.error("This draft was already saved with different text. Retry with the original text or start a new report.")
    except InvalidRecoveryCodeError:
        st.error("This recovery code is invalid. Close the draft to restore your history.")
    except StorageError:
        st.error("Could not confirm the report was saved. Try again with this draft.")
    except ValueError as error:
        st.error(f"Check your report. {error}")
    else:
        st.session_state["report_confirmation"] = report["id"]
        del st.session_state["report_draft"]
        st.rerun()


def _history(code: str | None, *, draft_open: bool) -> None:
    st.subheader("My reports")
    restored_code = None
    if not draft_open:
        with st.form("restore_report_history", clear_on_submit=True):
            entered_code = st.text_input("Recovery code", type="password")
            if st.form_submit_button("Restore report history"):
                restored_code = entered_code.strip()

    if code is None and restored_code is None:
        st.caption("Use your recovery code to see reports from an earlier session.")
        return

    try:
        service = ReportService(ReportStore())
        if restored_code is not None:
            try:
                reports = service.list_reports(restored_code)
            except InvalidRecoveryCodeError:
                st.error("Recovery code is invalid.")
                if code is None:
                    return
                reports = service.list_reports(code)
            else:
                st.session_state["report_code"] = restored_code
                st.session_state.pop("show_report_code", None)
                st.session_state.pop("report_confirmation", None)
                st.session_state["report_history_restored"] = True
                st.rerun()
        else:
            reports = service.list_reports(code)
    except InvalidRecoveryCodeError:
        st.error("Recovery code is invalid. Restore report history with your saved code.")
        return
    except StorageError:
        st.error("Could not load your reports. Try again in a moment.")
        return

    if st.session_state.pop("report_history_restored", False):
        st.success("Report history restored.")
    if not reports:
        st.caption("Your submitted reports will appear here.")
    for report in reports:
        with st.expander(f"{report['status'].capitalize()} · {report['created_at']}"):
            st.text(report["description"])
            if report["expected_behavior"]:
                st.caption("Expected behavior")
                st.text(report["expected_behavior"])
            st.caption(f"Report ID {report['id']}")


def render_reporting(state, events) -> None:
    st.divider()
    if "report_draft" not in st.session_state and st.button("Report a bug"):
        try:
            snapshot = capture_snapshot(state, events)
        except ValueError:
            st.error("Could not capture the game state. Try opening the report again.")
        else:
            st.session_state["report_draft"] = {
                "submission_id": str(uuid4()), "snapshot": snapshot,
            }
            st.session_state.pop("report_confirmation", None)
            if "report_code" not in st.session_state:
                _create_identity()

    draft = st.session_state.get("report_draft")
    if draft is not None and st.button("Cancel report"):
        del st.session_state["report_draft"]
        st.rerun()
    if draft is not None and "report_code" not in st.session_state:
        if st.button("Retry report setup"):
            _create_identity()

    code = st.session_state.get("report_code")
    if code is not None and st.session_state.get("show_report_code"):
        with st.expander("Save your recovery code", expanded=True):
            st.caption("Keep this code private. Use it to return to your reports after closing the game.")
            st.code(code, language=None)
    if draft is not None and code is not None:
        _report_form(draft, code)
    report_id = st.session_state.get("report_confirmation")
    if report_id is not None:
        st.success(f"Report {report_id} · Received")
        st.caption("Automated investigation is not available yet.")
    _history(code, draft_open=draft is not None)
