import pytest

from src.workflow.state_machine import IllegalTransition, Status, allowed_next, check_transition


@pytest.mark.parametrize("cur,to,actor", [
    ("received", "auto_precheck", "user:a"),
    ("received", "auto_precheck", "system"),
    ("auto_precheck", "need_supplement", "system"),
    ("auto_precheck", "pending_review", "system"),
    ("need_supplement", "auto_precheck", "user:a"),
    ("pending_review", "confirmed", "user:a"),
    ("pending_review", "rejected", "user:a"),
    ("pending_review", "need_supplement", "user:a"),
    ("need_supplement", "rejected", "user:a"),
])
def test_legal(cur, to, actor):
    check_transition(cur, to, actor)


@pytest.mark.parametrize("cur,to,actor", [
    ("received", "confirmed", "user:a"),          # 跳过预审
    ("received", "pending_review", "user:a"),
    ("need_supplement", "confirmed", "user:a"),    # 缺件不能直接确认
    ("pending_review", "confirmed", "system"),     # 确认必须是人
    ("auto_precheck", "pending_review", "user:a"), # 预审结论只能系统给
    ("confirmed", "need_supplement", "user:a"),    # 终态
    ("rejected", "auto_precheck", "user:a"),
    ("received", "nonexistent", "user:a"),
])
def test_illegal(cur, to, actor):
    with pytest.raises(IllegalTransition):
        check_transition(cur, to, actor)


def test_terminal_has_no_next():
    assert allowed_next(Status.CONFIRMED.value) == []
    assert allowed_next(Status.REJECTED.value) == []
