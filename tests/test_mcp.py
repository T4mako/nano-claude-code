"""
MCP 模块测试脚本

运行方式：uv run tests/test_mcp.py
"""

import json
import sys
import tempfile
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


# ─── MCPClient 测试 ────────────────────────────────────────────────────────

def test_mcp_client_init():
    """MCPClient 初始化应正确存储参数。"""
    from mcp.client import MCPClient

    client = MCPClient("test-server", "npx", ["-y", "@test/mcp"])
    assert client.server_name == "test-server"
    assert client.command == "npx"
    assert client.args == ["-y", "@test/mcp"]
    assert client.process is None
    assert not client.connected


def test_mcp_client_get_agent_tools_empty():
    """未调用 list_tools 时，get_agent_tools 应返回空列表。"""
    from mcp.client import MCPClient

    client = MCPClient("myserver", "echo")
    tools = client.get_agent_tools()
    assert tools == []


def test_mcp_client_get_agent_tools_format():
    """get_agent_tools 应将 MCP 工具转换为 OpenAI function-calling 格式。"""
    from mcp.client import MCPClient

    client = MCPClient("myserver", "echo")
    client._tools = [
        {
            "name": "read_data",
            "description": "Read data from source",
            "inputSchema": {
                "type": "object",
                "properties": {"source": {"type": "string"}},
                "required": ["source"],
            },
        },
        {
            "name": "write_data",
            "description": "Write data to target",
        },
    ]

    tools = client.get_agent_tools()
    assert len(tools) == 2

    # 第一个工具
    t0 = tools[0]
    assert t0["type"] == "function"
    assert t0["function"]["name"] == "mcp__myserver__read_data"
    assert t0["function"]["description"] == "Read data from source"
    assert t0["function"]["parameters"]["properties"]["source"]["type"] == "string"
    assert t0["_mcp_server"] == "myserver"
    assert t0["_mcp_tool"] == "read_data"

    # 第二个工具（无 inputSchema 应使用默认值）
    t1 = tools[1]
    assert t1["function"]["name"] == "mcp__myserver__write_data"
    assert t1["function"]["parameters"] == {"type": "object", "properties": {}}


# ─── MCPToolRouter 测试 ────────────────────────────────────────────────────

def test_router_is_mcp_tool():
    """is_mcp_tool 应正确识别 mcp__ 前缀。"""
    from mcp.router import MCPToolRouter

    router = MCPToolRouter()
    assert router.is_mcp_tool("mcp__server__tool") is True
    assert router.is_mcp_tool("mcp__a__b__c") is True  # 嵌套下划线
    assert router.is_mcp_tool("bash") is False
    assert router.is_mcp_tool("mcp_tool") is False  # 只有一个下划线


def test_router_register_and_list():
    """注册客户端后 list_servers 应返回正确的服务器信息。"""
    from mcp.router import MCPToolRouter
    from mcp.client import MCPClient

    router = MCPToolRouter()
    client = MCPClient("srv1", "echo")
    client._connected = True
    client.process = MagicMock()
    client.process.poll.return_value = None
    client._tools = [{"name": "t1"}, {"name": "t2"}]

    router.register_client(client)
    servers = router.list_servers()
    assert len(servers) == 1
    assert servers[0]["name"] == "srv1"
    assert servers[0]["connected"] is True
    assert servers[0]["tool_count"] == 2


def test_router_call_invalid_format():
    """无效格式的工具名应返回错误。"""
    from mcp.router import MCPToolRouter

    router = MCPToolRouter()
    result = router.call("mcp__invalid", {})
    assert "Error" in result


def test_router_call_missing_server():
    """调用不存在的服务器应返回错误。"""
    from mcp.router import MCPToolRouter

    router = MCPToolRouter()
    result = router.call("mcp__noserver__tool", {})
    assert "未找到" in result


def test_router_get_all_tools():
    """get_all_tools 应收集所有已连接服务器的工具。"""
    from mcp.router import MCPToolRouter
    from mcp.client import MCPClient

    router = MCPToolRouter()

    # 创建两个已连接的客户端
    for name, tools in [("srv1", [{"name": "a"}]), ("srv2", [{"name": "b"}, {"name": "c"}])]:
        client = MCPClient(name, "echo")
        client._connected = True
        client.process = MagicMock()
        client.process.poll.return_value = None
        client._tools = tools
        router.register_client(client)

    all_tools = router.get_all_tools()
    assert len(all_tools) == 3
    names = {t["function"]["name"] for t in all_tools}
    assert "mcp__srv1__a" in names
    assert "mcp__srv2__b" in names
    assert "mcp__srv2__c" in names


def test_router_disconnect_all():
    """disconnect_all 应清空所有客户端。"""
    from mcp.router import MCPToolRouter
    from mcp.client import MCPClient

    router = MCPToolRouter()
    client = MCPClient("srv", "echo")
    client._connected = True
    router.register_client(client)

    router.disconnect_all()
    assert len(router.clients) == 0


# ─── PluginLoader 测试 ──────────────────────────────────────────────────────

def test_plugin_loader_scan():
    """扫描包含 plugin.json 的目录应返回插件名。"""
    from mcp.loader import PluginLoader

    tmp = Path(tempfile.mkdtemp())
    try:
        # 创建插件目录和清单
        plugin_dir = tmp / ".claude-plugin"
        plugin_dir.mkdir()
        manifest = {
            "name": "test-plugin",
            "mcpServers": {
                "echo": {
                    "command": "python",
                    "args": ["-m", "echo_server"],
                    "env": {"DEBUG": "1"},
                }
            },
        }
        (plugin_dir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")

        loader = PluginLoader(search_dirs=[tmp])
        found = loader.scan()
        assert found == ["test-plugin"]
        assert "test-plugin" in loader.plugins
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_plugin_loader_get_mcp_servers():
    """get_mcp_servers 应正确提取并前缀化服务器配置。"""
    from mcp.loader import PluginLoader

    tmp = Path(tempfile.mkdtemp())
    try:
        plugin_dir = tmp / ".claude-plugin"
        plugin_dir.mkdir()
        manifest = {
            "name": "my-plugin",
            "mcpServers": {
                "search": {"command": "npx", "args": ["-y", "@search/mcp"]},
                "db": {"command": "python", "args": ["db_server.py"]},
            },
        }
        (plugin_dir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")

        loader = PluginLoader(search_dirs=[tmp])
        loader.scan()
        servers = loader.get_mcp_servers()

        assert "my-plugin__search" in servers
        assert "my-plugin__db" in servers
        assert servers["my-plugin__search"]["command"] == "npx"
        assert servers["my-plugin__db"]["command"] == "python"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_plugin_loader_no_manifest():
    """没有 plugin.json 的目录应被跳过。"""
    from mcp.loader import PluginLoader

    tmp = Path(tempfile.mkdtemp())
    try:
        loader = PluginLoader(search_dirs=[tmp])
        found = loader.scan()
        assert found == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ─── 权限管道测试 ────────────────────────────────────────────────────────────

def test_permission_mcp_tools():
    """MCP 工具应通过权限管道正确处理。"""
    from permission.manager import PermissionManager

    # plan 模式：MCP 工具应被阻止
    pm = PermissionManager(mode="plan")
    decision = pm.check("mcp__srv__read_data", {"source": "db"})
    assert decision["behavior"] == "deny"
    assert "Plan mode" in decision["reason"]

    # auto 模式：MCP 工具应被自动批准
    pm = PermissionManager(mode="auto")
    decision = pm.check("mcp__srv__write_data", {"key": "val"})
    assert decision["behavior"] == "allow"

    # default 模式：MCP 工具应要求用户确认
    pm = PermissionManager(mode="default")
    decision = pm.check("mcp__srv__delete_item", {"id": 1})
    assert decision["behavior"] == "ask"


# ─── 工具池合并测试 ─────────────────────────────────────────────────────────

def test_build_tool_pool_native_priority():
    """原生工具应优先于 MCP 工具（名称冲突时 MCP 被跳过）。"""
    from mcp.router import MCPToolRouter
    from mcp.client import MCPClient
    from tools.registry import _tools, get_mcp_router

    # 模拟一个与原生工具同名的 MCP 工具
    mock_client = MCPClient("conflict-srv", "echo")
    mock_client._connected = True
    mock_client.process = MagicMock()
    mock_client.process.poll.return_value = None
    mock_client._tools = [
        {"name": "bash", "description": "MCP bash"},
    ]

    # 临时注册到路由器
    router = get_mcp_router()
    original_clients = dict(router.clients)
    try:
        router.register_client(mock_client)

        from tools.registry import build_tool_pool
        pool = build_tool_pool()

        # bash 应该是原生版本（不以 mcp__ 开头）
        bash_tools = [t for t in pool if "bash" in t["function"]["name"]]
        native_bash = [t for t in bash_tools if not t["function"]["name"].startswith("mcp__")]
        assert len(native_bash) == 1, "原生 bash 应保留在工具池中"
    finally:
        router.clients = original_clients


def test_build_tool_pool_includes_mcp():
    """工具池应包含 MCP 工具（无名称冲突时）。"""
    from mcp.router import MCPToolRouter
    from mcp.client import MCPClient
    from tools.registry import get_mcp_router

    mock_client = MCPClient("extra-srv", "echo")
    mock_client._connected = True
    mock_client.process = MagicMock()
    mock_client.process.poll.return_value = None
    mock_client._tools = [
        {"name": "search_web", "description": "Search the web"},
    ]

    router = get_mcp_router()
    original_clients = dict(router.clients)
    try:
        router.register_client(mock_client)

        from tools.registry import build_tool_pool
        pool = build_tool_pool()

        mcp_tools = [t for t in pool if t["function"]["name"].startswith("mcp__")]
        assert len(mcp_tools) >= 1, "MCP 工具应出现在工具池中"
        assert any("search_web" in t["function"]["name"] for t in mcp_tools)
    finally:
        router.clients = original_clients


# ─── handle_mcp_or_native 路由测试 ──────────────────────────────────────────

def test_handle_mcp_or_native_routes_to_mcp():
    """mcp__ 前缀工具应路由到 MCP 路由器。"""
    from mcp.router import MCPToolRouter
    from mcp.client import MCPClient
    from tools.registry import get_mcp_router

    mock_client = MCPClient("test-srv", "echo")
    mock_client._connected = True
    mock_client.process = MagicMock()
    mock_client.process.poll.return_value = None
    mock_client._tools = [{"name": "ping"}]
    # 模拟 call_tool 返回
    mock_client.call_tool = MagicMock(return_value="pong")

    router = get_mcp_router()
    original_clients = dict(router.clients)
    try:
        router.register_client(mock_client)

        from tools.registry import handle_mcp_or_native
        result = handle_mcp_or_native("mcp__test-srv__ping", {"msg": "hello"})
        assert result == "pong"
        mock_client.call_tool.assert_called_once_with("ping", {"msg": "hello"})
    finally:
        router.clients = original_clients


def test_handle_mcp_or_native_routes_to_native():
    """非 mcp__ 工具应路由到原生 handlers。"""
    from tools.registry import handle_mcp_or_native

    result = handle_mcp_or_native("read_file", {"path": "CLAUDE.md"})
    assert "Error" not in result or "CLAUDE.md" in result  # 文件存在或不存在


# ─── 运行所有测试 ────────────────────────────────────────────────────────────

def run_all():
    test_functions = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    passed = 0
    failed = 0
    for fn in test_functions:
        try:
            fn()
            print(f"  [PASS] {fn.__name__}")
            passed += 1
        except Exception as e:
            print(f"  [FAIL] {fn.__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed out of {passed + failed} tests")
    return failed == 0


if __name__ == "__main__":
    success = run_all()
    sys.exit(0 if success else 1)
