<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Which files are under which license

Every file names its license in an SPDX line at the top. There are three:

| License | Files | Text |
| --- | --- | --- |
| **ODbL-1.0** (Open Database License) | The shipped catalogue data: every `.yaml` file in hypergumbo-core's catalogue directories, `packages/hypergumbo-core/src/hypergumbo_core/{agent_instructions,cfg_nodes,dataflow_patterns,frameworks,function_summaries,io_primitives,io_primitives_overlays,library_signatures,taint_sanitizers,taint_sinks,taint_sources,url_folding}/` | [`ODbL-1.0.txt`](packages/hypergumbo-core/src/hypergumbo_core/ODbL-1.0.txt), shipped inside the package |
| **MPL-2.0** | The tracker package, `packages/hypergumbo-tracker/` | [`packages/hypergumbo-tracker/LICENSE`](packages/hypergumbo-tracker/LICENSE) |
| **AGPL-3.0-or-later** | Everything else: all code, including the Python files that sit beside the catalogue data, and the documentation | [`LICENSE`](LICENSE) |

The catalogue data moved from AGPL-3.0-or-later to ODbL-1.0 on 2026-12-20
(owner ruling). The ODbL is written for databases: its share-alike applies
when a database derived from this one is used publicly, and it binds as a
contract as well as through copyright, which suits data whose copyright
protection is uncertain. Splitting by file, with each file's header naming its
license, keeps the terms of every file unambiguous. `scripts/license-headers`
checks the split.

What `hypergumbo social` shares is catalogue data too, so its records are
offered under ODbL-1.0 (ADR-0068).
