"""Reject explicit capability and integrity violations in repair proposals."""

import ast
from collections import Counter
from collections.abc import Mapping
from html import unescape
import re

from repair.diagnostics import GAME_SOURCE_FILES
from repair.profiles import RepairProfile
from repair.workspaces import REGRESSION_PATH


_PROTECTED_NAMES = {"capture_game_state", "record_guess", "render_reporting"}
_CREDENTIAL = re.compile(
    r"ggi_(?:dev_)?[0-9a-f]{64}|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
)
_EXTERNAL_CONTENT = re.compile(
    r"(?i)https?://|(?:src|href)\s*=|!?\[[^\]\n]*\]\(\s*//|"
    r"<\s*/?\s*(?:script|iframe|object|embed|img|link|meta|form|svg|style)\b"
)
_BLOCKED_NAMES = {
    "open", "print", "input", "exec", "eval", "compile", "breakpoint", "help", "getattr",
    "setattr", "delattr", "hasattr", "globals", "locals", "vars", "dir", "type", "object",
    "exit", "quit", "get_ipython",
}
_BLOCKED_ATTRS = {
    "env", "environ", "getenv", "secrets", "runtime", "connection", "columns_config",
    "read_text", "read_bytes", "write_text", "write_bytes", "read",
    "from_file", "from_string", "from_function", "html", "components", "link_button",
    "download_button", "file_uploader", "image", "audio", "video", "page_link",
    "cache_data", "cache_resource", "clear", "setenv", "delenv", "setattr", "delattr", "getfixturevalue", "exit",
    "skip", "skipif", "xfail", "importorskip", "pytrace",
}
_TEST_IMPORTS = {
    "pytest": {"mark", "raises", "approx", "param"},
    "streamlit.testing.v1": {"AppTest"},
    "game_state": {"ATTEMPT_LIMITS", "new_round", "submit_guess"},
    "logic_utils": {"get_range_for_difficulty", "parse_guess", "check_guess", "get_hint_message", "update_score"},
}
_TEST_MODULES = {"pytest", "game_state", "logic_utils"}
_RESTRICTED_FIXTURES = {
    "cache", "capfd", "capfdbinary", "caplog", "capsys", "capsysbinary", "monkeypatch",
    "pytestconfig", "request", "tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory",
}
_GAME_STATE_FIELDS = {"game", "diagnostic_events"}
APPROVED_STREAMLIT_MEMBERS = frozenset({
    "set_page_config", "title", "caption", "sidebar", "header", "subheader", "selectbox", "text_input",
    "number_input", "slider", "checkbox", "radio", "button", "columns", "container", "divider",
    "session_state", "expander", "empty", "write", "text", "info", "warning", "success", "error", "balloons", "rerun",
})


class ProposalPolicyError(ValueError):
    """A proposal tried to cross a supported repair boundary."""

    def __init__(self, rule: str):
        super().__init__(f"proposal_policy.{rule}")


def contains_credential(text: str) -> bool:
    return _CREDENTIAL.search(text) is not None


def redact_credentials(text: str) -> str:
    return _CREDENTIAL.sub("[credential removed]", text)


def _parse(source: str) -> ast.Module:
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, TypeError, RecursionError):
        raise ProposalPolicyError("invalid_python") from None


def _imports(tree: ast.Module) -> Counter:
    return Counter(ast.dump(node) for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)))


def _check_test_import(node: ast.Import | ast.ImportFrom) -> None:
    if isinstance(node, ast.Import):
        permitted = all(item.name in _TEST_MODULES and item.asname is None for item in node.names)
    else:
        exports = _TEST_IMPORTS.get(node.module, ())
        permitted = node.level == 0 and all(item.name in exports and item.asname is None for item in node.names)
    if not permitted:
        raise ProposalPolicyError("unapproved_import")


def _protected_calls(tree: ast.Module) -> Counter:
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    uses = Counter()
    for node, parent in parents.items():
        if isinstance(node, ast.Name) and node.id in _PROTECTED_NAMES:
            # Count non-call references too so a candidate cannot alias a trusted hook.
            uses[ast.dump(parent)] += 1
    return uses


def _reporting_hook(tree: ast.Module) -> list[str]:
    return [
        ast.dump(node) for node in tree.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name) and node.value.func.id == "render_reporting"
    ]


def _check_streamlit_access(tree: ast.Module) -> None:
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node, parent in parents.items():
        if isinstance(node, ast.Name) and node.id == "st":
            if not (isinstance(parent, ast.Attribute) and parent.attr in APPROVED_STREAMLIT_MEMBERS):
                raise ProposalPolicyError("restricted_streamlit")
        if isinstance(node, ast.Attribute) and node.attr == "sidebar":
            if not (isinstance(parent, ast.Attribute) and parent.attr in APPROVED_STREAMLIT_MEMBERS):
                raise ProposalPolicyError("restricted_streamlit")
        if isinstance(node, ast.Attribute) and node.attr == "session_state":
            field = None
            if isinstance(parent, ast.Attribute):
                field = parent.attr
            elif isinstance(parent, ast.Subscript) and isinstance(parent.slice, ast.Constant):
                field = parent.slice.value
            elif (isinstance(parent, ast.Compare) and len(parent.ops) == 1
                  and isinstance(parent.ops[0], (ast.In, ast.NotIn))
                  and isinstance(parent.left, ast.Constant) and parent.comparators == [node]):
                field = parent.left.value
            if not isinstance(field, str) or field not in _GAME_STATE_FIELDS:
                raise ProposalPolicyError("restricted_session_state")


def _check_test_access(node: ast.AST, parent: ast.AST, fixed_app_entrypoints: set[ast.Attribute]) -> None:
    if isinstance(node, ast.Name) and node.id == "pytest":
        if not (isinstance(parent, ast.Attribute) and parent.attr in _TEST_IMPORTS["pytest"]):
            raise ProposalPolicyError("restricted_test_api")
    if isinstance(node, ast.Name) and node.id == "AppTest" and parent not in fixed_app_entrypoints:
        raise ProposalPolicyError("restricted_test_api")
    if ((isinstance(node, ast.Name) and node.id == "mark")
            or (isinstance(node, ast.Attribute) and node.attr == "mark")):
        if not (isinstance(parent, ast.Attribute) and parent.attr == "parametrize"):
            raise ProposalPolicyError("restricted_test_api")


def _check_code(tree: ast.Module, *, regression: bool) -> None:
    _check_streamlit_access(tree)
    fixed_app_entrypoints = set()
    if regression:
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "from_file" and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "AppTest" and len(node.args) == 1 and not node.keywords
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == "app.py"):
                fixed_app_entrypoints.add(node.func)
        for parent in ast.walk(tree):
            for node in ast.iter_child_nodes(parent):
                _check_test_access(node, parent, fixed_app_entrypoints)
    for node in ast.walk(tree):
        if regression and isinstance(node, (ast.Import, ast.ImportFrom)):
            _check_test_import(node)
        if isinstance(node, ast.Name):
            if node.id in _BLOCKED_NAMES or node.id.startswith(("__", "pytest_")):
                raise ProposalPolicyError("restricted_capability")
            if isinstance(node.ctx, (ast.Store, ast.Del)) and node.id in _PROTECTED_NAMES | {"st", "AppTest", "pytest"}:
                raise ProposalPolicyError("protected_binding")
        if isinstance(node, ast.arg) or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.arg if isinstance(node, ast.arg) else node.name
            if name.startswith(("__", "pytest_")) or name in _PROTECTED_NAMES | {"st", "AppTest", "pytest"}:
                raise ProposalPolicyError("protected_binding")
            if regression and isinstance(node, ast.arg) and name in _RESTRICTED_FIXTURES:
                raise ProposalPolicyError("restricted_test_api")
        if isinstance(node, ast.Attribute) and node not in fixed_app_entrypoints:
            if node.attr in _BLOCKED_ATTRS or node.attr.startswith(("__", "pytest_")):
                raise ProposalPolicyError("restricted_capability")
        if isinstance(node, ast.keyword) and node.arg == "unsafe_allow_html":
            if not (isinstance(node.value, ast.Constant) and node.value.value is False):
                raise ProposalPolicyError("unsafe_ui")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if contains_credential(node.value):
                raise ProposalPolicyError("credential")
            if _EXTERNAL_CONTENT.search(unescape(node.value)) or "GGI_PYTEST_EVIDENCE" in node.value:
                raise ProposalPolicyError("unsafe_output")


def check_proposal_files(
    files: Mapping[str, str], *, profile: RepairProfile, pinned: Mapping[str, str],
) -> None:
    """Apply the same policy before validation and when reloading saved candidates."""
    game_files = set(GAME_SOURCE_FILES) if profile is RepairProfile.PLAYER_REPORT else {"logic_utils.py"}
    if not files.keys() <= game_files | {REGRESSION_PATH}:
        raise ProposalPolicyError("unapproved_path")
    for name, source in files.items():
        if not isinstance(source, str):
            raise ProposalPolicyError("invalid_python")
        if contains_credential(source):
            raise ProposalPolicyError("credential")
        tree = _parse(source)
        regression = name == REGRESSION_PATH
        _check_code(tree, regression=regression)
        if regression:
            continue
        baseline = _parse(pinned[name])
        if _imports(tree) - _imports(baseline):
            raise ProposalPolicyError("unapproved_import")
        if name == "app.py" and (
            _imports(baseline) - _imports(tree)
            or _protected_calls(tree) != _protected_calls(baseline)
            or _reporting_hook(tree) != _reporting_hook(baseline)
        ):
            raise ProposalPolicyError("protected_hooks")
