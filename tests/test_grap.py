"""Stage 4 helpers: dates from CAQM titles, quote checks against OCR-noisy page text."""

from datetime import date

from agent import grap_extract as gx
from agent import llm
from ingest.grap import title_date


def test_title_date_reads_order_and_schedule_titles():
    assert title_date("Order dated 09.03.2023 for Revocation") == date(2023, 3, 9)
    assert title_date("revised schedule of GRAP- dt. 13.12.2024") == date(2024, 12, 13)
    assert title_date("Order dated 02.11. 2026 - Implementation") == date(2026, 11, 2)
    assert title_date("Revised GRAP for NCR November, 2025") == date(2025, 11, 1)
    assert title_date("Re-Constitution of Sub-Committee") is None


def test_quote_found_despite_ocr_noise_but_not_when_invented():
    page = ("The Sub-Committee, accordingly, decides to revoke its order dated 19.O5.2O26, "
            "invoking actions under Stage-l ('Poor' Air Quality) of the extant GRAP")
    real = "decides to revoke its order dated 19.05.2026, invoking actions under Stage-I"
    assert gx.found(real, page)
    assert not gx.found("decides to invoke all actions under Stage-IV of the GRAP", page)
    assert not gx.found("revoke", page)  # too short to prove anything


def test_locate_fixes_a_wrong_page_number_only_if_unambiguous():
    pages = {1: "decides to revoke its order dated 14.10.2025 with immediate effect", 2: "x" * 50}
    q = "decides to revoke its order dated 14.10.2025"
    assert gx.locate(q, pages, 2) == 1
    assert gx.locate(q, pages, "1") == 1
    assert gx.locate(q, {1: pages[1], 2: pages[1]}, 3) is None


def test_effective_time_only_when_a_clock_time_is_given():
    assert gx._ts("2025-10-19 19:00") == "2025-10-19 19:00"
    assert gx._ts("2025-10-19 8:00") == "2025-10-19 08:00"
    assert gx._ts("immediate") is None
    assert gx._ts(None) is None
    assert gx._ts("2025-10-19 25:00") is None


def test_parse_json_strips_fences_and_text():
    assert llm.parse_json('```json\n{"x": 4}\n```') == {"x": 4}
    assert llm.parse_json('Here: {"a": [1, 2]} done') == {"a": [1, 2]}


def test_stage_headings_and_distribution_pages():
    assert gx.stage_at_end("... Stage III – ‘Severe’ Air Quality ... Stage IV – ‘Severe +’", 1) == 4
    assert gx.stage_at_end("no heading here", 2) == 2
    addressees = "\n".join(f"{i}. The Deputy Commissioner, Delhi - 1100{i}{i}" for i in range(8))
    assert gx.is_distribution(addressees)
    assert gx.is_distribution("Copy also to:\n1. The Secretary, MoEFCC")
    assert not gx.is_distribution("Stage II – ‘Very Poor’\n1. The Commissioner of Police shall")
