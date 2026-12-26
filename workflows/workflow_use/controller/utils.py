import asyncio
import inspect
import logging
import re
import time
from collections.abc import Mapping
from uuid import uuid4

logger = logging.getLogger(__name__)


def truncate_selector(selector: str, max_length: int = 35) -> str:
	"""Truncate a CSS selector to a maximum length, adding ellipsis if truncated."""
	return selector if len(selector) <= max_length else f'{selector[:max_length]}...'


_POLL_INTERVAL_S = 0.05
_HAS_TEXT_RE = re.compile(r'^(.*?):has-text\((["\'])(.*)\2\)\s*$')


async def capture_navigation_token(page) -> str | None:
	"""Stamp the current CDP document with a token so post-action waits can detect navigation."""
	if page is None or hasattr(page, 'wait_for_load_state'):
		return None
	token = uuid4().hex
	await page.evaluate('(token) => { window.__wfNavToken = token; return token; }', token)
	return token


async def wait_for_page_load(
	page,
	timeout_ms: int = 10000,
	*,
	previous_nav_token: str | None = None,
	navigation_start_timeout_ms: int = 300,
) -> None:
	"""Wait for page readiness across Playwright and browser-use CDP Page objects."""
	if hasattr(page, 'wait_for_load_state'):
		await page.wait_for_load_state('networkidle', timeout=timeout_ms)
		return

	deadline = time.monotonic() + max(timeout_ms, 0) / 1000.0
	if previous_nav_token is not None:
		nav_deadline = min(deadline, time.monotonic() + max(navigation_start_timeout_ms, 0) / 1000.0)
		while time.monotonic() < nav_deadline:
			try:
				still_same = await page.evaluate(
					'(token) => window.__wfNavToken === token && document.readyState === "complete"',
					previous_nav_token,
				)
				if not (still_same is True or str(still_same).lower() == 'true'):
					break
			except Exception:
				# Document context swapped during navigation
				break
			await asyncio.sleep(_POLL_INTERVAL_S)

	while True:
		try:
			state = await page.evaluate('() => document.readyState')
			if str(state).lower() == 'complete':
				return
		except Exception:
			pass
		if time.monotonic() >= deadline:
			raise TimeoutError(f'Timed out waiting for page load after {timeout_ms}ms')
		await asyncio.sleep(_POLL_INTERVAL_S)


async def _is_element_visible(element) -> bool:
	"""Return True if an element has a non-empty bounding box when supported."""
	if not hasattr(element, 'get_bounding_box'):
		return True
	box = await element.get_bounding_box()
	if box is None:
		return False
	if isinstance(box, Mapping):
		width = box.get('width', 0)
		height = box.get('height', 0)
	else:
		width = getattr(box, 'width', 0)
		height = getattr(box, 'height', 0)
	return (width or 0) > 0 and (height or 0) > 0


async def _resolve_marked_cdp_element(page, mark_script: str, *mark_args):
	"""Run a JS marker script, return the first visible CDP Element matching it, and clean up."""
	marker = f'wf-{uuid4().hex}'
	found = await page.evaluate(mark_script, *mark_args, marker)
	if str(found).lower() != 'true':
		return None
	try:
		for element in await page.get_elements_by_css_selector(f'[data-wf-xpath-id="{marker}"]'):
			if await _is_element_visible(element):
				return element
		return None
	finally:
		try:
			await page.evaluate(
				'(marker) => {'
				" document.querySelectorAll('[data-wf-xpath-id=\"' + marker + '\"]').forEach("
				'  (el) => el.removeAttribute("data-wf-xpath-id")'
				' );'
				'}',
				marker,
			)
		except Exception:
			pass


async def _resolve_cdp_element(page, selector: str, *, is_xpath: bool):
	"""Resolve the first visible CDP Element matching *selector* (CSS, :has-text, or XPath)."""
	if is_xpath:
		return await _resolve_marked_cdp_element(
			page,
			'(xpath, marker) => {'
			' const res = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);'
			' let marked = false;'
			' for (let i = 0; i < res.snapshotLength; i++) {'
			'  const el = res.snapshotItem(i);'
			'  if (el && el.nodeType === 1) {'
			'   el.setAttribute("data-wf-xpath-id", marker);'
			'   marked = true;'
			'  }'
			' }'
			' return marked;'
			'}',
			selector,
		)

	has_text_match = _HAS_TEXT_RE.fullmatch(selector.strip())
	if has_text_match:
		base_css = has_text_match.group(1).strip() or '*'
		target_text = has_text_match.group(3)
		return await _resolve_marked_cdp_element(
			page,
			'(baseCss, targetText, marker) => {'
			' const norm = (s) => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();'
			' const needle = norm(targetText);'
			' let nodes;'
			' try { nodes = document.querySelectorAll(baseCss); } catch (e) { return false; }'
			' let marked = false;'
			' for (const el of nodes) {'
			'  if (norm(el.innerText || el.textContent).includes(needle)) {'
			'   el.setAttribute("data-wf-xpath-id", marker);'
			'   marked = true;'
			'  }'
			' }'
			' return marked;'
			'}',
			base_css,
			target_text,
		)

	for element in await page.get_elements_by_css_selector(selector):
		if await _is_element_visible(element):
			return element
	return None


async def _find_visible_element(page, selector: str, *, is_xpath: bool = False, timeout_ms: int = 100):
	"""Find a visible element via Playwright locator or browser-use CDP Page API."""
	if hasattr(page, 'locator'):
		target = f'xpath={selector}' if is_xpath and not selector.startswith('xpath=') else selector
		locator = page.locator(target)
		await locator.wait_for(state='visible', timeout=timeout_ms)
		return locator

	deadline = time.monotonic() + max(timeout_ms, 0) / 1000.0
	while True:
		element = await _resolve_cdp_element(page, selector, is_xpath=is_xpath)
		if element is not None:
			return element
		if time.monotonic() >= deadline:
			raise TimeoutError(f'Timed out waiting for visible element: {selector}')
		await asyncio.sleep(_POLL_INTERVAL_S)


async def click_element(element) -> None:
	"""Click an element using Playwright or CDP Element signatures."""
	if 'force' in inspect.signature(element.click).parameters:
		await element.click(force=True)
	else:
		await element.click()


async def is_select_element(element) -> bool:
	"""Return True when *element* represents an HTML <select> element."""
	if hasattr(element, 'wait_for'):
		return bool(await element.evaluate('(el) => el.tagName === "SELECT"'))
	result = await element.evaluate('() => this.tagName === "SELECT"')
	return result is True or str(result).lower() == 'true'


async def select_element_option(element, value: str) -> None:
	"""Select dropdown option across Playwright and CDP Elements."""
	if 'label' in inspect.signature(element.select_option).parameters:
		await element.select_option(label=value)
	else:
		await element.select_option(value)


async def press_element_key(page, element, key: str) -> None:
	"""Press *key* on *element*, falling back to focus + Page.press for CDP elements."""
	if hasattr(element, 'press'):
		await element.press(key)
		return
	await element.focus()
	await page.press(key)


async def get_best_element_handle(page, selector, params=None, timeout_ms=100):
	"""Find element using stability-ranked selector strategies."""
	original_selector = selector

	# Generate stability-ranked fallback selectors
	fallbacks = generate_stable_selectors(selector, params)

	# Try all selectors with exponential backoff for timeouts
	selectors_to_try = [original_selector] + fallbacks

	for try_selector in selectors_to_try:
		try:
			logger.info(f'Trying selector: {truncate_selector(try_selector)}')
			locator = await _find_visible_element(page, try_selector, is_xpath=False, timeout_ms=timeout_ms)
			logger.info(f'Found element with selector: {truncate_selector(try_selector)}')
			return locator, try_selector
		except Exception as e:
			logger.error(f'Selector failed: {truncate_selector(try_selector)} with error: {e}')

	# Try XPath as last resort
	if params and getattr(params, 'xpath', None):
		xpath = params.xpath
		try:
			# Generate stable XPath alternatives
			xpath_alternatives = [xpath] + generate_stable_xpaths(xpath, params)

			for try_xpath in xpath_alternatives:
				xpath_selector = f'xpath={try_xpath}'
				logger.info(f'Trying XPath: {truncate_selector(xpath_selector)}')
				locator = await _find_visible_element(page, try_xpath, is_xpath=True, timeout_ms=timeout_ms)
				return locator, xpath_selector
		except Exception as e:
			logger.error(f'All XPaths failed with error: {e}')

	raise Exception(f'Failed to find element. Original: {original_selector}')


def generate_stable_selectors(selector, params=None):
	"""Generate selectors from most to least stable based on selector patterns."""
	fallbacks = []

	# 1. Extract attribute-based selectors (most stable)
	attributes_to_check = [
		'placeholder',
		'aria-label',
		'name',
		'title',
		'role',
		'data-testid',
	]
	for attr in attributes_to_check:
		attr_pattern = rf'\[{attr}\*?=[\'"]([^\'"]*)[\'"]'
		attr_match = re.search(attr_pattern, selector)
		if attr_match:
			attr_value = attr_match.group(1)
			element_tag = extract_element_tag(selector, params)
			if element_tag:
				fallbacks.append(f'{element_tag}[{attr}*="{attr_value}"]')

	# 2. Combine tag + class + one attribute (good stability)
	element_tag = extract_element_tag(selector, params)
	classes = extract_stable_classes(selector)
	for attr in attributes_to_check:
		attr_pattern = rf'\[{attr}\*?=[\'"]([^\'"]*)[\'"]'
		attr_match = re.search(attr_pattern, selector)
		if attr_match and classes and element_tag:
			attr_value = attr_match.group(1)
			class_selector = '.'.join(classes)
			fallbacks.append(f'{element_tag}.{class_selector}[{attr}*="{attr_value}"]')

	# 3. Tag + class combination (less stable but often works)
	if element_tag and classes:
		class_selector = '.'.join(classes)
		fallbacks.append(f'{element_tag}.{class_selector}')

	# 4. Remove dynamic parts (IDs, state classes)
	if '[id=' in selector:
		fallbacks.append(re.sub(r'\[id=[\'"].*?[\'"]\]', '', selector))

	for state in ['.focus-visible', '.hover', '.active', '.focus', ':focus']:
		if state in selector:
			fallbacks.append(selector.replace(state, ''))

	# 5. Use text-based selector if we have element tag and text
	if params and getattr(params, 'elementTag', None) and getattr(params, 'elementText', None) and params.elementText.strip():
		fallbacks.append(f"{params.elementTag}:has-text('{params.elementText}')")

	return list(dict.fromkeys(fallbacks))  # Remove duplicates while preserving order


def extract_element_tag(selector, params=None):
	"""Extract element tag from selector or params."""
	# Try to get from selector first
	tag_match = re.match(r'^([a-zA-Z][a-zA-Z0-9]*)', selector)
	if tag_match:
		return tag_match.group(1).lower()

	# Fall back to params
	if params and getattr(params, 'elementTag', None):
		return params.elementTag.lower()

	return ''


def extract_stable_classes(selector):
	"""Extract classes that appear to be stable (not state-related)."""
	class_pattern = r'\.([a-zA-Z0-9_-]+)'
	classes = re.findall(class_pattern, selector)

	# Filter out likely state classes
	stable_classes = [
		cls
		for cls in classes
		if not any(state in cls.lower() for state in ['focus', 'hover', 'active', 'selected', 'checked', 'disabled'])
	]

	return stable_classes


def generate_stable_xpaths(xpath, params=None):
	"""Generate stable XPath alternatives."""
	alternatives = []

	# Handle "id()" XPath pattern which is brittle
	if 'id(' in xpath:
		element_tag = getattr(params, 'elementTag', '').lower()
		if element_tag:
			# Create XPaths based on attributes from params
			if params and getattr(params, 'cssSelector', None):
				for attr in ['placeholder', 'aria-label', 'title', 'name']:
					attr_pattern = rf'\[{attr}\*?=[\'"]([^\'"]*)[\'"]'
					attr_match = re.search(attr_pattern, params.cssSelector)
					if attr_match:
						attr_value = attr_match.group(1)
						alternatives.append(f"//{element_tag}[contains(@{attr}, '{attr_value}')]")

	return alternatives
