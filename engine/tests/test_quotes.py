from kenya_case_research.quotes import locate_quote
from kenya_case_research.sources import Case, InMemoryCorpus

TEXT = (
    "Header line.\n\nThe  court held that\na director is not personally liable for the debts "
    "of the company, save where the veil is lifted. The rest of the judgment follows here."
)


def test_locates_quote_across_whitespace_and_case() -> None:
    found = locate_quote(TEXT, "A DIRECTOR is not personally liable for the debts of the company")
    assert found is not None
    before, match, after = found
    assert match == "a director is not personally liable for the debts of the company"
    assert before.endswith("The  court held that\n")
    assert after.startswith(", save where the veil is lifted")


def test_curly_quotes_match_straight_quotes() -> None:
    text = "He said \u201cthe company\u2019s separate personality is real\u201d in terms."
    found = locate_quote(text, "the company's separate personality is real")
    assert found is not None
    assert found[1] == "the company\u2019s separate personality is real"


def test_missing_quote_returns_none() -> None:
    assert locate_quote(TEXT, "a director is always personally liable for everything") is None
    assert locate_quote(TEXT, "   ") is None


def test_context_window_is_bounded_and_snapped_to_words() -> None:
    text = ("alpha " * 200) + "the needle in the haystack" + (" omega" * 200)
    before, match, after = locate_quote(text, "the needle in the haystack", context=50) or ("",) * 3
    assert match == "the needle in the haystack"
    assert 0 < len(before) <= 50 and 0 < len(after) <= 50
    assert before.startswith("alpha") and after.endswith("omega")


def test_in_memory_corpus_search_and_get() -> None:
    case = Case(
        key="[2022] KEHC 7",
        citation="[2022] KEHC 7 (KLR)",
        title="A v B",
        court_code="KEHC",
        year=2022,
        text="Piercing the veil of incorporation requires fraud. [2022] KEHC 7 (KLR)",
    )
    corpus = InMemoryCorpus([case])
    assert corpus.get("[2022] KEHC 7 (KLR)") is case
    assert corpus.get("[2022] KEHC 8") is None
    hits = corpus.search("veil of incorporation", None, None, None, 5)
    assert [h["citation"] for h in hits] == ["[2022] KEHC 7 (KLR)"]
    assert corpus.search("veil", "KECA", None, None, 5) == []


def test_parse_judgment_reads_citation_title_and_court() -> None:
    from kenya_case_research.sources import parse_judgment

    case = parse_judgment("\n\n  Alpha Ltd v Beta Bank  \nSYNTHETIC\n[2020] KEHC 321 (KLR)\nBody.")
    assert case is not None
    assert (case.key, case.citation, case.court_code, case.year) == (
        "[2020] KEHC 321",
        "[2020] KEHC 321 (KLR)",
        "KEHC",
        2020,
    )
    assert case.title == "Alpha Ltd v Beta Bank"


def test_parse_judgment_without_citation_is_none() -> None:
    from kenya_case_research.sources import parse_judgment

    assert parse_judgment("A judgment with no neutral citation at all.") is None
    assert parse_judgment("") is None


def test_parse_judgment_finds_a_late_citation_and_truncates_titles() -> None:
    from kenya_case_research.sources import parse_judgment

    text = "T" * 500 + "\n" + ("filler " * 600) + "\n[2018] KECA 77 (KLR)"
    case = parse_judgment(text)
    assert case is not None and case.key == "[2018] KECA 77" and len(case.title) == 200
