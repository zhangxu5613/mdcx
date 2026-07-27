import pytest

from mdcx.config.enums import Language, Website
from mdcx.crawlers.base.compat import LegacyCrawler
from mdcx.models.log_buffer import LogBuffer
from mdcx.models.types import CrawlerInput


def crawler_input(number: str = "ABC-001") -> CrawlerInput:
    return CrawlerInput(
        appoint_number="",
        appoint_url="",
        file_path=None,
        mosaic="",
        number=number,
        short_number="",
        language=Language.UNDEFINED,
        org_language=Language.UNDEFINED,
    )


@pytest.mark.asyncio
async def test_legacy_crawler_logs_are_isolated_between_calls():
    LogBuffer.clear_task()

    async def first_site(**kwargs):
        LogBuffer.error().write("first site error")
        return {"first": {"": {}}}

    async def second_site(**kwargs):
        LogBuffer.error().write("second site error")
        return {"second": {"": {}}}

    first = LegacyCrawler(fn=first_site, site_=Website.JAVBUS)
    second = LegacyCrawler(fn=second_site, site_=Website.JABLE)

    first_response = await first.run(crawler_input())
    second_response = await second.run(crawler_input())

    assert "first site error" in "\n".join(first_response.debug_info.logs)
    assert "second site error" in "\n".join(second_response.debug_info.logs)
    assert "first site error" not in "\n".join(second_response.debug_info.logs)
