"""Tests verifying browser-use CDP Page/Element compatibility in controller and workflow helpers."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from browser_use.actor.element import Element as CDPElement
from browser_use.actor.page import Page as CDPPage

from workflow_use.controller.utils import (
	capture_navigation_token,
	click_element,
	get_best_element_handle,
	is_select_element,
	press_element_key,
	select_element_option,
	wait_for_page_load,
)


def test_get_best_element_handle_uses_cdp_page_api():
	"""CDP Page lacks .locator(); get_best_element_handle handles dict BoundingBox returns."""
	element = AsyncMock(spec=CDPElement)
	element.get_bounding_box = AsyncMock(return_value={'x': 0, 'y': 0, 'width': 100, 'height': 30})

	page = AsyncMock(spec=CDPPage)
	page.get_elements_by_css_selector = AsyncMock(return_value=[element])

	found, selector_used = asyncio.run(get_best_element_handle(page, '#username', timeout_ms=50))

	assert found is element
	assert selector_used == '#username'
	page.get_elements_by_css_selector.assert_awaited_once_with('#username')
	element.get_bounding_box.assert_awaited_once_with()


def test_get_best_element_handle_skips_hidden_cdp_element():
	"""Invisible elements (None or zero-area bounding box) should not satisfy lookup."""
	hidden = AsyncMock(spec=CDPElement)
	hidden.get_bounding_box = AsyncMock(return_value={'x': 0, 'y': 0, 'width': 0, 'height': 0})

	page = AsyncMock(spec=CDPPage)
	page.get_elements_by_css_selector = AsyncMock(return_value=[hidden])

	with pytest.raises(Exception, match='Failed to find element'):
		asyncio.run(get_best_element_handle(page, '#hidden-only', timeout_ms=20))

	assert hidden.get_bounding_box.await_count >= 1


def test_get_best_element_handle_has_text_fallback_avoids_raw_cdp_css():
	"""Playwright :has-text(...) fallback selectors must evaluate safely on CDP Pages."""
	element = AsyncMock(spec=CDPElement)
	element.get_bounding_box = AsyncMock(return_value={'x': 0, 'y': 0, 'width': 80, 'height': 24})

	page = AsyncMock(spec=CDPPage)
	seen_selectors: list[str] = []

	async def fake_eval(fn, *args):
		if 'querySelectorAll(baseCss)' in fn:
			assert args[0] == 'button'
			assert args[1] == 'Save'
			return 'true'
		return ''

	async def fake_css(sel):
		seen_selectors.append(sel)
		if sel.startswith('[data-wf-xpath-id='):
			return [element]
		return []

	page.evaluate = AsyncMock(side_effect=fake_eval)
	page.get_elements_by_css_selector = AsyncMock(side_effect=fake_css)

	params = SimpleNamespace(elementTag='button', elementText='Save')
	found, selector_used = asyncio.run(get_best_element_handle(page, '#missing', params=params, timeout_ms=50))

	assert found is element
	assert selector_used == "button:has-text('Save')"
	assert all(':has-text' not in s for s in seen_selectors)


def test_get_best_element_handle_xpath_selects_first_visible_match():
	"""XPath snapshot marking should skip hidden earlier matches and select the first visible match."""
	hidden = AsyncMock(spec=CDPElement)
	hidden.get_bounding_box = AsyncMock(return_value={'x': 0, 'y': 0, 'width': 0, 'height': 0})
	visible = AsyncMock(spec=CDPElement)
	visible.get_bounding_box = AsyncMock(return_value=SimpleNamespace(x=0, y=0, width=50, height=20))

	page = AsyncMock(spec=CDPPage)
	eval_scripts: list[str] = []

	async def fake_eval(fn, *args):
		eval_scripts.append(fn)
		if 'document.evaluate' in fn:
			return 'true'
		return ''

	async def fake_css(sel):
		if sel.startswith('[data-wf-xpath-id='):
			return [hidden, visible]
		return []

	page.evaluate = AsyncMock(side_effect=fake_eval)
	page.get_elements_by_css_selector = AsyncMock(side_effect=fake_css)

	params = SimpleNamespace(xpath='//button[@id="submit"]')
	found, selector_used = asyncio.run(get_best_element_handle(page, '#missing', params=params, timeout_ms=50))

	assert found is visible
	assert selector_used == 'xpath=//button[@id="submit"]'
	assert any('ORDERED_NODE_SNAPSHOT_TYPE' in s for s in eval_scripts)
	assert any('removeAttribute' in s for s in eval_scripts)
	hidden.get_bounding_box.assert_awaited_once_with()
	visible.get_bounding_box.assert_awaited_once_with()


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


def test_wait_for_page_load_waits_for_navigation_transition_and_raises_on_timeout():
	"""wait_for_page_load detects document transitions from previous_nav_token and raises on timeout."""
	page = AsyncMock(spec=CDPPage)
	page.evaluate = AsyncMock(
		side_effect=[
			'tok-1',  # capture_navigation_token
			'true',  # old doc still complete before nav starts
			'false',  # navigation swapped document (new window has no token)
			'loading',  # new doc still loading
			'complete',  # new doc ready
		]
	)
	token = asyncio.run(capture_navigation_token(page))
	assert isinstance(token, str)

	asyncio.run(wait_for_page_load(page, timeout_ms=500, previous_nav_token=token, navigation_start_timeout_ms=200))
	assert page.evaluate.await_count == 5

	timeout_page = AsyncMock(spec=CDPPage)
	timeout_page.evaluate = AsyncMock(return_value='loading')
	with pytest.raises(TimeoutError, match='Timed out waiting for page load'):
		asyncio.run(wait_for_page_load(timeout_page, timeout_ms=60))
