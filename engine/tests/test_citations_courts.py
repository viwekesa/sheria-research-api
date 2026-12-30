from kenya_case_research.citations import cite_key, norm_text
from kenya_case_research.courts import authority_for


def test_cite_key_variants():
    assert cite_key("see [2023] KEHC 1234 (KLR)") == "[2023] KEHC 1234"
    assert cite_key("[2021]KECA 100") == "[2021] KECA 100"
    assert cite_key("[2014] eKLR") is None


def test_norm_text_handles_quotes_and_space():
    assert norm_text("He said \u201cno\u201d\n  twice") == 'he said "no" twice'


def test_authority_weights():
    assert "BINDING on all other courts" in authority_for("KESC")[1]
    assert authority_for("KEXX")[0].startswith("Unrecognised")
