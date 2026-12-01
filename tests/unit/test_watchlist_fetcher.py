from __future__ import annotations

import asyncio
import sys
import time
import types

import pytest

from src.services.watchlist_service import (
    DetailFetchError,
    GoofishDetailFetcher,
    WatchTarget,
    WatchlistValidationError,
    build_detail_url,
    ensure_not_risk_controlled,
)


def target(item_id="1001"):
    return WatchTarget(
        space_id="1",
        product_id="10",
        source_item_id=item_id,
        link=f"https://www.goofish.com/item?id={item_id}",
    )


def test_build_detail_url_uses_platform_item_endpoint():
    assert build_detail_url("1001") == "https://www.goofish.com/item?id=1001"


def test_build_detail_url_rejects_non_numeric_item_id():
    with pytest.raises(WatchlistValidationError):
        build_detail_url("abc")


def test_ensure_not_risk_controlled_raises_on_validation_challenge():
    payload = {"ret": ["FAIL_SYS_USER_VALIDATE::请进行验证"], "data": {}}

    with pytest.raises(DetailFetchError) as exc_info:
        ensure_not_risk_controlled(payload)

    assert exc_info.value.code == "risk_control"


def test_ensure_not_risk_controlled_raises_on_expired_session():
    payload = {"ret": ["FAIL_SYS_SESSION_EXPIRED::Session过期"], "data": {}}

    with pytest.raises(DetailFetchError) as exc_info:
        ensure_not_risk_controlled(payload)

    assert exc_info.value.code == "login_state_expired"


def test_ensure_not_risk_controlled_accepts_normal_payload():
    ensure_not_risk_controlled({"ret": ["SUCCESS::调用成功"], "data": {"itemDO": {}}})


def test_fetcher_delegates_to_injected_loader():
    calls = []

    async def loader(url):
        calls.append(url)
        return {"data": {"itemDO": {"itemId": "1001"}}}

    fetcher = GoofishDetailFetcher(loader=loader)

    payload = asyncio.run(fetcher.fetch(target()))

    assert calls == ["https://www.goofish.com/item?id=1001"]
    assert payload["data"]["itemDO"]["itemId"] == "1001"


def test_fetcher_requires_state_file_without_loader(tmp_path):
    fetcher = GoofishDetailFetcher(state_file=str(tmp_path / "missing.json"))

    with pytest.raises(DetailFetchError) as exc_info:
        asyncio.run(fetcher.fetch(target()))

    assert exc_info.value.code == "state_missing"


def test_fetcher_rejects_risk_control_from_loader():
    async def loader(url):
        return {"ret": ["FAIL_SYS_USER_VALIDATE::请进行验证"], "data": {}}

    fetcher = GoofishDetailFetcher(loader=loader)

    with pytest.raises(DetailFetchError) as exc_info:
        asyncio.run(fetcher.fetch(target()))

    assert exc_info.value.code == "risk_control"


class _FakePlaywrightTimeoutError(Exception):
    pass


class _AwaitableValue:
    def __init__(self, value):
        self._value = value

    def __await__(self):
        async def resolve():
            return self._value

        return resolve().__await__()


class _FakeResponse:
    def __init__(self, *, payload=None, status=200):
        self.payload = (
            payload
            if payload is not None
            else {"data": {"itemDO": {"itemId": "1001"}}}
        )
        self.status = status
        self.ok = 200 <= status < 400
        self.url = "https://h5api.m.goofish.com/h5/mtop.taobao.idle.pc.detail"

    async def json(self):
        return self.payload


class _FakeResponseWaiter:
    def __init__(self, response, error):
        self._response = response
        self._error = error

    async def __aenter__(self):
        return self

    @property
    def value(self):
        return _AwaitableValue(self._response)

    async def __aexit__(self, exc_type, exc, tb):
        # Playwright 的响应超时发生在退出等待时，而不是进入时。
        if self._error is not None:
            raise self._error
        return False


class _FakePage:
    def __init__(
        self,
        *,
        response=None,
        expect_error=None,
        goto_error=None,
        close_error=None,
        close_hangs=False,
    ):
        self.response = response or _FakeResponse()
        self.expect_error = expect_error
        self.goto_error = goto_error
        self.close_error = close_error
        self.close_hangs = close_hangs
        self.close_calls = 0
        self.goto_calls = []
        self.expect_timeout = None

    def expect_response(self, predicate, timeout):
        self.expect_timeout = timeout
        return _FakeResponseWaiter(self.response, self.expect_error)

    async def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        if self.goto_error is not None:
            raise self.goto_error

    async def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        if self.close_hangs:
            await asyncio.Event().wait()


class _FakeContext:
    def __init__(
        self,
        page,
        *,
        new_page_error=None,
        close_error=None,
        close_hangs=False,
    ):
        self.page = page
        self.new_page_error = new_page_error
        self.close_error = close_error
        self.close_hangs = close_hangs
        self.close_calls = 0
        self.new_page_calls = 0

    async def new_page(self):
        self.new_page_calls += 1
        if self.new_page_error is not None:
            raise self.new_page_error
        return self.page

    async def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        if self.close_hangs:
            await asyncio.Event().wait()


class _FakeBrowser:
    def __init__(
        self,
        context,
        *,
        new_context_error=None,
        close_error=None,
        close_hangs=False,
    ):
        self.context = context
        self.new_context_error = new_context_error
        self.close_error = close_error
        self.close_hangs = close_hangs
        self.close_calls = 0
        self.context_kwargs = None

    async def new_context(self, **kwargs):
        self.context_kwargs = kwargs
        if self.new_context_error is not None:
            raise self.new_context_error
        return self.context

    async def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        if self.close_hangs:
            await asyncio.Event().wait()


class _FakeChromium:
    def __init__(self, browser, *, launch_error=None):
        self.browser = browser
        self.launch_error = launch_error
        self.launch_calls = 0
        self.launch_kwargs = None

    async def launch(self, **kwargs):
        self.launch_calls += 1
        self.launch_kwargs = kwargs
        if self.launch_error is not None:
            raise self.launch_error
        return self.browser


class _FakePlaywright:
    def __init__(self, chromium, *, stop_error=None, stop_hangs=False):
        self.chromium = chromium
        self.stop_error = stop_error
        self.stop_hangs = stop_hangs
        self.stop_calls = 0

    async def stop(self):
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        if self.stop_hangs:
            await asyncio.Event().wait()


class _FakeManager:
    def __init__(self, playwright):
        self.playwright = playwright

    async def start(self):
        return self.playwright


def _fake_playwright_fetcher(tmp_path, monkeypatch, manager, **kwargs):
    module = types.ModuleType("playwright.async_api")
    module.async_playwright = lambda: manager
    module.TimeoutError = _FakePlaywrightTimeoutError
    package = types.ModuleType("playwright")
    package.async_api = module
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.async_api", module)

    state_file = tmp_path / "state.json"
    state_file.write_text("{}", encoding="utf-8")
    return GoofishDetailFetcher(state_file=str(state_file), **kwargs)


def test_playwright_fetch_returns_payload_and_closes_created_resources(
    tmp_path, monkeypatch
):
    page = _FakePage()
    context = _FakeContext(page)
    browser = _FakeBrowser(context)
    playwright = _FakePlaywright(_FakeChromium(browser))
    fetcher = _fake_playwright_fetcher(
        tmp_path, monkeypatch, _FakeManager(playwright), timeout_ms=1234
    )

    payload = asyncio.run(fetcher.fetch(target()))

    assert payload["data"]["itemDO"]["itemId"] == "1001"
    assert page.expect_timeout == 1234
    assert page.goto_calls == [
        (
            "https://www.goofish.com/item?id=1001",
            {"wait_until": "domcontentloaded", "timeout": 1234},
        )
    ]
    assert browser.context_kwargs == {"storage_state": fetcher.state_file}
    assert page.close_calls == 1
    assert context.close_calls == 1
    assert browser.close_calls == 1
    assert playwright.stop_calls == 1


def test_expect_response_timeout_maps_to_stable_bounded_error(tmp_path, monkeypatch):
    error = _FakePlaywrightTimeoutError(
        'Timeout 30000ms exceeded while waiting for event "response"'
    )
    page = _FakePage(expect_error=error)
    context = _FakeContext(page)
    browser = _FakeBrowser(context)
    playwright = _FakePlaywright(_FakeChromium(browser))
    fetcher = _fake_playwright_fetcher(tmp_path, monkeypatch, _FakeManager(playwright))

    with pytest.raises(DetailFetchError) as exc_info:
        asyncio.run(fetcher.fetch(target()))

    assert exc_info.value.code == "detail_fetch_timeout"
    assert "Timeout 30000ms exceeded" in exc_info.value.message
    # goto 已执行，超时发生在 expect_response 退出等待时。
    assert len(page.goto_calls) == 1
    assert page.close_calls == 1
    assert context.close_calls == 1
    assert browser.close_calls == 1
    assert playwright.stop_calls == 1


def test_cleanup_errors_do_not_replace_primary_failure(tmp_path, monkeypatch):
    page = _FakePage(
        goto_error=RuntimeError("page crashed"),
        close_error=RuntimeError("page close failed"),
    )
    context = _FakeContext(page, close_error=RuntimeError("context close failed"))
    browser = _FakeBrowser(context, close_error=RuntimeError("browser close failed"))
    playwright = _FakePlaywright(
        _FakeChromium(browser), stop_error=RuntimeError("playwright stop failed")
    )
    fetcher = _fake_playwright_fetcher(tmp_path, monkeypatch, _FakeManager(playwright))

    with pytest.raises(DetailFetchError) as exc_info:
        asyncio.run(fetcher.fetch(target()))

    assert exc_info.value.message == "详情抓取失败: page crashed"
    assert page.close_calls == 1
    assert context.close_calls == 1
    assert browser.close_calls == 1
    assert playwright.stop_calls == 1


def test_hanging_cleanup_is_bounded_and_each_step_still_runs(tmp_path, monkeypatch):
    page = _FakePage(
        goto_error=RuntimeError("primary failure"),
        close_hangs=True,
    )
    context = _FakeContext(page, close_hangs=True)
    browser = _FakeBrowser(context, close_hangs=True)
    playwright = _FakePlaywright(_FakeChromium(browser), stop_hangs=True)
    fetcher = _fake_playwright_fetcher(
        tmp_path, monkeypatch, _FakeManager(playwright), cleanup_timeout_ms=50
    )

    started = time.monotonic()
    with pytest.raises(DetailFetchError) as exc_info:
        asyncio.run(fetcher.fetch(target()))
    elapsed = time.monotonic() - started

    assert exc_info.value.message == "详情抓取失败: primary failure"
    assert elapsed < 2.0
    assert page.close_calls == 1
    assert context.close_calls == 1
    assert browser.close_calls == 1
    assert playwright.stop_calls == 1


@pytest.mark.parametrize(
    ("failure", "page_closes", "context_closes", "browser_closes"),
    [
        ("launch", 0, 0, 0),
        ("context", 0, 0, 1),
        ("page", 0, 1, 1),
    ],
)
def test_partial_creation_closes_only_created_resources(
    tmp_path, monkeypatch, failure, page_closes, context_closes, browser_closes
):
    page = _FakePage()
    context = _FakeContext(page)
    browser = _FakeBrowser(context)
    chromium = _FakeChromium(browser)
    if failure == "launch":
        chromium.launch_error = RuntimeError("launch failed")
    elif failure == "context":
        browser.new_context_error = RuntimeError("context failed")
    else:
        context.new_page_error = RuntimeError("page failed")
    playwright = _FakePlaywright(chromium)
    fetcher = _fake_playwright_fetcher(tmp_path, monkeypatch, _FakeManager(playwright))

    with pytest.raises(DetailFetchError) as exc_info:
        asyncio.run(fetcher.fetch(target()))

    assert f"{failure} failed" in exc_info.value.message
    assert page.close_calls == page_closes
    assert context.close_calls == context_closes
    assert browser.close_calls == browser_closes
    assert playwright.stop_calls == 1
