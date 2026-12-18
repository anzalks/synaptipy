"""
Qt-free, low-RAM Model Context Protocol (MCP) server package for Synaptipy.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from .hygiene import configure_stdio_hygiene
from .server import FULL_INSTRUCTIONS, create_mcp_server, main

__all__ = [
    "FULL_INSTRUCTIONS",
    "configure_stdio_hygiene",
    "create_mcp_server",
    "main",
]
