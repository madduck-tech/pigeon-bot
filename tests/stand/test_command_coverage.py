"""The bot's command set is exercised by stand scenarios or recorded as an explicit gap
(ADR-0023). A new command fails here until it gets a scenario or a recorded gap."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# shortcut: the stand has no scenarios for these commands yet; add one and drop the entry
UNCOVERED = {"adult", "fortune", "pause", "profile"}


def _registered_commands() -> set[str]:
    names = set()
    for path in (ROOT / "src" / "pigeon" / "handlers").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Name)
                    and dec.func.id == "command"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                ):
                    names.add(dec.args[0].value)
    return names


def _stand_commands() -> set[str]:
    names = set()
    for path in (ROOT / "tools" / "stand" / "scenarios").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = re.match(r"^/([a-z_]+)(?:@[a-z_]+)?(?:\s|$)", node.value)
                if match:
                    names.add(match.group(1))
    return names


def test_uncovered_commands_are_exactly_the_recorded_gaps() -> None:
    gaps = _registered_commands() - _stand_commands()
    assert gaps == UNCOVERED, (
        "a new command needs a stand scenario (or an explicit UNCOVERED entry); "
        "a covered or removed command must be dropped from UNCOVERED"
    )


def test_stand_scenarios_only_reference_registered_commands() -> None:
    assert _stand_commands() <= _registered_commands()
