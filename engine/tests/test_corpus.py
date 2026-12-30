def test_loader_skips_uncited_files(corpus):
    assert set(corpus.by_key) == {"[2021] KECA 100", "[2019] KEHC 555"}


def test_search_ranks_and_attaches_authority(corpus):
    hits = corpus.search("director personal liability veil")
    assert hits[0]["citation"] == "[2021] KECA 100 (KLR)"
    assert "BINDING" in hits[0]["authority"]


def test_search_filters(corpus):
    assert [h["citation"] for h in corpus.search("veil", court="kehc")] == ["[2019] KEHC 555 (KLR)"]
    assert corpus.search("veil", year_from=2020)[0]["year"] == 2021
    assert corpus.search("zzzz nothing") == []


def test_get_by_partial_citation(corpus):
    assert corpus.get("[2021] KECA 100").title.startswith("Test Co")
    assert corpus.get("not a citation") is None
