"""The MCP server's own self test, run as part of the suite.

It stubs the one function that talks to the network, so this proves the protocol
handling (initialize, tools/list, tools/call, error paths) without a key.
"""
import importlib.util
import os
import unittest

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "mcp_server", "tomato_mcp.py")


def load():
    spec = importlib.util.spec_from_file_location("tomato_mcp", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class McpServerTests(unittest.TestCase):
    def test_selftest_passes(self):
        module = load()
        self.assertEqual(module.selftest(), 0)

    def test_initialize_reports_tools_capability(self):
        module = load()
        result = module.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})["result"]
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "tomato-gateway")

    def test_unknown_method_is_a_protocol_error(self):
        module = load()
        response = handle = module.handle({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
        self.assertEqual(response["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
