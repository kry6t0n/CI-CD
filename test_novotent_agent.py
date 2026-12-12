import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import novotent_agent as agent


class AgentToolsTests(unittest.TestCase):
    def test_portable_cli_does_not_require_global_path_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); binary=root/'gh.exe';binary.touch()
            config=root/'tools.json'
            config.write_text(json.dumps({'gh':str(binary)}),encoding='utf-8-sig')
            previous=agent.GH_BINARY
            try:
                agent.configure_tools(config)
                with patch.object(agent.subprocess,'check_output',return_value='[]') as command:
                    self.assertEqual(agent.gh('run','list'),'[]')
                    self.assertEqual(command.call_args.args[0],[str(binary),'run','list'])
                    self.assertEqual(command.call_args.kwargs['encoding'],'utf-8')
            finally:agent.GH_BINARY=previous

    def test_invalid_tool_name_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);binary=root/'other.exe';binary.touch()
            config=root/'tools.json';config.write_text(json.dumps({'gh':str(binary)}))
            with self.assertRaises(ValueError):agent.configure_tools(config)
