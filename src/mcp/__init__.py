"""MCP（Model Context Protocol）模块。

提供通过 stdio 与外部 MCP 服务器通信的能力，
将外部工具统一纳入 agent 的工具管道。
"""

from mcp.client import MCPClient
from mcp.router import MCPToolRouter
from mcp.loader import PluginLoader

__all__ = ["MCPClient", "MCPToolRouter", "PluginLoader"]
