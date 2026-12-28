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
"""Minimal out-of-office WriterAgent host.

Binds the UNO-free ``plugin.app.writeragent_finish`` hook, bootstraps the
services/tools/modules in a plain Python process (no LibreOffice running),
and lists the registered tools. Document tools still need a real document
context from a host-supplied UNO connection; see
``docs/framework/host-bootstrap.md``.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

# A host normally puts the extension root on sys.path itself; do it here so
# this sample runs as-is from a repo checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import plugin.app as app
from plugin.writeragent_hooks import register_writeragent_prompt_hooks


def main() -> int:
    # No UNO context exists to resolve the LibreOffice UserConfig path from,
    # so the host passes its own config file location through bootstrap().
    host_config_dir = Path(tempfile.gettempdir()) / "writeragent-out-of-office-host"
    host_config_dir.mkdir(parents=True, exist_ok=True)

    # A host with its own registry, document service, or extra modules binds
    # functools.partial(app.writeragent_finish, service_registry=...,
    # document_service=..., extra_modules=[...]) instead of the bare finish.
    app.bind_writeragent(finish=app.writeragent_finish, register_prompt_hooks=register_writeragent_prompt_hooks)
    app.bootstrap(config_path=host_config_dir / "writeragent.json")
    tools = app.get_tools()
    names = list(tools.tool_names)
    print(f"WriterAgent bootstrapped out-of-office with {len(names)} tools")
    for name in names[:10]:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
