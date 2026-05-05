"""
MCP 工具路由器 —— 管理多个 MCP 服务器并将工具调用分发到正确的客户端。

核心职责：
  1. 注册/注销 MCPClient 实例
  2. 判断工具名是否为 MCP 工具（``mcp__`` 前缀）
  3. 解析前缀并将调用路由到正确的客户端
  4. 收集所有已连接服务器的工具定义
"""

from mcp.client import MCPClient


class MCPToolRouter:
    """管理多个 MCP 服务器连接并路由工具调用。

    MCP 工具的命名约定：``mcp__{server_name}__{tool_name}``
    路由器解析前缀并将调用分发到对应的 MCPClient。
    """

    PREFIX = "mcp__"

    def __init__(self):
        self.clients: dict[str, MCPClient] = {}

    # ------------------------------------------------------------------
    # 客户端管理
    # ------------------------------------------------------------------

    def register_client(self, client: MCPClient):
        """注册一个 MCPClient 实例。"""
        self.clients[client.server_name] = client

    def unregister_client(self, server_name: str) -> bool:
        """注销并断开指定服务器。"""
        client = self.clients.pop(server_name, None)
        if client:
            client.disconnect()
            return True
        return False

    # ------------------------------------------------------------------
    # 工具判断与路由
    # ------------------------------------------------------------------

    def is_mcp_tool(self, tool_name: str) -> bool:
        """判断工具名是否为 MCP 工具（以 ``mcp__`` 开头）。"""
        return tool_name.startswith(self.PREFIX)

    def call(self, tool_name: str, arguments: dict) -> str:
        """路由 MCP 工具调用到正确的服务器。

        解析 ``mcp__{server}__{tool}`` 格式，查找对应的客户端并执行。

        Returns
        -------
        str
            工具执行结果或错误信息。
        """
        parts = tool_name.split("__", 2)
        if len(parts) != 3:
            return f"Error: 无效的 MCP 工具名: {tool_name}"
        _, server_name, actual_tool = parts
        client = self.clients.get(server_name)
        if not client:
            return f"Error: MCP 服务器未找到: {server_name}"
        if not client.connected:
            return f"Error: MCP 服务器已断开: {server_name}"
        return client.call_tool(actual_tool, arguments)

    def get_all_tools(self) -> list[dict]:
        """收集所有已连接服务器的工具定义。

        Returns
        -------
        list[dict]
            OpenAI function-calling 格式的工具列表。
        """
        tools = []
        for client in self.clients.values():
            if client.connected:
                tools.extend(client.get_agent_tools())
        return tools

    # ------------------------------------------------------------------
    # 状态查询
    # ------------------------------------------------------------------

    def list_servers(self) -> list[dict]:
        """列出所有已注册的 MCP 服务器及其状态。

        Returns
        -------
        list[dict]
            每个元素包含 name, connected, tool_count 字段。
        """
        result = []
        for name, client in self.clients.items():
            result.append({
                "name": name,
                "connected": client.connected,
                "tool_count": len(client._tools),
                "command": f"{client.command} {' '.join(client.args)}".strip(),
            })
        return result

    def disconnect_all(self):
        """断开所有已连接的服务器。"""
        for client in self.clients.values():
            client.disconnect()
        self.clients.clear()
