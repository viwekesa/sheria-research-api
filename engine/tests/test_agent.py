from conftest import FakeClient, response, scripted_input, text, tool_use
from kenya_case_research import run

QUOTE = "A director is not personally liable for the debts of the company"


def test_end_to_end_with_fake_model(corpus):
    client = FakeClient(
        [
            response("tool_use", tool_use("a", "search_cases", query="director liability veil")),
            response("tool_use", tool_use("b", "read_case", citation="[2021] KECA 100 (KLR)")),
            response(
                "tool_use",
                tool_use(
                    "c",
                    "save_authority",
                    citation="[2021] KECA 100 (KLR)",
                    proposition="Separate personality",
                    quoted_passage=QUOTE,
                    relevance="Core point",
                ),
            ),
            response("end_turn", text("See [2021] KECA 100 (KLR) and also [2020] KEHC 9 (KLR).")),
        ]
    )
    # Answers: outbound send, authority approve, note
    out = run(
        "director liability", corpus, client=client, input_fn=scripted_input("s", "a", "checked")
    )
    assert "[2021] KECA 100: VERIFIED" in out
    assert "[2020] KEHC 9: UNVERIFIED" in out


def test_cancel_never_calls_model(corpus):
    class Boom:
        calls = None

    assert (
        run("q", corpus, client=Boom(), input_fn=scripted_input("c"))
        == "Cancelled before anything was sent."
    )


def test_unexpected_stop_reason(corpus):
    client = FakeClient([response("max_tokens", text("cut off"))])
    assert (
        run("q", corpus, client=client, input_fn=scripted_input("s")) == "Stopped early: max_tokens"
    )


def test_max_turns_backstop(corpus):
    loop = [response("tool_use", tool_use(str(i), "search_cases", query="veil")) for i in range(5)]
    out = run("q", corpus, client=FakeClient(loop), input_fn=scripted_input("s"), max_turns=3)
    assert out == "Stopped: max turns reached."
