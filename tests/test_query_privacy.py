"""Query planning diagnostics must contain structural metadata only."""

import pytest

from app.services.query_service import QueryService


class SyntheticQueryLLM:
    def __init__(self, response):
        self.response = response

    async def complete(self, *args, **kwargs):
        return self.response


@pytest.mark.asyncio
async def test_decomposition_does_not_print_generated_queries(capsys):
    query = "SYNTHETIC_PRIVATE_SUBQUERY"
    service = QueryService(SyntheticQueryLLM(query))

    assert await service.decompose_if_complex("compare before and after") == [query]

    captured = capsys.readouterr()
    assert query not in captured.out + captured.err


@pytest.mark.asyncio
async def test_gap_analysis_does_not_print_missing_query(capsys):
    query = "SYNTHETIC_PRIVATE_GAP"
    service = QueryService(SyntheticQueryLLM(f"MISSING: {query}"))
    original = {"id": "synthetic-one", "title": "Invented", "content": "Example"}
    additional = {"id": "synthetic-two", "title": "Other", "content": "Example"}

    def search(missing, limit):
        assert missing == query
        return [additional]

    notes, status = await service.retrieve_with_gap_analysis(
        "invented question", [original], search, max_iterations=1
    )
    assert notes == [original, additional]
    assert status == "best_effort"
    captured = capsys.readouterr()
    assert query not in captured.out + captured.err
