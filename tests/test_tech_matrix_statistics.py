from types import SimpleNamespace

from engine.tech_matrix import find_gap_recommendations


def _patent(number: str, technology: str, effect: str):
    return SimpleNamespace(
        patent_number=number,
        abstract=f"NOVELTY - {technology}. USE - {effect}.",
    )


def test_gap_candidates_use_expected_frequency_not_arbitrary_zero_order():
    patents = [
        _patent(f"B{i}", "cathode electrode", "energy storage") for i in range(10)
    ] + [
        _patent(f"F{i}", "membrane filter", "water filtration") for i in range(10)
    ]
    candidates = find_gap_recommendations(patents, top_n=20, top_gaps=10)
    assert candidates
    assert all("expected_count" in item for item in candidates)
    assert all("pearson_residual" in item for item in candidates)
    assert candidates[0]["patent_count"] == 0
    assert candidates[0]["expected_count"] > 0
    assert candidates[0]["pearson_residual"] < 0
    assert candidates[0]["lift"] == 0


def test_matrix_reuses_templates_and_retains_first_five_in_sample_order(monkeypatch):
    from unittest.mock import Mock
    from engine import tech_matrix

    parser = Mock(wraps=tech_matrix._extract_proxy_sections)
    monkeypatch.setattr(tech_matrix, "_extract_proxy_sections", parser)
    ids = ["P8", "P5", "P7", "P1", "P4", "P6", "P3"]
    patents = [_patent(ident, "battery", "energy") for ident in ids]
    result = tech_matrix.build_tech_effect_matrix_results(patents)
    assert parser.call_count == 1
    assert result.matrix == [[len(ids)]]
    gap, = result.gap_recommendations
    assert gap["representative_patent_numbers"] == ids[:5]
    assert gap["patent_count"] == len(ids)
