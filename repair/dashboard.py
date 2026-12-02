"""Developer review panel inside the live game's Settings sidebar."""

from pandas import DataFrame
import streamlit as st

from repair.developer import DeveloperCredentialError, DeveloperReportService, InvalidDeveloperKeyError
from repair.storage import StorageError


_SWITCH = "developer_dashboard_open"
_INPUT = "developer_dashboard_key_input"
_KEY = "developer_dashboard_session_key"
_ERROR = "developer_dashboard_login_error"
_FILTER = "developer_dashboard_validated_only"
_REPORT = "developer_dashboard_report"
_AUTH_ERRORS = (DeveloperCredentialError, InvalidDeveloperKeyError)


def _clear_dashboard_session() -> None:
    for key in (_INPUT, _KEY, _ERROR, _FILTER, _REPORT):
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


def _report_details(service: DeveloperReportService, key: str, report_id: str) -> None:
    report = service.get_report(key, report_id)
    if report is None:
        st.info("This report is unavailable. Refresh the dashboard and try again.")
        return

    with st.expander("More info", expanded=True):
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
        validated_only = st.checkbox("Validated only", value=True, key=_FILTER)
        reports = service.list_dashboard_reports(key, validated_only=validated_only)
        if not reports:
            st.info("No validated reports." if validated_only else "No player reports.")
            return
        _report_table(reports)
        labels = {report["id"]: f"{report['description'][:64]} · {report['id'][:8]}" for report in reports}
        report_id = st.selectbox("Report", list(labels), index=None, placeholder="Select a report for details",
                                 format_func=labels.__getitem__, key=_REPORT)
        if report_id is not None:
            _report_details(service, key, report_id)
    except _AUTH_ERRORS as error:
        _clear_dashboard_session()
        st.session_state[_ERROR] = str(error)
        st.rerun()
    except StorageError as error:
        st.error(str(error))


def render_dashboard_switch() -> None:
    _, right = st.sidebar.columns((1, 4))
    if right.toggle("Developer dashboard", key=_SWITCH):
        _dashboard_panel()
    else:
        _clear_dashboard_session()
