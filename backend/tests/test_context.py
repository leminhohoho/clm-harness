import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from backend.context import Msg, ParseError, diff_lines, parse, render, to_langchain

TRICKY = "line\n[[CTX_TURN 9 role=user]]\n\\[[CODE]]\n[[/CODE]]\nend"


def sample():
    return [
        Msg("user", "[notify] msg #1 from user"),
        Msg("assistant", "Let me look.", "print('[[CODE]]')\n[[/CODE]]\nx = 1"),
        Msg("tool", TRICKY),
        Msg("assistant", "", "pass"),
        Msg("tool", ""),
        Msg("assistant", "Done."),
    ]


def test_round_trip_is_identity():
    msgs = sample()
    assert parse(render(msgs)) == msgs
    assert render(parse(render(msgs))) == render(msgs)


def test_content_is_newline_trimmed():
    assert Msg("tool", "\nout\n\n") == Msg("tool", "out")


def test_parse_renumbers_and_ignores_indices():
    text = "[[CTX_TURN 7 role=user]]\nhi\n\n[[CTX_TURN 3 role=assistant]]\nok\n"
    assert parse(text) == [Msg("user", "hi"), Msg("assistant", "ok")]
    assert render(parse(text)).startswith("[[CTX_TURN 0 role=user]]")


def test_orphan_tool_is_dropped():
    msgs = [Msg("user", "a"), Msg("tool", "orphan"), Msg("assistant", "b")]
    assert parse(render(msgs)) == [Msg("user", "a"), Msg("assistant", "b")]


def test_orphan_tool_call_is_folded_into_text():
    msgs = [Msg("user", "a"), Msg("assistant", "try", "print(1)"), Msg("user", "b"), Msg("assistant", "x", "y")]
    out = parse(render(msgs))
    assert [m.role for m in out] == ["user", "assistant", "user", "assistant"]
    assert out[1].code is None and "print(1)" in out[1].content and "try" in out[1].content
    assert out[3].code is None and "y" in out[3].content


def test_empty_file_is_empty_context():
    assert parse("") == [] and parse("\n  \n") == []


@pytest.mark.parametrize("text", ["just text", "junk\n[[CTX_TURN 0 role=user]]\nhi", "[[CTX_TURN 0 role=system]]\nx",
                                  "[[CTX_TURN 0 role=user]]\nhi\n[[CTX_TURN 1 role=assistant]]\nok\n[[CTX_TURN 2 role=user]]\n \n"])
def test_invalid_text_raises(text):
    with pytest.raises(ParseError):
        parse(text)


def test_to_langchain_pairs_tool_calls():
    out = to_langchain("SYS", sample())
    assert isinstance(out[0], SystemMessage) and out[0].content == "SYS"
    assert isinstance(out[1], HumanMessage)
    ai, tool = out[2], out[3]
    assert isinstance(ai, AIMessage) and ai.tool_calls[0]["args"] == {"code": sample()[1].code}
    assert isinstance(tool, ToolMessage) and tool.tool_call_id == ai.tool_calls[0]["id"]
    assert out[4].tool_calls[0]["id"] == out[5].tool_call_id != tool.tool_call_id
    assert isinstance(out[6], AIMessage) and not out[6].tool_calls


def test_to_langchain_starts_with_user_turn():
    out = to_langchain("S", [Msg("assistant", "a", "c"), Msg("tool", "r")])
    assert isinstance(out[1], HumanMessage) and isinstance(out[2], AIMessage)


def test_diff_lines_marks_unchanged_removed_and_added_in_file_order():
    before = "a\nb\nc\nd\n"
    after = "a\nB1\nB2\nd\ne"
    assert diff_lines(before, after) == [
        {"op": " ", "text": "a"},
        {"op": "-", "text": "b"},
        {"op": "-", "text": "c"},
        {"op": "+", "text": "B1"},
        {"op": "+", "text": "B2"},
        {"op": " ", "text": "d"},
        {"op": "+", "text": "e"},
    ]


def test_diff_lines_from_empty():
    assert diff_lines("", "x\n") == [{"op": "+", "text": "x"}]


def test_to_langchain_expands_image_markers_in_user_and_tool_turns_only(tmp_path):
    from PIL import Image
    (tmp_path / ".harness/images").mkdir(parents=True)
    Image.new("RGB", (4, 4)).save(tmp_path / ".harness/images/1.png")
    mark = "[[IMAGE .harness/images/1.png]]"
    msgs = [Msg("user", f"look\n{mark}"), Msg("assistant", f"ok\n{mark}", "h.look('x')"),
            Msg("tool", f"exit 0\n{mark}"), Msg("assistant", mark)]
    assert parse(render(msgs)) == msgs  # markers are plain text in context.md
    out = to_langchain("S", msgs, tmp_path)
    assert [p["type"] for p in out[1].content] == ["text", "image_url"]
    assert [p["type"] for p in out[3].content] == ["text", "image_url"]
    assert out[2].content == f"ok\n{mark}" and out[4].content == mark
    assert to_langchain("S", [Msg("user", "plain")], tmp_path)[1].content == "plain"
