# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which of the C, C++ and ObjC analyzers owns a ``.h`` file (WI-somod).

A ``.h`` is claimed by three grammars. Before this module each analyzer
decided on its own: ObjC took every ``*.h`` in the repository, C took them
unless the repo held any C++ file, and C++ took them only if it held a C++
SOURCE file. So every header was parsed twice, and each grammar's failure on
the other dialect's syntax was reported as a partial parse (WI-bulaz measured
about half the ``.h`` rows that way: AFNetworking's C analyzer failed on 29
ObjC headers; crun's ObjC analyzer on 8 C headers, from which it emitted
nothing). The two C/C++ rules also disagreed: a repo with ``.hpp`` files and
no C++ source left its ``.h`` files to neither.

How It Works
------------
One rule, applied by all three finders, so each header has exactly one owner:

1. A header with an ObjC marker at the start of a line is ObjC. The markers
   are syntax no C or C++ grammar parses: ``@interface``, ``@protocol``,
   ``@class``, ``@property``, ``@end``, ``@implementation``, ``@import``, and
   ``#import``. This includes the mixed header that guards ObjC behind
   ``#ifdef __OBJC__`` (``vulkan_metal.h``): only the ObjC grammar parses both
   halves.
2. Otherwise C++ owns it if the repo holds any C++ file (source or
   ``.hpp``/``.hxx``); in a repo whose only C++ is Objective-C++ (``.mm``),
   if it holds C++ itself; else C.

An unmarked header goes to C or C++ even in a pure-ObjC project. It is C
syntax by definition, and the ObjC analyzer emits only ObjC constructs, so
giving it to ObjC would drop its declarations: measured, fmdb's
``fts3_tokenizer.h`` holds the ``sqlite3_tokenizer_module`` struct, which only
the C analyzer extracts.

Why content and not repository shape alone. Mixed repositories are common and
large: grpc, pytorch, tensorflow, whisper.cpp and virtualbox all carry ObjC
headers among thousands of C/C++ ones. A repo-level rule would hand one
dialect's headers to the other grammar wholesale. Measured on 27 local repos
with headers and an ObjC signal, every ObjC-repo header the markers miss is
macros or C-syntax declarations (either grammar parses them), and every
C-repo header they hit is a real ObjC or mixed header (Cocoa, Metal, iOS
bridging headers).

What a header's new owner does not extract. The ObjC analyzer emits ObjC
constructs only (classes, protocols, methods, properties), not C function
declarations or typedefs. On AFNetworking the C analyzer's 3 symbols from
ObjC headers go with it: 2 real C function declarations and 1 misparse (an
``NS_ENUM`` member read as a typedef).

The repository fact is read once per finder call with a short-circuiting
glob; the content read is the first 64 KB of the header, once per analysis
run (:func:`header_facts`: the run's FileIndex keeps what it says, so the C,
C++ and ObjC finders share one read, and the C++ finder decides a header's
owner and whether it is Objective-C++ from that one read). Only where it
decides something is a header searched for C++: an ObjC one (is it
Objective-C++?), and an unmarked one in a repo whose only C++ is a ``.mm``
(read a second time for it). A header whose only
ObjC is past that point stays C or C++: whisper.cpp's ``miniaudio.h`` (3.9 MB
of C with an ObjC class near line 35,600) keeps its C to the C++ analyzer and
loses the ObjC analyzer's 7 methods from that class.

Objective-C++ files go to two analyzers. A ``.mm`` and an ObjC header that
also holds C++ (a ``namespace``, a ``template``, a class definition, an
access label or a ``::`` name: :data:`_CPP_MARKER`, outside comments and
literals, so prose naming ``CA::copy_image`` is no C++) are Objective-C++: ObjC
still owns them, and :func:`objcxx_headers` (and ``cpp.py``'s finder, for ``.mm``) gives them to the C++ analyzer as
well, which parses their C++ view (``objcxx.py``: the ObjC respelled away) and
emits the C++ the ObjC grammar cannot read (``class nsCocoaWindow``, the
out-of-line ``nsCocoaWindow::Show``). Each construct has one owner, so nothing
is emitted twice (``objcxx.py``). A ``.mm`` alone does not make every
unmarked header C++'s (rule 2): in a repository with ``.mm`` files and no
other C++ file, an unmarked header goes to C++ only when it holds C++
(:data:`_CPP_MARKER`) and stays C's otherwise, so a C library's header keeps
its calls into the C sources beside it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, NamedTuple

from hypergumbo_core.discovery import find_files, run_memo

HeaderOwner = Literal["c", "cpp", "objc"]

_OBJC_MARKER = re.compile(
    rb"^[ \t]*(?:@(?:interface|protocol|class|property|end|implementation|import)\b"
    rb"|#[ \t]*import[ \t]*[<\"])",
    re.MULTILINE,
)

#: C++ that no C or ObjC header holds, at the start of a line: a namespace,
#: a template, a class definition (not ``@class``, not a forward
#: declaration), an access label; or a ``::`` name anywhere.
_CPP_MARKER = re.compile(
    rb"^[ \t]*(?:namespace\b|template[ \t]*<|(?:public|private|protected)[ \t]*:(?!:)"
    rb"|class[ \t]+\w+[^;\n]*[{:])"
    rb"|\b[A-Za-z_]\w*::~?[A-Za-z_]",
    re.MULTILINE,
)

#: Comments and string or character literals, which hold prose (``CA::copy``
#: in a doc comment of a pure ObjC header), not code: blanked, newlines kept,
#: before :data:`_CPP_MARKER` is searched.
_NOT_CODE = re.compile(
    rb'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'',
    re.DOTALL,
)

_READ_LIMIT = 65536

_CPP_FILES = ["*.cpp", "*.cc", "*.cxx", "*.hpp", "*.hxx"]


class HeaderFacts(NamedTuple):
    """What one header's first :data:`_READ_LIMIT` bytes say: whether it
    carries an ObjC marker, and whether it is Objective-C++ (an ObjC header
    that holds C++, :func:`holds_cpp`; only an ObjC header is searched)."""

    objc: bool
    objcxx: bool


def _read_head(path: Path) -> bytes:
    """The first :data:`_READ_LIMIT` bytes of ``path``; none when unreadable."""
    try:
        with path.open("rb") as handle:
            return handle.read(_READ_LIMIT)
    except OSError:
        return b""


def header_facts(path: Path) -> HeaderFacts:
    """:class:`HeaderFacts` of ``path``, read once per analysis run: the run's
    FileIndex keeps them (``discovery.run_memo``), so the C, C++ and ObjC
    finders, which each ask of every header, share one read."""
    return run_memo(path, ("header_facts", path), lambda: _facts_of(_read_head(path)))


def _facts_of(head: bytes) -> HeaderFacts:
    objc = bool(_OBJC_MARKER.search(head))
    return HeaderFacts(objc, objc and holds_cpp(head))


def _unmarked_holds_cpp(path: Path) -> bool:
    """Whether the unmarked header ``path`` holds C++: asked only in a repo
    whose only C++ is a ``.mm``, where it decides between C and C++; once
    per run, like :func:`header_facts`."""
    return run_memo(path, ("header_cpp", path), lambda: holds_cpp(_read_head(path)))


def classify_dot_h_file(path: Path) -> Literal["objc", "c_family"]:
    """``objc`` when the header carries ObjC-only syntax, else ``c_family``."""
    return "objc" if header_facts(path).objc else "c_family"


def is_objcxx_header(path: Path) -> bool:
    """An ObjC header that holds C++ too (module docstring)."""
    return header_facts(path).objcxx


def holds_cpp(head: bytes) -> bool:
    """Whether ``head`` holds C++ (:data:`_CPP_MARKER`) outside its comments
    and literals."""
    code = _NOT_CODE.sub(lambda m: b"\n" * m.group().count(b"\n"), head)
    return bool(_CPP_MARKER.search(code))


class HeaderOwnership:
    """The per-repository facts the rule needs, read once: whether the repo
    holds a C++ file (source or ``.hpp`` / ``.hxx``) and whether it holds an
    Objective-C++ ``.mm``."""

    def __init__(self, repo_root: Path) -> None:
        self.has_cpp = any(find_files(repo_root, _CPP_FILES))
        self.has_objcxx = not self.has_cpp and any(find_files(repo_root, ["*.mm"]))

    def owner(self, header: Path) -> HeaderOwner:
        return self.owner_of(header, header_facts(header))

    def owner_of(self, header: Path, facts: HeaderFacts) -> HeaderOwner:
        """The owner of ``header``, whose facts are ``facts``."""
        if facts.objc:
            return "objc"
        if self.has_cpp or (self.has_objcxx and _unmarked_holds_cpp(header)):
            return "cpp"
        return "c"


def headers_owned_by(repo_root: Path, lang: HeaderOwner) -> list[Path]:
    """The ``.h`` files ``lang``'s analyzer should parse."""
    ownership = HeaderOwnership(repo_root)
    return [h for h in find_files(repo_root, ["*.h"]) if ownership.owner(h) == lang]


def objcxx_headers(repo_root: Path) -> list[Path]:
    """The Objective-C++ headers: those ObjC owns that hold C++ too. ObjC
    owns them; the C++ analyzer reads them as well (module docstring)."""
    return cpp_headers(repo_root, owned=False)


def cpp_headers(repo_root: Path, *, owned: bool = True) -> list[Path]:
    """The ``.h`` files the C++ analyzer reads, from one decision per header:
    those it owns (when ``owned``), then the Objective-C++ ones, which ObjC
    owns and C++ reads as well."""
    ownership = HeaderOwnership(repo_root)
    mine: list[Path] = []
    objcxx: list[Path] = []
    for header in find_files(repo_root, ["*.h"]):
        facts = header_facts(header)
        owner = ownership.owner_of(header, facts)
        if owner == "cpp":
            mine.append(header)
        elif facts.objcxx:
            objcxx.append(header)
    return mine + objcxx if owned else objcxx
