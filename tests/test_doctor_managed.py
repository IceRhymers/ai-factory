"""Reading org-managed Claude Code and Codex config: each source, its keys,
the keys that pin inference or turn bypass mode off, the token helper it
names, and what can't be read. No values are kept but the helper's command."""

import base64
import json
import plistlib
from pathlib import Path

from ai_factory.doctor.managed import Source, sources

CLAUDE_MAC = Path("Library/Application Support/ClaudeCode")
CLAUDE_LINUX = Path("etc/claude-code")
CODEX = Path("etc/codex")
PREFERENCES = Path("Library/Managed Preferences")


def _write(root: Path, path: Path | str, data: str | bytes) -> Path:
    full = root / path
    full.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        full.write_bytes(data)
    else:
        full.write_text(data)
    return full


def _toml64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def test_nothing_managed(tmp_path: Path) -> None:
    assert sources(tmp_path, "darwin", "alice") == []
    assert sources(tmp_path, "linux", "alice") == []


def test_claude_settings_and_their_drop_ins(tmp_path: Path) -> None:
    main = _write(
        tmp_path,
        CLAUDE_LINUX / "managed-settings.json",
        json.dumps(
            {
                "apiKeyHelper": "/opt/helper",
                "env": {
                    "ANTHROPIC_BASE_URL": "https://gateway.example.com",
                    "ANTHROPIC_VERTEX_BASE_URL": "https://vertex.example.com",
                    "ANTHROPIC_CUSTOM_HEADERS": "x: y",
                    "CLAUDE_CODE_USE_VERTEX": "1",
                    "CLAUDE_CODE_SKIP_VERTEX_AUTH": "1",
                    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
                    "AWS_BEARER_TOKEN_BEDROCK": "secret",
                },
                "permissions": {"disableBypassPermissionsMode": "disable"},
                "modelOverrides": {},
            }
        ),
    )
    drop_in = _write(
        tmp_path, CLAUDE_LINUX / "managed-settings.d" / "10-hooks.json", '{"hooks": {}}'
    )
    _write(tmp_path, CLAUDE_LINUX / "managed-settings.d" / ".hidden.json", '{"apiKeyHelper": 1}')
    _write(tmp_path, CLAUDE_LINUX / "managed-settings.d" / "notes.txt", "not settings")
    mcp = _write(tmp_path, CLAUDE_LINUX / "managed-mcp.json", '{"mcpServers": {}}')
    _write(tmp_path, CLAUDE_MAC / "managed-settings.json", '{"apiKeyHelper": "x"}')
    found = sources(tmp_path, "linux", "alice")
    assert found == [
        Source(
            "claude-native",
            str(main),
            keys=(
                "apiKeyHelper",
                "env.ANTHROPIC_BASE_URL",
                "env.ANTHROPIC_VERTEX_BASE_URL",
                "env.ANTHROPIC_CUSTOM_HEADERS",
                "env.CLAUDE_CODE_USE_VERTEX",
                "env.CLAUDE_CODE_SKIP_VERTEX_AUTH",
                "env.CLAUDE_CODE_ENABLE_TELEMETRY",
                "env.AWS_BEARER_TOKEN_BEDROCK",
                "permissions.disableBypassPermissionsMode",
                "modelOverrides",
            ),
            pins=(
                "apiKeyHelper",
                "env.ANTHROPIC_BASE_URL",
                "env.ANTHROPIC_VERTEX_BASE_URL",
                "env.CLAUDE_CODE_USE_VERTEX",
                "env.CLAUDE_CODE_SKIP_VERTEX_AUTH",
                "env.AWS_BEARER_TOKEN_BEDROCK",
                "modelOverrides",
            ),
            bypass_off=("permissions.disableBypassPermissionsMode",),
            helper=("/bin/sh", "-c", "/opt/helper"),
        ),
        Source("claude-native", str(drop_in), keys=("hooks",)),
        Source("claude-native", str(mcp), keys=("mcpServers",)),
    ]
    assert found[0].others == ("env.ANTHROPIC_CUSTOM_HEADERS", "env.CLAUDE_CODE_ENABLE_TELEMETRY")


def test_claude_bypass_left_on(tmp_path: Path) -> None:
    _write(
        tmp_path,
        CLAUDE_MAC / "managed-settings.json",
        '{"permissions": {"disableBypassPermissionsMode": "enable", "allow": []}}',
    )
    (found,) = sources(tmp_path, "darwin", "alice")
    assert found.bypass_off == ()
    assert found.others == (
        "permissions.disableBypassPermissionsMode",
        "permissions.allow",
    )


def test_claude_preferences_on_a_mac(tmp_path: Path) -> None:
    machine = _write(
        tmp_path,
        PREFERENCES / "com.anthropic.claudecode.plist",
        plistlib.dumps({"forceLoginMethod": "console"}),
    )
    mine = _write(
        tmp_path,
        PREFERENCES / "alice" / "com.anthropic.claudecode.plist",
        plistlib.dumps({"env": {"ANTHROPIC_API_KEY": "secret"}}),
    )
    _write(
        tmp_path,
        PREFERENCES / "bob" / "com.anthropic.claudecode.plist",
        plistlib.dumps({"apiKeyHelper": "x"}),
    )
    assert sources(tmp_path, "darwin", "alice") == [
        Source(
            "claude-native",
            str(machine),
            keys=("forceLoginMethod",),
            pins=("forceLoginMethod",),
        ),
        Source(
            "claude-native",
            str(mine),
            keys=("env.ANTHROPIC_API_KEY",),
            pins=("env.ANTHROPIC_API_KEY",),
        ),
    ]
    assert sources(tmp_path, "linux", "alice") == []


def test_codex_config_and_requirements(tmp_path: Path) -> None:
    config = _write(
        tmp_path,
        CODEX / "managed_config.toml",
        'model_provider = "org"\nmodel = "m"\napproval_policy = "never"\n'
        'sandbox_mode = "workspace-write"\n[model_providers.org]\nbase_url = "https://x"\n',
    )
    requirements = _write(
        tmp_path,
        CODEX / "requirements.toml",
        'allowed_approval_policies = ["on-request", "never"]\n'
        'allowed_sandbox_modes = ["read-only", "workspace-write"]\n'
        'chatgpt_base_url = "https://y"\nprofile = "z"\n',
    )
    assert sources(tmp_path, "linux", "alice") == [
        Source(
            "codex-native",
            str(config),
            keys=("model_provider", "model", "approval_policy", "sandbox_mode", "model_providers"),
            pins=("model_provider", "model_providers"),
            bypass_off=("sandbox_mode",),
        ),
        Source(
            "codex-native",
            str(requirements),
            keys=(
                "allowed_approval_policies",
                "allowed_sandbox_modes",
                "chatgpt_base_url",
                "profile",
            ),
            pins=("chatgpt_base_url",),
            bypass_off=("allowed_sandbox_modes",),
        ),
    ]


def test_codex_preferences_hold_base64_toml(tmp_path: Path) -> None:
    plist = _write(
        tmp_path,
        PREFERENCES / "com.openai.codex.plist",
        plistlib.dumps(
            {
                "config_toml_base64": _toml64('openai_base_url = "https://x"\n'),
                "requirements_toml_base64": _toml64('allowed_approval_policies = ["on-request"]\n'),
                "other": 1,
            }
        ),
    )
    assert sources(tmp_path, "darwin", "alice") == [
        Source(
            "codex-native",
            f"{plist} (config_toml_base64)",
            keys=("openai_base_url",),
            pins=("openai_base_url",),
        ),
        Source(
            "codex-native",
            f"{plist} (requirements_toml_base64)",
            keys=("allowed_approval_policies",),
            bypass_off=("allowed_approval_policies",),
        ),
    ]


def test_the_token_helpers(tmp_path: Path) -> None:
    _write(tmp_path, CLAUDE_LINUX / "managed-settings.json", '{"apiKeyHelper": "org-token -c"}')
    _write(tmp_path, CLAUDE_LINUX / "managed-settings.d" / "10.json", '{"apiKeyHelper": ""}')
    _write(
        tmp_path,
        CODEX / "managed_config.toml",
        'model_provider = "org"\n[model_providers.org.auth]\n'
        'command = "org-token"\nargs = ["--for", "codex"]\n'
        '[model_providers.other.auth]\ncommand = "other-token"\n',
    )
    _write(
        tmp_path,
        CODEX / "requirements.toml",
        'model_provider = "org"\n[model_providers.org.auth]\ncommand = "org-token"\n',
    )
    found = sources(tmp_path, "linux", "alice")
    assert [s.helper for s in found] == [
        ("/bin/sh", "-c", "org-token -c"),
        (),
        ("org-token", "--for", "codex"),
        (),
    ]
    assert "org-token" not in repr(found)


def test_codex_config_with_no_token_helper(tmp_path: Path) -> None:
    for n, config in enumerate(
        [
            'model_provider = "org"\n[model_providers.other.auth]\ncommand = "x"\n',
            '[model_providers.org.auth]\ncommand = "x"\n',
            'model_provider = ["org"]\n[model_providers.org.auth]\ncommand = "x"\n',
            'model_provider = "org"\n[model_providers.org]\nauth = "x"\n',
            'model_provider = "org"\n[model_providers.org.auth]\nargs = ["x"]\n',
            'model_provider = "org"\n[model_providers.org.auth]\ncommand = "x"\nargs = "y"\n',
            'model_provider = "org"\n[model_providers.org.auth]\ncommand = "x"\nargs = [1]\n',
        ]
    ):
        _write(tmp_path / str(n), CODEX / "managed_config.toml", config)
        (source,) = sources(tmp_path / str(n), "linux", "alice")
        assert source.helper == (), config


def test_what_cant_be_read(tmp_path: Path) -> None:
    _write(tmp_path, CLAUDE_MAC / "managed-settings.json", "[1, 2]")
    _write(tmp_path, CLAUDE_MAC / "managed-mcp.json", "{")
    _write(tmp_path, CLAUDE_MAC / "managed-settings.d" / "a.json", b"\xff\xfe")
    _write(tmp_path, CODEX / "managed_config.toml", "model = \n")
    _write(tmp_path, PREFERENCES / "com.anthropic.claudecode.plist", b"not a plist")
    _write(
        tmp_path,
        PREFERENCES / "com.openai.codex.plist",
        plistlib.dumps({"config_toml_base64": "not base64!", "requirements_toml_base64": 3}),
    )
    errors = [(Path(s.where).name, s.error) for s in sources(tmp_path, "darwin", "alice")]
    assert errors == [
        ("managed-settings.json", "it isn't a JSON object"),
        ("a.json", "it isn't UTF-8"),
        ("managed-mcp.json", "it isn't valid JSON (line 1)"),
        ("com.anthropic.claudecode.plist", "it isn't a valid plist"),
        ("managed_config.toml", "it isn't valid TOML (line 1)"),
        ("com.openai.codex.plist (config_toml_base64)", "it isn't base64 UTF-8 text"),
        ("com.openai.codex.plist (requirements_toml_base64)", "it isn't base64 text"),
    ]
