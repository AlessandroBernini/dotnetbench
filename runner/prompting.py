"""Prompt builder and answer extractor for DotNetBench."""
from __future__ import annotations

import json
import re
from pathlib import Path


def build_prompt(task_dir: Path) -> str:
    """prompt.md followed by every skeleton file (never tests/perf/reference/task.json)."""
    task_dir = Path(task_dir)
    parts = [(task_dir / "prompt.md").read_text(encoding="utf-8").rstrip(), "", "## Project files", ""]
    skeleton = task_dir / "skeleton"
    files = sorted((f for f in skeleton.rglob("*") if f.is_file()
                    and not {"bin", "obj"} & set(f.relative_to(skeleton).parts)),
                   key=lambda f: f.relative_to(skeleton).as_posix())
    for f in files:
        rel = f.relative_to(skeleton).as_posix()
        lang = "xml" if f.suffix.lower() in (".csproj", ".props", ".targets") else "csharp"
        parts += [f"### {rel}", "", f"```{lang}", f.read_text(encoding="utf-8").rstrip("\n"), "```", ""]
    return "\n".join(parts)


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_BLOCK = re.compile(r"```([^\n`]*)\n(.*?)```", re.DOTALL)
_CSHARP_TAGS = {"csharp", "cs", "c#", "c-sharp", "dotnet"}
_OTHER_TAGS = {"bash", "sh", "shell", "powershell", "pwsh", "ps1", "cmd", "bat", "json", "xml", "yaml", "yml",
               "text", "txt", "console", "diff", "csproj", "html", "sql", "python", "py", "markdown", "md"}
_CSHARP_HINT = re.compile(r"\b(namespace|using\s+[\w.]+;|class|struct|record|interface|public|internal|static)\b")


def _looks_like_csharp(code: str) -> bool:
    return bool(_CSHARP_HINT.search(code)) and ("{" in code or ";" in code)


def _prefer_file(pool: list[str], stem: str) -> str:
    """Among several C# blocks pick the one that is the file itself: the last block that declares a type named like the
    editable file (e.g. `class Calculator`, `static class`, `record`); only if none does, the last block with a namespace
    declaration; else the longest block. A short "Example usage" snippet (even one with its own `namespace Demo;`)
    before or after the real file is thus ignored when the file declares its type."""
    typed = re.compile(rf"\b(class|struct|record|interface|enum)\s+{re.escape(stem)}\b") if stem else None
    spaced = re.compile(r"^\s*namespace\s+[\w.]+", re.M)
    for rx in (typed, spaced):
        hits = [c for c in pool if rx is not None and rx.search(c)]
        if hits:
            return hits[-1]
    return max(pool, key=len)


def _pick_block(blocks: list[tuple[str, str]], stem: str = "") -> str | None:
    """C#-tagged blocks first, then untagged blocks that look like C# (see _prefer_file for choosing among them);
    otherwise the longest block that is not a known non-C# kind; otherwise the longest block."""
    tagged = [c for t, c in blocks if t.strip().lower() in _CSHARP_TAGS]
    if tagged:
        return _prefer_file(tagged, stem)
    untagged = [c for t, c in blocks if not t.strip() and _looks_like_csharp(c)]
    if untagged:
        return _prefer_file(untagged, stem)
    others = [c for t, c in blocks if t.strip().lower() not in _OTHER_TAGS]
    pool = others or [c for _, c in blocks]
    return max(pool, key=len) if pool else None


def extract_code(response: str, task_cfg: dict) -> dict[str, str]:
    """Map editable path -> code. Single editable file: the C# fenced block that is the file (see _pick_block),
    the whole response if there are no fences. <think>...</think> sections are dropped first."""
    text = _THINK.sub("", response)
    text = re.sub(r"^.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE) if "</think>" in text.lower() else text
    editable = task_cfg["editable"]
    if len(editable) != 1:
        raise NotImplementedError("multi-file answers are not supported yet")
    code = _pick_block(_BLOCK.findall(text), Path(editable[0]).stem)
    if code is None:
        code = text
    return {editable[0]: code.strip("\n") + "\n"}
