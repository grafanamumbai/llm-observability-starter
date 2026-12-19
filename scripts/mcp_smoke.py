#!/usr/bin/env python3
"""Talk to mcp-grafana over stdio, the same way an AI assistant does.

    python3 scripts/mcp_smoke.py                      # list the tools
    python3 scripts/mcp_smoke.py TOOL '{"arg": 1}'    # call one tool, print the result

Uses the same docker command as .mcp.json. Env: GRAFANA_URL (default
http://localhost:3000), GRAFANA_USERNAME / GRAFANA_PASSWORD (default admin/admin).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

COMMAND = [
    "docker", "run", "--rm", "-i", "--network", "host",
    "-e", f"GRAFANA_URL={os.getenv('GRAFANA_URL', 'http://localhost:3000')}",
    "-e", f"GRAFANA_USERNAME={os.getenv('GRAFANA_USERNAME', 'admin')}",
    "-e", f"GRAFANA_PASSWORD={os.getenv('GRAFANA_PASSWORD', 'admin')}",
    "grafana/mcp-grafana:latest", "-t", "stdio",
]


class McpSession:
    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        self._id = 0
        self.request("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "mcp-smoke", "version": "1.0"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, message: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            message = json.loads(line)
            if message.get("id") == self._id:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message["result"]
        raise RuntimeError("mcp-grafana exited")

    def call(self, tool: str, arguments: dict) -> str:
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        return "\n".join(part.get("text", "") for part in result.get("content", []))

    def close(self) -> None:
        self.proc.terminate()


def main() -> None:
    session = McpSession()
    try:
        if len(sys.argv) == 1:
            for tool in session.request("tools/list")["tools"]:
                print(tool["name"])
        else:
            print(session.call(sys.argv[1], json.loads(sys.argv[2] if len(sys.argv) > 2 else "{}")))
    finally:
        session.close()


if __name__ == "__main__":
    main()
