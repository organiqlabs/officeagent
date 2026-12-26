# Out-of-office host bootstrap

OfficeAgent can run inside a plain Python process — no LibreOffice running —
by binding the UNO-free finish hook instead of the pythonloader entry point.

## Recipe

```python
from pathlib import Path
import tempfile

import plugin.app as app
from plugin.writeragent_hooks import register_writeragent_prompt_hooks

# No UNO context exists to resolve the LibreOffice UserConfig path from,
# so the host passes its own config file location through bootstrap().
host_config_dir = Path(tempfile.gettempdir()) / "writeragent-out-of-office-host"
host_config_dir.mkdir(parents=True, exist_ok=True)

app.bind_writeragent(
    finish=app.writeragent_finish,
    register_prompt_hooks=register_writeragent_prompt_hooks,
)
app.bootstrap(config_path=host_config_dir / "writeragent.json")
tools = app.get_tools()
print(len(tools.tool_names))
```

A runnable version is [`samples/out_of_office_host.py`](../../samples/out_of_office_host.py)
at the repo root; run it with the project venv activated:

```sh
python3 samples/out_of_office_host.py
```

Rules that matter:

- **Bind before bootstrap.** `bind_writeragent` is first-call-wins per
  process; `bootstrap()` raises `BOOTSTRAP_FAILED` until a finish hook is
  bound, and `get_services()`/`get_tools()` raise the same code until
  `bootstrap()` has run — neither getter bootstraps for you. Entry points
  (Jobs.xcu `OnStartApp`, `dispatch_command`, panel MCP subscription, host
  RPC) call `bootstrap()` explicitly first; menu text/icon queries never
  bootstrap and fall back to the static label/`None` before it.
- **The host owns `sys.path`.** Put the extension root (repo checkout or
  unpacked OXT) on `sys.path` before importing `plugin.app`. The sample does
  this for a checkout.
- **The host owns the config path.** Without a UNO context,
  `init_config` cannot resolve the LibreOffice `UserConfig` path, so pass
  the host's own `writeragent.json` location as `config_path` to
  `bootstrap(...)` (forwarded to `init_config(ctx, config_path=...)`), or
  pass a real UNO `ctx` to `bootstrap(ctx)`.
- **`ctx` is opaque to the finish hook.** `bootstrap(ctx)` forwards `ctx`
  (or `get_ctx()` when `None`) to the finish hook, which registers it as the
  `"uno"` service only when it is not `None`. A host with its own UNO
  connection passes that connection's context; a host with none bootstraps
  services/tools/modules without registering one.
- **Document tools still need documents.** Bootstrap and module loading are
  UNO-free, but executing a document tool needs a document context from a
  running LibreOffice (yours, passed in via `ctx`). Listing tools, prompt
  hooks, and non-document services work with no Office at all.

## What the pythonloader entry adds

`plugin.main._writeragent_bootstrap_finish` delegates to the same
`writeragent_finish` and passes the LibreOffice-only pieces as optional
hooks. An embedding host may pass its own equivalents or omit them:

| Hook                         | Pythonloader implementation                             | Effect when omitted                    |
| ---------------------------- | ------------------------------------------------------- | -------------------------------------- |
| `install_terminate_listener` | Desktop `XTerminateListener` registration               | No quit-hook cleanup on Office exit    |
| `subscribe_menu_updates`     | `menu:update` → `menu_status.publish` subscription      | Menus keep their static text/icons     |
| `post_apply_menu_icons`      | Pre-load icons into the image manager (production only) | First menu display pays the load cost  |
| `register_core_handlers`     | Settings/eval-dashboard/test-suite action handlers      | Those commands stay unregistered       |
| `arm_webview_probe`          | Monaco webview probe at startup                         | Probe runs lazily on first editor open |

The eval-harness policy guards in `writeragent_finish` still apply to the
hooks: terminate-listener, core handlers, and the webview probe are skipped
under `Policy.eval_harness`, and icon pre-loading runs only under
`Policy.production`.
