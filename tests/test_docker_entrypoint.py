"""docker-entrypoint.sh, run with sh. The script uses fixed /config and /app paths, so the test runs a copy
with those two prefixes pointed at temp folders (the script itself is unchanged), and puts stub `python` and
`pip` commands first on PATH that record how they were called."""
import os
import shutil
import subprocess

import pytest

from conftest import ROOT

STUB = """#!/bin/sh
for a in "$@"; do printf '%s\\n' "$a"; done > "$STUB_LOG.$(basename "$0")"
"""


@pytest.fixture
def entrypoint(tmp_path):
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no sh")
    config, app_dir, bin_dir = tmp_path / "config", tmp_path / "app", tmp_path / "bin"
    for d in (config, app_dir, bin_dir):
        d.mkdir()
    script = (ROOT / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert script.count("/config") >= 3 and "/app/spelunkr2jellyfin.py" in script
    script = script.replace("/config", str(config)).replace("/app", str(app_dir))
    (tmp_path / "entrypoint.sh").write_text(script, encoding="utf-8")
    for name in ("python", "pip"):
        p = bin_dir / name
        p.write_text(STUB)
        p.chmod(0o755)
    log = tmp_path / "called"

    def run(*args, **env):
        base = {"PATH": "%s%s%s" % (bin_dir, os.pathsep, os.environ.get("PATH", "")), "STUB_LOG": str(log),
                "PUBLIC_URL": "", "GPU": "", "UPDATE_YTDLP": "false", "EXTRA_ARGS": ""}
        base.update(env)
        r = subprocess.run([sh, str(tmp_path / "entrypoint.sh")] + list(args), env=base, capture_output=True,
                           text=True, timeout=30, cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        called = {}
        for name in ("python", "pip"):
            f = tmp_path / ("called.%s" % name)
            called[name] = f.read_text().splitlines() if f.exists() else None
            if f.exists():
                f.unlink()
        return r.stdout, called

    run.config, run.app = config, app_dir
    return run


def base_args(run):
    return ["-u", "%s/spelunkr2jellyfin.py" % run.app, "--port", "8765", "--cache", "%s/cache" % run.config,
            "--channels", "%s/channels.json" % run.config]


def test_without_channels_file(entrypoint):
    out, called = entrypoint()
    assert "no %s/channels.json - serving spelunkr.tv's channels only" % entrypoint.config in out
    assert called["python"] == base_args(entrypoint)
    assert called["pip"] is None                       # UPDATE_YTDLP=false
    assert (entrypoint.config / "cache").is_dir()


def test_with_channels_file(entrypoint):
    (entrypoint.config / "channels.json").write_text("{}")
    out, called = entrypoint()
    assert out.strip() == "custom channels: %s/channels.json" % entrypoint.config
    assert called["python"] == base_args(entrypoint)


def test_public_url_gpu_extra_args_and_post_arguments(entrypoint):
    out, called = entrypoint("--only", "suplex", PUBLIC_URL="http://192.168.1.20:8765", GPU="/dev/dri/renderD128",
                             EXTRA_ARGS="--skip vacation-slides  --no-vhs-cards")
    # order: fixed options, then arguments given to the container, then PUBLIC_URL, GPU, and EXTRA_ARGS last
    assert called["python"] == base_args(entrypoint) + [
        "--only", "suplex", "--public-url", "http://192.168.1.20:8765", "--gpu-device", "/dev/dri/renderD128",
        "--skip", "vacation-slides", "--no-vhs-cards"]


def test_update_ytdlp(entrypoint):
    out, called = entrypoint(UPDATE_YTDLP="true")
    assert called["pip"] == ["install", "-q", "--no-cache-dir", "--disable-pip-version-check",
                             "--root-user-action=ignore", "-U", "yt-dlp[default]"]
    assert called["python"] == base_args(entrypoint)


def test_failed_ytdlp_update_still_starts(entrypoint, tmp_path):
    (tmp_path / "bin" / "pip").write_text("#!/bin/sh\nexit 1\n")
    out, called = entrypoint(UPDATE_YTDLP="true")
    assert "couldn't update yt-dlp - using the one in the image" in out
    assert called["python"] == base_args(entrypoint)
