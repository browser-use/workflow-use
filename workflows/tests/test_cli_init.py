"""Tests for CLI initialization when BROWSER_USE_API_KEY is missing."""

import importlib
import os
import sys
from pathlib import Path
from unittest.mock import patch

import typer

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent
if str(WORKFLOWS_DIR) not in sys.path:
	sys.path.insert(0, str(WORKFLOWS_DIR))


def _load_cli_with_failed_init(answer: str, api_key: str = ''):
	"""Import/reload cli.py simulating an initial ChatBrowserUse failure."""
	calls = {'attempts': 0, 'prompt_calls': []}

	def fake_chat_browser_use(*args, **kwargs):
		calls['attempts'] += 1
		if calls['attempts'] == 1 or not os.environ.get('BROWSER_USE_API_KEY'):
			raise ValueError('Missing BROWSER_USE_API_KEY')
		return object()

	def fake_prompt(text, **kwargs):
		calls['prompt_calls'].append((text, kwargs))
		return api_key

	with (
		patch.dict(os.environ, {}, clear=False),
		patch('browser_use.llm.ChatBrowserUse', side_effect=fake_chat_browser_use),
		patch('builtins.input', return_value=answer) as mock_input,
		patch.object(typer, 'prompt', side_effect=fake_prompt),
	):
		os.environ.pop('BROWSER_USE_API_KEY', None)
		previous_cli = sys.modules.pop('cli', None)
		try:
			cli_mod = importlib.import_module('cli')
		finally:
			sys.modules.pop('cli', None)
			if previous_cli is not None:
				sys.modules['cli'] = previous_cli
	return cli_mod, calls, mock_input


def test_cli_init_declined_leaves_llm_none():
	"""Declining API key setup must not leave llm_instance/page_extraction_llm unbound."""
	cli_mod, calls, _ = _load_cli_with_failed_init('n')
	assert 'cli' not in sys.modules
	assert cli_mod.llm_instance is None
	assert cli_mod.page_extraction_llm is None
	assert cli_mod.builder_service is None
	assert cli_mod.healing_service is None


def test_cli_init_hides_api_key_input():
	"""Providing API key interactively uses typer.prompt with hide_input=True."""
	cli_mod, calls, mock_input = _load_cli_with_failed_init('y', api_key='secret-key')
	assert calls['prompt_calls'] == [('Enter your BROWSER_USE_API_KEY', {'hide_input': True})]
	# input() is used once for the y/n question, never for the API key itself.
	assert mock_input.call_count == 1
	assert cli_mod.llm_instance is not None
	assert cli_mod.page_extraction_llm is not None
