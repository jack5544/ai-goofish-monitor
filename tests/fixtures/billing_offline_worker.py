"""Run the real crawler CLI against a synthetic browser boundary with no network route."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from PIL import Image
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src import scraper
from src.services.search_pagination import SEARCH_RESULTS_API_FRAGMENT, advance_search_page
from spider_v2 import main

PAGES = json.loads(Path(os.environ["BILLING_FIXTURE_PAGES"]).read_text(encoding="utf-8"))
SEARCH_TEMPLATE = json.loads(Path(os.environ["BILLING_FIXTURE_SEARCH_TEMPLATE"]).read_text(encoding="utf-8"))


def search_payload(items):
    template = SEARCH_TEMPLATE["data"]["resultList"][0]
    data = []
    for item in items:
        row = json.loads(json.dumps(template))
        main_data = row["data"]["item"]["main"]
        main_data["exContent"]["title"] = item["title"]
        main_data["exContent"]["itemId"] = item["id"]
        main_data["targetUrl"] = "fleamarket://item?id=" + item["id"]
        data.append(row)
    return {"data": {"resultList": data}}


class Response:
    ok = True
    status = 200

    def __init__(self, path, payload, method="POST"):
        self.url = "https://fixture.invalid" + path
        self.request = SimpleNamespace(method=method)
        self.payload = payload

    async def json(self):
        return self.payload


class Locator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    async def wait_for(self, **kwargs):
        raise PlaywrightTimeoutError("fixture has no popup")

    async def count(self):
        return int(self.page.index + 1 < len(self.page.pages))

    async def scroll_into_view_if_needed(self):
        pass

    async def click(self, **kwargs):
        self.page.index += 1
        self.page.respond_search()


class Page:
    def __init__(self, pages):
        self.url = ""
        self.pages = pages
        self.index = 0
        self.response = None

    def respond_search(self):
        self.response = Response(SEARCH_RESULTS_API_FRAGMENT, search_payload(self.pages[self.index]))

    @asynccontextmanager
    async def expect_response(self, predicate, **kwargs):
        self.response = None

        async def consume():
            assert self.response is not None and predicate(self.response)
            return self.response

        yield SimpleNamespace(value=consume())

    async def goto(self, url, **kwargs):
        self.url = url
        path = urlsplit(url)
        if path.path == "/search":
            self.respond_search()
        elif path.path == "/item":
            item_id = parse_qs(path.query)["id"][0]
            item = next(item for page in self.pages for item in page if item["id"] == item_id)
            assert not item.get("forbid_details"), "clearly incompatible item must not be fetched"
            images = [{"url": "https://fixture.invalid/image.png"}] if item.get("image") else []
            self.response = Response("/" + scraper.DETAIL_API_URL_PATTERN, {
                "ret": ["SUCCESS"], "data": {"itemDO": {"imageInfos": images}, "sellerDO": {"sellerId": ""}},
            })

    def locator(self, selector):
        return Locator(self, selector)

    async def evaluate(self, script):
        pass

    async def wait_for_selector(self, selector, **kwargs):
        assert selector == "text=新发布"

    async def click(self, selector, **kwargs):
        if selector == "text=包邮" or selector == "text=个人闲置":
            self.respond_search()
            return
        raise PlaywrightTimeoutError("fixture has no ad")

    async def close(self):
        pass


class FixtureBrowser:
    async def new_context(self, **kwargs):
        return self

    async def add_init_script(self, script):
        pass

    async def new_page(self):
        return Page(PAGES)

    async def launch(self, **kwargs):
        return self

    async def close(self):
        pass


@asynccontextmanager
async def fixture_browser():
    yield SimpleNamespace(chromium=FixtureBrowser())


async def no_delay(*_):
    pass


async def local_image(item, urls, task):
    path = Path(f"fixture-product-{uuid4().hex}.png")
    Image.new("RGB", (40, 40), "white").save(path)
    return [str(path)]


if __name__ == "__main__":
    scraper.async_playwright = fixture_browser
    scraper.random_sleep = no_delay
    scraper.advance_search_page = partial(advance_search_page, wait_after_click=no_delay)
    scraper.download_all_images = local_image
    # Skip the final Chromium linger inside the fixture process only.
    scraper.asyncio = SimpleNamespace(**{**vars(asyncio), "sleep": no_delay})
    asyncio.run(main())
