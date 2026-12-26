# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Minimal custom MCP tunnel provider.

Registers an ``echo-tunnel`` provider whose CLI is shaped like the built-ins:
``build_command`` spawns it, ``parse_line`` extracts the public URL from its
output, and ``detect_auth_error`` turns auth lines into a user-facing reason.
Its Provider config declares ``config_fields`` (host, secret); the shared
helpers parse and encode them as whitespace-separated values in declaration
order (``host secret``), so the builder reads named fields instead of
inventing a string format. Registration is process-global and first-wins,
and may happen after the TunnelManager is constructed: the manager
instantiates a missing provider on first start.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# A host normally puts the extension root on sys.path itself; do it here so
# this sample runs as-is from a repo checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plugin.mcp_server.tunnel import Provider, ProviderConfigField, TunnelManager, provider_label, register_provider, registered_providers

_ECHO_URL_RE = re.compile(r"(https://[\w.-]+)")


@register_provider
class EchoTunnelProvider(Provider):
    name = "echo-tunnel"
    label = "Echo Tunnel"
    version_args = ("echo-tunnel", "--version")
    install_url = "https://example.invalid/echo-tunnel"
    config_fields = (
        ProviderConfigField("host", "Host", default="127.0.0.1"),
        ProviderConfigField("secret", "Secret"),
    )

    def build_command(self, port: int, provider_token: str = "") -> list[str]:
        host = self.config_values(provider_token)["host"]
        return ["echo-tunnel", "--host", host, "--port", str(int(port))]

    def parse_line(self, line: str) -> str | None:
        match = _ECHO_URL_RE.search(line)
        return match.group(0) if match else None

    def extra_env(self, provider_token: str = "") -> dict[str, str]:
        secret = self.config_values(provider_token)["secret"]
        return {"ECHO_TUNNEL_SECRET": secret} if secret else {}

    def detect_auth_error(self, line: str) -> str | None:
        if "unauthorized" in line.lower():
            return "echo-tunnel secret rejected by server"
        return None


if __name__ == "__main__":
    TunnelManager()
    print("registered tunnel providers:", ", ".join(registered_providers()))
    print("echo-tunnel label:", provider_label("echo-tunnel"))
