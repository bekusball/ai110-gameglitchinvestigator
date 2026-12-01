"""Streamlit controls for submitting and recovering player reports."""

from uuid import uuid4

import streamlit as st

from repair.diagnostics import capture_snapshot
from repair.queue_log import configure_queue_logging
from repair.reporting import InvalidRecoveryCodeError, ReportService
from repair.storage import AI_NOTICE_VERSION, ReportStore, StorageError, SubmissionConflictError


_INVESTIGATION_LABELS = {
    "not_queued": "Not queued",
    "queued": "Queued",
    "investigating": "Investigating",
    "simulated_complete": "Simulation complete",
    "validated": "Validated",
    "unsupported": "Unsupported",
    "failed": "Failed",
    "attempts_exhausted": "Attempts exhausted",
}
_INVESTIGATION_EXPLANATIONS = {
    "not_queued": "This report was saved before the investigation queue was available.",
    "simulation_only": "The demo found a reversed hint in the saved gameplay. No fix was generated.",
    "no_matching_hint": "The demo only supports reports with a reversed hint in the saved gameplay.",
    "setup_failed": "The worker could not start the investigation after retrying.",
    "setup_expired": "The worker did not start the investigation before its claim expired.",
    "generation_error": "The worker could not generate a candidate. Check the worker terminal for details.",
    "failed_checks": "The candidate did not pass validation.",
    "provider_declined": "The AI could not propose a testable repair for this report.",
    "source_mismatch": "The report came from a different version of the game.",
    "no_ai_notice": "This report was saved before the AI submission notice. Submit it again to request AI repair.",
    "private_credentials": "The report contains private credentials. Remove them before submitting again.",
    "outcome_unknown": "The worker did not record the attempt's outcome before its claim expired.",
}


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
        "Submitting allows the live repair worker to send your description, expected behavior, "
        "and selected gameplay diagnostics to OpenAI for repair. "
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

    configure_queue_logging()
    try:
        report = ReportService(ReportStore()).submit_report(
            code, submission_id=submission_id, description=description,
            expected_behavior=expected, snapshot=draft["snapshot"], ai_notice_version=AI_NOTICE_VERSION,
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

    if code is not None:
        # A normal Streamlit rerun reloads the history below. Avoid interrupting
        # text that has yet to be submitted from the report form.
        st.button("Refresh reports", disabled=draft_open)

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
        progress = report["investigation_status"]
        status = _INVESTIGATION_LABELS.get(progress or "", "Received")
        with st.expander(f"{status} · {report['created_at']}"):
            explanation = _INVESTIGATION_EXPLANATIONS.get(report["investigation_reason"] or progress or "")
            if explanation:
                st.caption(explanation)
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
    _history(code, draft_open=draft is not None)
