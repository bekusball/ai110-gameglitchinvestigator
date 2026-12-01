"""Emit one compact observation of a pytest session from the runner image."""

import json

import pytest


def pytest_configure(config):
    config.pluginmanager.register(_Evidence(), "ggi-evidence-journal")


class _Evidence:
    def __init__(self):
        self.selected = []
        self.phases = {}
        self.collection_errors = 0

    def pytest_collection_finish(self, session):
        self.selected = [item.nodeid for item in session.items]

    def pytest_collectreport(self, report):
        if not report.passed:
            self.collection_errors += 1

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        if hasattr(report, "wasxfail"):
            outcome = "xfail"
        elif report.skipped:
            outcome = "skipped"
        elif report.passed:
            outcome = "passed"
        elif call.when == "call" and call.excinfo is not None and call.excinfo.errisinstance(AssertionError):
            outcome = "assertion_failure"
        else:
            outcome = "error"
        self.phases.setdefault(item.nodeid, {})[call.when] = outcome
        return report

    def _outcome(self, nodeid):
        phases = self.phases.get(nodeid, {})
        for problem in ("error", "xfail", "skipped"):
            if problem in phases.values():
                return problem
        if phases.get("setup") == phases.get("teardown") == "passed":
            return phases.get("call", "error")
        return "error"

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session, exitstatus):
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        if terminal is not None:
            # The progress indicator can still occupy the current line.
            terminal.write_line("\nGGI_PYTEST_EVIDENCE_V1 " + json.dumps({
                "version": 1,
                "collection_errors": self.collection_errors,
                "cases": [[nodeid, self._outcome(nodeid)] for nodeid in self.selected],
            }, ensure_ascii=True, separators=(",", ":")))
