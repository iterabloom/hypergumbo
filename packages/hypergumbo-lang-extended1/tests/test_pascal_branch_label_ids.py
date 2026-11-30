# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pascal.py
"""WI-zisam (owner decision C2, scheme v21): a Pascal routine's open
``{$IFDEF}`` / ``{$IF}`` / ``{$ELSE}`` branches are in its stable id's chain,
read by the C family's directive reader (``analyze.c_family.
c_family_open_guards``, WI-sifar), which reads Pascal's directive tokens too.

``function Run(x: Integer): Integer`` under ``{$IFDEF FAST}`` and again
under ``{$ELSE}`` tied (one pre-split id). A routine in no branch keeps its
value.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_extended1.pascal import analyze_pascal


def _ids(tmp_path: Path, text: str) -> dict[tuple[str, int], str]:
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.pas").write_text(text)
    return {(s.name, s.span.start_line): s.stable_id for s in analyze_pascal(tmp_path).symbols}


_BRANCHES = """unit a;
interface
implementation
{$IFDEF FAST}
function Run(x: Integer): Integer; begin Result := x; end;
{$ELSE}
function Run(x: Integer): Integer; begin Result := -x; end;
{$ENDIF}
{$IF Defined(A)}
procedure Inner; begin end;
{$ELSEIF Defined(B)}
procedure Inner; begin end;
{$IFEND}
procedure Outer;
begin end;
function Plain(x: Integer): Integer; begin Result := x; end;
end.
"""


def test_alternatives_in_branches_do_not_tie(tmp_path: Path) -> None:
    ids = _ids(tmp_path, _BRANCHES)
    assert ids[("Run", 5)] != ids[("Run", 7)]
    assert ids[("Inner", 10)] != ids[("Inner", 12)]


def test_a_routine_in_no_branch_keeps_its_value(tmp_path: Path) -> None:
    guarded = _ids(tmp_path, _BRANCHES)
    plain = _ids(tmp_path, (
        "unit a;\ninterface\nimplementation\n"
        "procedure Outer;\nbegin end;\n"
        "function Plain(x: Integer): Integer; begin Result := x; end;\nend.\n"
    ))
    assert guarded[("Plain", 16)] == plain[("Plain", 6)]
    assert guarded[("Outer", 14)] == plain[("Outer", 4)]
