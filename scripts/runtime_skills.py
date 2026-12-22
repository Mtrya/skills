#!/usr/bin/env python3
"""Refresh upstream skills, then keep the selected skills in the universal store."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "runtime-skills.json"
SOURCES = {
    "lark": {"larksuite/cli", "open.feishu.cn", "open.larksuite.com"},
    "hf": {"huggingface/skills"},
    "hyperframes": {"heygen-com/hyperframes"},
    "inspire": {"realzillionx/inspireskill"},
    "colab": {"googlecolab/google-colab-cli"},
}


def load_manifest(path=MANIFEST):
    manifest = json.loads(path.read_text())
    if set(manifest) != set(SOURCES):
        raise ValueError("The manifest must contain lark, hf, hyperframes, inspire and colab.")
    for runtime, names in manifest.items():
        if not isinstance(names, list) or not names:
            raise ValueError(f"{runtime}: expected a nonempty list of skill names")
        if any(not isinstance(n, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", n) for n in names):
            raise ValueError(f"{runtime}: invalid skill name")
        if len(names) != len(set(names)):
            raise ValueError(f"{runtime}: duplicate skill name")
    return manifest


def run(*args, capture=False, **kwargs):
    if not capture:
        subprocess.run(args, check=True, **kwargs)
        return None
    # Some Node CLIs exit before a piped stdout is flushed. A regular file
    # captures their complete JSON, including inventories larger than 8 KiB.
    with tempfile.TemporaryFile(mode="w+") as output:
        subprocess.run(args, check=True, stdout=output, **kwargs)
        output.seek(0)
        return output.read().strip()


def inventory():
    return json.loads(run("npx", "--yes", "skills", "list", "--global", "--json", capture=True))


def owned_skills(runtime, entries, selected=()):
    selected = set(selected)
    return {
        entry["name"] for entry in entries
        if entry.get("status") != "missing"
        and (
            str(entry.get("source") or "").lower() in SOURCES[runtime]
            or (runtime == "hf" and entry.get("path") and (Path(entry["path"]) / ".hf-skill-manifest.json").is_file())
            # colab only displays its bundled skill (`colab skill`); the updater
            # materializes it in the universal store, so the skills CLI has no
            # installation record to attribute.
            or (runtime == "colab" and entry["name"] in selected)
        )
    }


def validate_installed(names, destination):
    for name in names:
        path = destination / name / "SKILL.md"
        if not path.is_file():
            raise RuntimeError(f"Selected skill was not installed: {name}")
        text = path.read_text()
        frontmatter = text.split("---", 2)
        if len(frontmatter) != 3:
            raise RuntimeError(f"Missing skill frontmatter: {path}")
        match = re.search(r"^name:\s*([^\n]+)", frontmatter[1], re.MULTILINE)
        if not match or match[1].strip().strip("\"'") != name:
            raise RuntimeError(f"Installed skill name does not match {name}: {path}")


SKIP_MIRROR_SCAN = {
    ".cache", ".cargo", ".deno", ".local", ".npm", ".pnpm-store", ".rustup",
    ".Trash", ".vscode-server", ".zcompcache", ".zsh_sessions",
}


def _home_dir(variable, default):
    value = os.environ.get(variable, "").strip()
    return Path(value) if value and Path(value).is_absolute() else default


def _agent_skill_dirs(home):
    """Directories outside the shared stores where installers mirror skills."""
    found = []
    seen = set()

    def add(path):
        if path.is_symlink() or not path.is_dir():
            return
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.append(path)

    def scan(base, nested):
        try:
            children = list(base.iterdir())
        except OSError:
            return
        for child in children:
            if nested and (not child.name.startswith(".") or child.name in SKIP_MIRROR_SCAN):
                continue
            if child.is_symlink() or not child.is_dir():
                continue
            add(child / "skills")
            if not nested:
                continue
            try:
                grandchildren = list(child.iterdir())
            except OSError:
                continue
            for grandchild in grandchildren:
                if not grandchild.is_symlink() and grandchild.is_dir():
                    add(grandchild / "skills")

    scan(home, nested=True)
    scan(_home_dir("XDG_CONFIG_HOME", home / ".config"), nested=False)
    for variable, default in (
        ("CLAUDE_CONFIG_DIR", ".claude"),
        ("CODEX_HOME", ".codex"),
        ("VIBE_HOME", ".vibe"),
        ("HERMES_HOME", ".hermes"),
        ("AUTOHAND_HOME", ".autohand"),
    ):
        add(_home_dir(variable, home / default) / "skills")
    return found


def remove_agent_mirrors(names, home):
    """Remove symlinks that installers mirror into agent-specific skill directories."""
    names = set(names)
    if not names:
        return
    stores = {
        (home / ".agents/skills").resolve(),
        (_home_dir("CLAUDE_CONFIG_DIR", home / ".claude") / "skills").resolve(),
    }
    for root in _agent_skill_dirs(home):
        if root.resolve() in stores:
            continue
        for name in names:
            link = root / name
            if not link.is_symlink():
                continue
            target = Path(os.path.realpath(link))
            if target.name == name and target.parent in stores:
                link.unlink()


def reconcile(runtime, selected, home, *, workdir):
    destination = home / ".agents/skills"
    entries = inventory()
    owned = owned_skills(runtime, entries, selected)
    missing = set(selected) - owned
    if missing:
        raise RuntimeError(f"{runtime}: upstream did not install selected skills: {', '.join(sorted(missing))}")
    validate_installed(selected, destination)

    lock_path = home / ".agents/.skill-lock.json"
    lock = json.loads(lock_path.read_text()) if lock_path.exists() else {"skills": {}}
    kept_entries = {name: lock["skills"][name] for name in selected if name in lock["skills"]}

    # Upstream knows all agent destinations. Keep the selected bytes while it
    # removes the runtime's installations and mirrors, then restore one copy.
    with tempfile.TemporaryDirectory(prefix="selected-skills-") as temp:
        backup = Path(temp)
        for name in selected:
            shutil.copytree(destination / name, backup / name)
        try:
            run("npx", "--yes", "skills", "remove", *sorted(owned), "--global", "--yes", cwd=workdir)
        finally:
            destination.mkdir(parents=True, exist_ok=True)
            for name in selected:
                target = destination / name
                if target.is_symlink():
                    target.unlink()
                elif target.exists():
                    shutil.rmtree(target)
                shutil.copytree(backup / name, target)
            if kept_entries:
                lock = json.loads(lock_path.read_text())
                lock["skills"].update(kept_entries)
                lock_path.write_text(json.dumps(lock, indent=2) + "\n")
    # HyperFrames links other agent directories itself, outside skills CLI records.
    if runtime == "hyperframes":
        remove_agent_mirrors(owned, home)
    check(runtime, selected, home)


def check(runtime, selected, home):
    actual = owned_skills(runtime, inventory(), selected)
    if actual != set(selected):
        raise RuntimeError(f"{runtime}: installed {sorted(actual)}, expected {sorted(selected)}")
    validate_installed(selected, home / ".agents/skills")
    print(f"{runtime}: {len(selected)} selected skills installed in ~/.agents/skills", flush=True)


def detach_legacy_links(runtime, home):
    source = {"lark": REPO / "lark", "hf": REPO / "tools/hf-cli"}.get(runtime)
    if source is None:
        return
    roots = [home / ".agents/skills", Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude")) / "skills",
             Path(os.environ.get("CODEX_HOME", home / ".codex")) / "skills"]
    for root in roots:
        for link in root.glob("*"):
            if link.is_symlink() and link.resolve().is_relative_to(source):
                link.unlink()


def purge_untracked(runtime, selected, home):
    """Remove installer-written copies that the skills CLI does not track."""
    entries = inventory()
    stale = sorted({entry["name"] for entry in entries if entry["name"] in selected}
                   - owned_skills(runtime, entries, selected))
    if stale:
        run("npx", "--yes", "skills", "remove", *stale, "--global", "--yes")
    for name in sorted(selected):
        target = Path(os.environ.get("KIMI_CODE_HOME", home / ".kimi-code")) / "skills" / name
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)


def enable_managed_skills(home):
    """Disable HyperFrames' automatic skill writes in future shell sessions."""
    shell = Path(os.environ.get("SHELL", "/bin/bash")).name
    if shell == "fish":
        config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
        path = config / "fish/conf.d/runtime-skills.fish"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Companion skills are managed by update-runtimes.sh.\nset -gx HYPERFRAMES_SKIP_SKILLS 1\n")
    else:
        line = "export HYPERFRAMES_SKIP_SKILLS=1 # Companion skills are managed by update-runtimes.sh."
        if shell == "zsh":
            paths = [Path(os.environ.get("ZDOTDIR", home)) / ".zshenv"]
        else:
            # Bash reads only the first existing login file in this order.
            login_files = [home / name for name in (".bash_profile", ".bash_login", ".profile")]
            login_file = next((path for path in login_files if path.exists()), home / ".profile")
            paths = [login_file, home / ".bashrc"]
        for path in paths:
            text = path.read_text() if path.exists() else ""
            if line not in text.splitlines():
                with path.open("a") as stream:
                    stream.write("\n" + line + "\n")


def install(runtime, selected, home):
    detach_legacy_links(runtime, home)
    # A neutral working directory avoids project-local installer discovery.
    with tempfile.TemporaryDirectory(prefix="runtime-skills-") as temp:
        print(f"Updating {runtime} and its skills...", flush=True)
        if runtime == "lark":
            if shutil.which("lark-cli"):
                run("lark-cli", "update", "--force", cwd=temp)
            else:
                run("npx", "--yes", "@larksuite/cli@latest", "install", stdin=subprocess.DEVNULL, cwd=temp)
        elif runtime == "hf":
            run("uv", "tool", "install", "--upgrade", "--force", "huggingface_hub", cwd=temp)
            hf = str(Path(run("uv", "tool", "dir", "--bin", capture=True)) / "hf")
            available = {entry["name"] for entry in json.loads(run(hf, "skills", "list", "--json", capture=True, cwd=temp))}
            missing = set(selected) - available
            if missing:
                raise RuntimeError(f"Unknown Hugging Face skills: {', '.join(sorted(missing))}")
            for name in selected:
                run(hf, "skills", "add", name, "--dest", str(home / ".agents/skills"), "--force", cwd=temp)
        elif runtime == "inspire":
            run("uv", "tool", "install", "--upgrade", "--force", "inspire-skill", cwd=temp)
            purge_untracked(runtime, selected, home)
            run("npx", "--yes", "skills", "add", "realzillionx/inspireskill", "--global", "--skill", "inspire", "--yes", cwd=temp)
        elif runtime == "colab":
            run("uv", "tool", "install", "--upgrade", "--force", "google-colab-cli", cwd=temp)
            colab = str(Path(run("uv", "tool", "dir", "--bin", capture=True)) / "colab")
            text = run(colab, "skill", capture=True, cwd=temp)
            frontmatter = text.split("---", 2)
            match = re.search(r"^name:\s*([^\n]+)", frontmatter[1], re.MULTILINE) if len(frontmatter) == 3 else None
            if not match or match[1].strip() != "colab-operator":
                raise RuntimeError("colab: `colab skill` did not print the colab-operator skill")
            target = home / ".agents/skills" / "colab-operator"
            target.mkdir(parents=True, exist_ok=True)
            (target / "SKILL.md").write_text(text + "\n")
        else:
            run("npm", "install", "--global", "hyperframes@latest", cwd=temp)
            binary = str(Path(run("npm", "prefix", "--global", capture=True)) / "bin/hyperframes")
            env = dict(os.environ, HYPERFRAMES_SKIP_SKILLS="0")
            run(binary, "skills", cwd=temp, env=env)
        reconcile(runtime, selected, home, workdir=temp)
        if runtime == "hyperframes":
            enable_managed_skills(home)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", choices=[*SOURCES, "all"])
    parser.add_argument("--check", action="store_true", help="Verify installed selections without updating")
    args = parser.parse_args()
    manifest = load_manifest()
    runtimes = list(manifest) if args.runtime == "all" else [args.runtime]
    for runtime in runtimes:
        if args.check:
            check(runtime, manifest[runtime], Path.home())
        else:
            install(runtime, manifest[runtime], Path.home())


if __name__ == "__main__":
    main()
