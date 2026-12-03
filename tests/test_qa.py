"""Stage 6: search-only Q&A — question parsing (no database, no LLM)."""

from agent import qa


def test_stage_and_user_type():
    p = qa.parse("Is construction allowed in Stage-III?")
    assert p["stage"] == 3 and p["users"] == ["construction and demolition"]
    assert qa.parse("can diesel cars run in stage 4")["users"] == ["vehicles and transport"]


def test_now_city_and_air():
    p = qa.parse("which GRAP stage is in force now")
    assert p["now"] and p["stage"] is None
    p = qa.parse("how is the air in Lucknow today")
    assert p["city"] == "Lucknow" and p["air"]


def test_words_drop_stopwords_and_tsquery_is_or():
    p = qa.parse("are firecrackers banned")
    assert p["words"] == ["firecrackers"]
    assert qa._tsquery(["odd", "even"]) == "odd | even" and qa._tsquery([]) is None
