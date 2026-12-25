"""Tests verifying browser-use CDP Page/Element compatibility in controller and workflow helpers."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from browser_use.actor.element import Element as CDPElement
from browser_use.actor.page import Page as CDPPage

from workflow_use.controller.utils import (
	click_element,
	get_best_element_handle,
	is_select_element,
	press_element_key,
	select_element_option,
	wait_for_page_load,
)


def test_get_best_element_handle_uses_cdp_page_api():
	"""CDP Page lacks .locator(); get_best_element_handle must use get_elements_by_css_selector."""
	element = AsyncMock(spec=CDPElement)
	element.get_bounding_box = AsyncMock(return_value=SimpleNamespace(x=0, y=0, width=100, height=30))

	page = AsyncMock(spec=CDPPage)
	page.get_elements_by_css_selector = AsyncMock(return_value=[element])

	found, selector_used = asyncio.run(get_best_element_handle(page, '#username', timeout_ms=50))

	assert found is element
	assert selector_used == '#username'
	page.get_elements_by_css_selector.assert_awaited_once_with('#username')


def test_get_best_element_handle_skips_hidden_cdp_element():
	"""Invisible elements (None or zero-area bounding box) should not satisfy lookup."""
	hidden = AsyncMock(spec=CDPElement)
	hidden.get_bounding_box = AsyncMock(return_value=SimpleNamespace(x=0, y=0, width=0, height=0))

	page = AsyncMock(spec=CDPPage)
	page.get_elements_by_css_selector = AsyncMock(return_value=[hidden])

	with pytest.raises(Exception):
		asyncio.run(get_best_element_handle(page, '#hidden-only', timeout_ms=20))


def test_get_best_element_handle_xpath_fallback_uses_cdp_page():
	"""XPath fallback must resolve via evaluate + CSS marker query on CDP Page."""
	element = AsyncMock(spec=CDPElement)
	element.get_bounding_box = AsyncMock(return_value=SimpleNamespace(x=0, y=0, width=50, height=20))

	page = AsyncMock(spec=CDPPage)

	async def fake_eval(fn, *args):
		if 'document.evaluate' in fn:
			return 'true'
		return ''

	async def fake_css(sel):
		if sel.startswith('[data-wf-xpath-id='):
			return [element]
		return []

	page.evaluate = AsyncMock(side_effect=fake_eval)
	page.get_elements_by_css_selector = AsyncMock(side_effect=fake_css)

	params = SimpleNamespace(xpath='//button[@id="submit"]')
	found, selector_used = asyncio.run(get_best_element_handle(page, '#missing', params=params, timeout_ms=50))

	assert found is element
	assert selector_used == 'xpath=//button[@id="submit"]'


def test_cdp_element_interaction_helpers():
	"""CDP Element helpers must not pass Playwright-only kwargs or call missing locator methods."""
	element = AsyncMock(spec=CDPElement)
	element.evaluate = AsyncMock(return_value='true')
	page = AsyncMock(spec=CDPPage)

	asyncio.run(click_element(element))
	element.click.assert_awaited_once_with()

	assert asyncio.run(is_select_element(element)) is True
	element.evaluate.assert_awaited_once_with('() => this.tagName === "SELECT"')

	asyncio.run(select_element_option(element, 'United States'))
	element.select_option.assert_awaited_once_with('United States')

	asyncio.run(press_element_key(page, element, 'Enter'))
	element.focus.assert_awaited_once_with()
	page.press.assert_awaited_once_with('Enter')


def test_wait_for_page_load_uses_ready_state_on_cdp_page():
	"""CDP Page lacks wait_for_load_state(); wait_for_page_load polls document.readyState."""
	page = AsyncMock(spec=CDPPage)
	page.evaluate = AsyncMock(side_effect=['loading', 'interactive', 'complete'])

	asyncio.run(wait_for_page_load(page, timeout_ms=500))

	assert page.evaluate.await_count == 3
	page.evaluate.assert_called_with('() => document.readyState')
