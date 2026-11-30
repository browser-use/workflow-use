from workflow_use.mcp.service import get_mcp_server


def test_mcp_server_keeps_its_description(tmp_path):
	server = get_mcp_server(llm_instance=None, workflow_dir=str(tmp_path), description='Runs workflows')

	assert server.instructions == 'Runs workflows', f'expected the description as instructions, got {server.instructions!r}'
