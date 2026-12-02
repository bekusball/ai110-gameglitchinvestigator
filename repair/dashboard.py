"""Developer review panel inside the live game's Settings sidebar."""

from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event

from pandas import DataFrame
import streamlit as st

from repair.developer import DeveloperCredentialError, DeveloperReportService, InvalidDeveloperKeyError, ReviewError
from repair.previews import PREVIEW_URL, PREVIEW_USER
from repair.storage import StorageError
from repair.verification import VerificationError


_SWITCH = "developer_dashboard_open"
_INPUT = "developer_dashboard_key_input"
_KEY = "developer_dashboard_session_key"
_ERROR = "developer_dashboard_login_error"
_ACTION_ERROR = "developer_dashboard_action_error"
_FILTER = "developer_dashboard_validated_only"
_REPORT = "developer_dashboard_report"
_REPORT_LOAD = "developer_dashboard_report_load"
_AUTH_ERRORS = (DeveloperCredentialError, InvalidDeveloperKeyError)
_REPORT_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="dashboard-report")


@dataclass(frozen=True)
class _ReportLoad:
    report_id: str
    cancelled: Event
    future: Future[dict | None]


def _cancel_report_load() -> None:
    if load := st.session_state.pop(_REPORT_LOAD, None):
        load.cancelled.set()
        load.future.cancel()


def _read_report(service: DeveloperReportService, key: str, report_id: str, cancelled: Event) -> dict | None:
    def checkpoint() -> None:
        if cancelled.is_set():
            raise CancelledError

    checkpoint()
    report = service.get_report(key, report_id, checkpoint=checkpoint)
    checkpoint()
    return report


def _clear_dashboard_session() -> None:
    _cancel_report_load()
    for key in (_INPUT, _KEY, _ERROR, _ACTION_ERROR, _FILTER, _REPORT):
        st.session_state.pop(key, None)


def _close_dashboard() -> None:
    _clear_dashboard_session()
    st.session_state[_SWITCH] = False


def _unlock_dashboard(service: DeveloperReportService) -> None:
    submitted = st.session_state.pop(_INPUT, "")
    st.session_state.pop(_ERROR, None)
    try:
        service.authenticate(submitted)
    except _AUTH_ERRORS as error:
        st.session_state[_ERROR] = str(error)
    else:
        st.session_state[_KEY] = submitted


def _login_form(service: DeveloperReportService) -> None:
    if message := st.session_state.get(_ERROR):
        st.error(message)
    with st.form("developer_dashboard_login"):
        st.text_input("Developer key", type="password", key=_INPUT)
        st.form_submit_button("Unlock dashboard", on_click=_unlock_dashboard, args=(service,))


def _row_style(row) -> list[str]:
    muted = row["Investigation"] != "Validated" or row["Decision"] == "Rejected"
    return ["color: #777777" if muted else ""] * len(row)


def _report_table(reports) -> None:
    frame = DataFrame([{
        "Report": report["description"],
        "Submitted (UTC)": report["created_at"],
        "Investigation": (report["investigation_status"] or "").replace("_", " ").capitalize(),
        "Decision": (report["decision"] or "").capitalize(),
    } for report in reports])
    st.dataframe(frame.style.apply(_row_style, axis=1), hide_index=True, width="stretch")


def _review_action(action, *args, refresh_report=False, **kwargs) -> None:
    try:
        action(st.session_state.get(_KEY), *args, **kwargs)
    except _AUTH_ERRORS as error:
        _clear_dashboard_session()
        st.session_state[_ERROR] = str(error)
    except (ReviewError, VerificationError, StorageError) as error:
        st.session_state[_ACTION_ERROR] = str(error)
    else:
        if refresh_report:
            _cancel_report_load()


def _review_controls(service: DeveloperReportService, key: str, report_id: str, candidate: dict) -> None:
    digest = candidate["candidate_digest"]
    preview = service.preview_state(key, report_id)
    status = preview["status"] if preview else None
    st.markdown("**Review preview**")
    if status == "ready" and not preview["password"]:
        st.caption("The preview has expired. Refresh after it closes.")
    elif status:
        st.caption(f"Preview status · {status.capitalize()}")
    if status in ("queued", "starting", "ready", "stopping"):
        if preview["password"]:
            st.caption(f"Sign in as `{PREVIEW_USER}` with this preview password.")
            st.code(preview["password"], language=None)
            st.link_button("Open review preview", PREVIEW_URL)
        st.button("Stop review preview", key=f"review-stop-{preview['id']}", disabled=status == "stopping",
                  on_click=_review_action, args=(service.stop_preview, report_id, preview["id"]))
    else:
        st.button("Start review preview", key=f"review-start-{report_id}-{digest}",
                  on_click=_review_action, args=(service.start_preview, report_id),
                  kwargs={"expected_digest": digest})

    decision = candidate["decision"]
    if decision:
        st.caption(f"Decision · {decision.capitalize()}")
    approve, reject = st.columns(2)
    for column, label, value in ((approve, "Approve", "approved"), (reject, "Reject", "rejected")):
        column.button(label, key=f"review-{value}-{report_id}-{digest}", disabled=decision is not None,
                      on_click=_review_action, args=(service.record_decision, report_id, value),
                      kwargs={"expected_digest": digest, "refresh_report": True})


@st.fragment(run_every=0.2)
def _poll_report(load: _ReportLoad) -> None:
    if st.session_state.get(_REPORT_LOAD) is load and load.future.done():
        st.rerun()


def _report_details(service: DeveloperReportService, key: str, report_id: str | None) -> None:
    details = st.empty()
    if report_id is None:
        _cancel_report_load()
        return

    load = st.session_state.get(_REPORT_LOAD)
    if load is None or load.report_id != report_id:
        _cancel_report_load()
        cancelled = Event()
        future = _REPORT_READS.submit(_read_report, service, key, report_id, cancelled)
        load = _ReportLoad(report_id, cancelled, future)
        st.session_state[_REPORT_LOAD] = load
    if not load.future.done():
        details.info("Loading report details…")
        _poll_report(load)
        return

    try:
        report = load.future.result()
    except (StorageError, ReviewError) as error:
        details.error(str(error))
        return
    if report is None:
        details.info("This report is unavailable. Refresh the dashboard and try again.")
        return

    with details.container(), st.expander("More info", expanded=True):
        st.caption(f"Report {report_id}")
        st.text(report["description"])
        if report["expected_behavior"]:
            st.caption("Expected behavior")
            st.text(report["expected_behavior"])
        if attempts := service.dashboard_attempts(key, report_id):
            st.caption("Investigation attempts")
            st.dataframe(attempts, hide_index=True, width="stretch")
        candidate = report.get("candidate")
        if candidate is None:
            st.caption("A validated candidate is not available for this report.")
            return
        if candidate["feedback"]:
            st.caption(f"Player feedback · {candidate['feedback'].replace('_', ' ').capitalize()}")
        if reason := candidate.get("evidence_error"):
            st.error(reason)
            return
        st.caption("Candidate diff")
        st.code(candidate["diff"], language="diff")
        st.caption("Validation")
        st.dataframe([{"Check": label, **check} for label, check in candidate["checks"].items()],
                     hide_index=True, width="stretch")
        _review_controls(service, key, report_id, candidate)


@st.dialog("Developer dashboard", width="large", on_dismiss=_close_dashboard)
def _dashboard_panel() -> None:
    if st.button("Close dashboard", on_click=_close_dashboard):
        st.rerun()
    service = DeveloperReportService()
    key = st.session_state.get(_KEY)
    if key is None:
        _login_form(service)
        return
    try:
        st.button("Refresh dashboard", on_click=_cancel_report_load)
        if message := st.session_state.pop(_ACTION_ERROR, None):
            st.error(message)
        validated_only = st.checkbox("Validated only", value=True, key=_FILTER)
        reports = service.list_dashboard_reports(key, validated_only=validated_only)
        if not reports:
            _cancel_report_load()
            st.info("No validated reports." if validated_only else "No player reports.")
            return
        _report_table(reports)
        labels = {report["id"]: f"{report['description'][:64]} · {report['id'][:8]}" for report in reports}
        report_id = st.selectbox("Report", list(labels), index=None, placeholder="Select a report for details",
                                 format_func=labels.__getitem__, key=_REPORT)
        _report_details(service, key, report_id)
    except _AUTH_ERRORS as error:
        _clear_dashboard_session()
        st.session_state[_ERROR] = str(error)
        st.rerun()
    except (StorageError, ReviewError) as error:
        st.error(str(error))


def render_dashboard_switch() -> None:
    _, right = st.sidebar.columns((1, 4))
    if right.toggle("Developer dashboard", key=_SWITCH):
        _dashboard_panel()
    else:
        _clear_dashboard_session()
