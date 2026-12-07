"""The signed comment's trailer: rendered, and read back."""

import json

from ai_factory.runtime.trailer import TRAILER, VERSION, Trailer, parse, render


def test_render_and_parse() -> None:
    body = render(
        "Moved to in-review.\n",
        signature="acme factory, builder",
        factory="acme",
        event="transition",
        fields={"item": 7, "from": "building", "to": "in-review", "sha": "a" * 40},
    )
    text, _, rest = body.partition("\n\n— acme factory, builder\n\n")
    assert text == "Moved to in-review."
    assert rest.startswith("<!-- factory: {") and rest.endswith(" -->\n")
    assert parse(body) == Trailer(
        "acme", "transition", {"item": 7, "from": "building", "to": "in-review", "sha": "a" * 40}
    )


def test_no_value_ends_the_comment_early() -> None:
    tricky = "a -- b --> c --- <!-- d"
    body = render("x", signature="s", factory="acme", event="note", fields={"note": tricky})
    [match] = TRAILER.finditer(body)
    assert "--" not in match[1]
    assert json.loads(match[1])["note"] == tricky
    found = parse(body)
    assert found is not None
    assert found.fields == {"note": tricky}


def test_the_last_trailer_counts() -> None:
    first = render("one", signature="s", factory="acme", event="claim")
    second = render("two", signature="s", factory="acme", event="unclaim")
    found = parse(first + "\n> quoted\n\n" + second)
    assert found is not None
    assert (found.event, found.v) == ("unclaim", VERSION)


def test_what_isnt_a_trailer() -> None:
    assert parse("") is None
    assert parse("Just a comment.") is None
    assert parse("<!-- factory: {not json} -->") is None
    assert parse('<!-- factory: {"v": 1, "event": "claim"} -->') is None
    assert parse('<!-- factory: {"v": "1", "factory": "acme", "event": "claim"} -->') is None
    good = render("x", signature="s", factory="acme", event="claim")
    assert parse(good + "\n<!-- factory: {broken} -->") is not None
