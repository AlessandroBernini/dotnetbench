"""Plain-python tests for prompting.extract_code: python runner/test_prompting.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prompting import extract_code  # noqa: E402

CFG = {"editable": ["Lib/X.cs"]}
CS = "namespace Lib;\npublic static class X { public static int F() => 1; }"


def get(resp: str) -> str:
    return extract_code(resp, CFG)["Lib/X.cs"]


def test_single_block():
    assert get(f"Here:\n```csharp\n{CS}\n```\n") == CS + "\n"


def test_untagged_block():
    assert get(f"```\n{CS}\n```") == CS + "\n"


def test_think_tags():
    r = f"<think>draft ```csharp\nclass Bad {{}}\n``` hmm</think>\n```csharp\n{CS}\n```"
    assert get(r) == CS + "\n"
    assert get(f"reasoning without open tag</think>```cs\n{CS}\n```") == CS + "\n"


def test_trailing_bash_block():
    r = f"```csharp\n{CS}\n```\nRun it with:\n```bash\ndotnet test\n```\n"
    assert get(r) == CS + "\n"
    r = f"```\n{CS}\n```\n```powershell\ndotnet test --filter X\n```\n```json\n{{\"a\": 1}}\n```"
    assert get(r) == CS + "\n"


def test_last_csharp_block_wins():
    first = "public class A { }"
    assert get(f"```csharp\n{first}\n```\nfixed:\n```csharp\n{CS}\n```") == CS + "\n"


USAGE = "var r = X.F();\nConsole.WriteLine(r);"


def test_usage_snippet_after_the_file():
    assert get(f"```csharp\n{CS}\n```\nExample usage:\n```csharp\n{USAGE}\n```") == CS + "\n"


def test_usage_snippet_before_the_file():
    assert get(f"Example usage:\n```csharp\n{USAGE}\n```\nFull file:\n```csharp\n{CS}\n```") == CS + "\n"


def test_two_full_blocks_take_the_last():
    first = CS.replace("=> 1", "=> 0")
    assert get(f"```csharp\n{first}\n```\nFixed:\n```csharp\n{CS}\n```") == CS + "\n"


def test_no_declaring_block_takes_the_longest():
    a, b = "var a = 1;", "var a = 1;\nvar b = 2;\nvar c = 3;"
    assert get(f"```csharp\n{b}\n```\n```csharp\n{a}\n```") == b + "\n"


def test_untagged_usage_after_untagged_file():
    assert get(f"```\n{CS}\n```\n```\n{USAGE} public int Y;\n```") == CS + "\n"


def test_only_non_csharp_blocks_falls_back_to_longest():
    assert get("```bash\nls\n```\n```bash\nls -la /tmp\n```") == "ls -la /tmp\n"


def test_no_fences():
    assert get(CS) == CS + "\n"


NS_USAGE = "namespace Demo;\nvar r = X.F();\nConsole.WriteLine(r);"


def test_usage_with_namespace_after_the_file():
    assert get(f"```csharp\n{CS}\n```\nUsage:\n```csharp\n{NS_USAGE}\n```") == CS + "\n"


def test_usage_with_namespace_before_the_file():
    assert get(f"Usage:\n```csharp\n{NS_USAGE}\n```\nFile:\n```csharp\n{CS}\n```") == CS + "\n"


def test_file_without_namespace():
    f = "using System;\npublic class X { public int F() => 1; }"
    assert get(f"```csharp\n{f}\n```\n```csharp\n{NS_USAGE}\n```") == f + "\n"


def test_static_class_without_namespace():
    f = "public static class X { public static int F() => 1; }"
    assert get(f"```csharp\n{f}\n```\n```csharp\n{NS_USAGE}\n```") == f + "\n"


def test_record():
    f = "public sealed record X(int A, int B);"
    assert get(f"```csharp\n{f}\n```\n```csharp\n{NS_USAGE}\n```") == f + "\n"


def test_stem_is_matched_as_a_whole_word():
    f = "public class X { }"
    other = "namespace Demo;\npublic class XTests { }"
    assert get(f"```csharp\n{f}\n```\n```csharp\n{other}\n```") == f + "\n"


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("ok  ", name)
            except AssertionError:
                fails += 1
                print("FAIL", name)
    sys.exit(1 if fails else 0)
