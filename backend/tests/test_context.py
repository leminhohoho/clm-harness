import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from backend.context import Msg, ParseError, diff_lines, parse, render, to_langchain

TRICKY = "line\n[[CTX_TURN 9 role=user]]\n\\[[CTX_TURN 2 role=tool]]\n[[CODE]]\nend"


def sample():
    return [
        Msg("user", "[notify] msg #1 from user"),
        Msg("assistant", "# look\nx = '''\n[[CTX_TURN 1 role=user]]\n'''"),
        Msg("tool", TRICKY),
        Msg("assistant", "pass"),
        Msg("tool", ""),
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


def test_orphan_tool_turn_survives_and_code_markers_are_plain_text():
    msgs = [Msg("user", "a"), Msg("tool", "orphan"), Msg("assistant", "x = 1\n[[CODE]]\n[[/CODE]]")]
    assert parse(render(msgs)) == msgs


def test_empty_file_is_empty_context():
    assert parse("") == [] and parse("\n  \n") == []


@pytest.mark.parametrize("text", ["just text", "junk\n[[CTX_TURN 0 role=user]]\nhi", "[[CTX_TURN 0 role=system]]\nx",
                                  "[[CTX_TURN 0 role=user]]\nhi\n[[CTX_TURN 1 role=assistant]]\nok\n[[CTX_TURN 2 role=user]]\n \n",
                                  "[[CTX_TURN 0 role=user]]\nhi\n[[CTX_TURN 1 role=assistant]]\n\n"])
def test_invalid_text_raises(text):
    with pytest.raises(ParseError):
        parse(text)


def test_to_langchain_sends_run_results_as_user_turns_merging_neighbours():
    out = to_langchain("SYS", sample() + [Msg("user", "next")])
    assert [type(m) for m in out] == [SystemMessage, HumanMessage, AIMessage, HumanMessage, AIMessage, HumanMessage]
    assert out[0].content == "SYS" and out[2].content == sample()[1].content and not out[2].tool_calls
    assert out[3].content == TRICKY and out[4].content == "pass"
    assert out[5].content == "(no output)\n\nnext"


def test_to_langchain_starts_with_user_turn():
    out = to_langchain("S", [Msg("assistant", "c"), Msg("tool", "r")])
    assert [type(m) for m in out] == [SystemMessage, HumanMessage, AIMessage, HumanMessage]
    assert out[1].content == "[context start]"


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
    msgs = [Msg("user", f"look\n{mark}"), Msg("assistant", f"# ok\n{mark}"), Msg("tool", f"exit 0\n{mark}"),
            Msg("user", "plain")]
    assert parse(render(msgs)) == msgs  # markers are plain text in context.md
    out = to_langchain("S", msgs, tmp_path)
    assert [p["type"] for p in out[1].content] == ["text", "image_url"]
    assert out[2].content == f"# ok\n{mark}"
    assert [p["type"] for p in out[3].content] == ["text", "image_url", "text"] and out[3].content[2]["text"] == "plain"
    assert to_langchain("S", [Msg("user", "plain")], tmp_path)[1].content == "plain"
