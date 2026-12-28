# SPDX-License-Identifier: AGPL-3.0-or-later
"""hypergumbo-social: share catalogue overlays without saying who you are.

WHAT IT DOES. A user signs a catalogue overlay (a framework pattern file, an
I/O primitive overlay, a taint row file, ...) with an ed25519 key that is the
whole of their identity, and publishes it over the onion router to the relays in their own
relay list. Each relay is a small program anyone can run
(:mod:`hypergumbo_social.relay`); it checks the envelope and commits it, in
batches, to a git repository it pushes to an ordinary clearnet mirror. A
reader clones every listed mirror whole, keeps every valid record in a local
store, and installs the overlays of the authors they follow, and those they
adopted or their policy admits, into their catalogue home as community-tier
files that can add detections but never vouch for anything. A reader can also
list plain Git repositories that hold such envelopes (Git sources), which are
read the same way and never published to.

A user can also publish an evidence record, a signed report of what one overlay
changed when ``dead-code-maybe`` ran on a repository
(:mod:`hypergumbo_social.evidence`), and a reader's policy may admit overlays on
such evidence (:mod:`hypergumbo_social.policy`). A reader's ``pull`` also honours
retractions, which withdraw overlays and evidence records signed by the same key
(:mod:`hypergumbo_social.envelope`).

WHY IT IS SHAPED THIS WAY. The onion router carries only writes, so its load
grows with the number of writers and not readers; readers fetch whole mirrors, so a fetch
says nothing about whom they follow; there is no official server, so no one
operator can take the network down or censor it. The plan behind it is
summarised in this package's README.

WHAT IMPORTING IT DOES: nothing. Importing a module of this package opens no
socket, starts no process, reads no key and writes no file; every one of
those happens only inside a command the user runs (a test pins it, because
supply-chain scanners treat install-time and import-time network activity as
a sign of malware).

HOW IT WRITES. Only through ``hypergumbo_core.safety_zones``, one wrapper per
kind of place: the user's catalogue home (``user_config_*``), the cache
(``cache_*``), a temporary directory (``tmp_artifact_*``) and a directory the
user named (``user_out_*``, the relay's store included). hypergumbo's check of
its own claims tells those places apart by the wrapper's name and reports any
raw write as one to an arbitrary path; ``test_write_zones.py`` refuses a raw
write here first. What git writes, as a child process, is outside this.
"""

__version__ = "0.1.0"
