"""Regression: script-lite must evaluate `||` / `??` defaults like JavaScript (was: silently None)."""
from ath.bruno.script_lite import _eval_script_lite_test, _resolve_lite_expr, _split_top_level, parse_script_lite


class _Resp:
    status_code = 200
    headers: dict = {}
    text = ""


BODY = {"scope": "scope1 scope2 scope3", "empty": "", "zero": 0, "nul": None}


def _r(expr):
    return _resolve_lite_expr(expr, variables={"v": "x"}, resp=_Resp(), resp_json=BODY)


def test_split_supports_multi_char_operators_and_keeps_single_char_behaviour():
    assert _split_top_level("a || b", "||") == ["a ", " b"]
    assert _split_top_level("a ?? b", "??") == ["a ", " b"]
    assert _split_top_level("a + b", "+") == ["a ", " b"]
    assert _split_top_level('a || "x||y"', "||") == ["a ", ' "x||y"']  # operator inside a string is ignored


def test_or_default_falls_back_on_falsy_values():
    assert _r('res.body.scope || ""') == "scope1 scope2 scope3"
    assert _r('res.body.empty || "fallback"') == "fallback"
    assert _r('res.body.zero || "z"') == "z"
    assert _r('res.body.missing || "m"') == "m"
    assert _r('res.body.missing || res.body.scope') == "scope1 scope2 scope3"
    assert _r('{{v}} || "no"') == "x"


def test_nullish_default_only_on_null_or_undefined():
    assert _r('res.body.nul ?? "d"') == "d"
    assert _r('res.body.empty ?? "d"') == ""
    assert _r('res.body.zero ?? "d"') == 0


def test_user_scope_assertion_passes_when_value_contains_expected_scope():
    script = 'tests {\n  test("tests scope", function(){ expect(res.body.scope || "").to.contain("scope1"); });\n}'
    parsed = parse_script_lite(script, phase="tests")
    assert parsed["tests"], "expected the expect() to be parsed"
    result = _eval_script_lite_test(parsed["tests"][0], variables={}, resp=_Resp(), resp_json=BODY)
    assert result["passed"] is True
    assert result["actual"] == "scope1 scope2 scope3"


def test_missing_scope_assertion_fails_with_clear_actual():
    script = 'tests {\n  test("tests scope", function(){ expect(res.body.absent || "").to.contain("scope1"); });\n}'
    parsed = parse_script_lite(script, phase="tests")
    result = _eval_script_lite_test(parsed["tests"][0], variables={}, resp=_Resp(), resp_json=BODY)
    assert result["passed"] is False
    assert result["actual"] == ""
