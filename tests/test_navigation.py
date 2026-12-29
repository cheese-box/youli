import pytest

from app.agent.contracts import parse_decision


@pytest.mark.parametrize(
    "changes",
    [
        {"ref": "#submit"},
        {"operation": "send_message"},
        {"operation": "switch_tab", "ref": "t4"},
        {"text": "额外内容"},
        {"snapshot": "fake"},
        {"selector": "button"},
        {"operation": "fill"},
    ],
)
def test_invalid_navigation(changes):
    args = dict(operation="click", ref="e1", snapshot="abcd1234abcd1234")
    with pytest.raises(ValueError):
        parse_decision(dict(action="browser_action", arguments=args | changes))
