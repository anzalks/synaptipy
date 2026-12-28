"""
Compatibility helpers bridging Model Context Protocol Python SDK v1 (FastMCP) and v2 (MCPServer).

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any


def resolve_mcp_server_class() -> Any:
    """Return the high-level server class (``FastMCP`` on SDK v1/stubs, ``MCPServer`` on SDK v2)."""
    try:
        from mcp.server.fastmcp import FastMCP

        return FastMCP
    except ModuleNotFoundError as exc:
        if exc.name == "mcp":
            raise
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ModuleNotFoundError:
        from mcp.server import MCPServer as TopMCPServer

        return TopMCPServer


def resolve_mcp_image_class() -> Any:
    """Return the ``Image`` helper class across MCP SDK v1 and v2."""
    try:
        from mcp.server.fastmcp import Image

        return Image
    except ModuleNotFoundError:
        from mcp.server.mcpserver import Image as V2Image

        return V2Image


def resolve_mcp_context_class() -> Any:
    """Return the ``Context`` class across MCP SDK v1 and v2 (falling back to ``Any`` for stubs)."""
    try:
        from mcp.server import fastmcp as _fastmcp_mod

        return getattr(_fastmcp_mod, "Context", Any)
    except ModuleNotFoundError:
        pass
    try:
        from mcp.server.mcpserver import Context as V2Context

        return V2Context
    except (ImportError, AttributeError):
        return Any


def add_mcp_tool(server: Any, fn: Any, *, structured_output: bool = True) -> None:
    """Register *fn* on *server*, passing ``structured_output`` when supported by the SDK version."""
    try:
        server.add_tool(fn, structured_output=structured_output)
    except TypeError:
        server.add_tool(fn)


@asynccontextmanager
async def open_in_memory_mcp_session(server: Any) -> AsyncIterator[Any]:
    """Open an in-memory client session connected to *server* on MCP SDK v1 or v2."""
    create_v1 = None
    try:
        from mcp.shared.memory import create_connected_server_and_client_session

        create_v1 = create_connected_server_and_client_session
    except ImportError:
        create_v1 = None

    if create_v1 is not None:
        async with create_v1(getattr(server, "_mcp_server", server)) as session:
            yield session
        return

    from mcp import Client

    async with Client(server) as client:
        yield client


def result_is_error(result: Any) -> bool:
    """Return the boolean error flag from a ``CallToolResult`` across SDK v1 and v2."""
    if hasattr(result, "is_error"):
        return bool(result.is_error)
    return bool(getattr(result, "isError", False))


def result_structured_content(result: Any) -> Any:
    """Return the structured dictionary payload from a ``CallToolResult`` across SDK v1 and v2."""
    if hasattr(result, "structured_content") and result.structured_content is not None:
        return result.structured_content
    return getattr(result, "structuredContent", None)


def content_mime_type(block: Any) -> Any:
    """Return the MIME type string of a content block across SDK v1 and v2."""
    if hasattr(block, "mime_type") and block.mime_type is not None:
        return block.mime_type
    return getattr(block, "mimeType", None)
