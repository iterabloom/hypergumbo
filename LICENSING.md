<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Which files are under which license

Every file names its license in an SPDX line at the top. There are three:

| License | Files | Text |
| --- | --- | --- |
| **ODbL-1.0** (Open Database License) for the database, and **DbCL-1.0** (Database Contents License) for its individual entries; SPDX: `ODbL-1.0 AND LicenseRef-DbCL-1.0` | The shipped catalogue data: every `.yaml` file in hypergumbo-core's catalogue directories, `packages/hypergumbo-core/src/hypergumbo_core/{agent_instructions,cfg_nodes,dataflow_patterns,frameworks,function_summaries,io_primitives,io_primitives_overlays,library_signatures,taint_sanitizers,taint_sinks,taint_sources,url_folding}/` | [`ODbL-1.0.txt`](packages/hypergumbo-core/src/hypergumbo_core/ODbL-1.0.txt) and [`LicenseRef-DbCL-1.0.txt`](packages/hypergumbo-core/src/hypergumbo_core/LicenseRef-DbCL-1.0.txt), shipped inside the package |
| **MPL-2.0** | The tracker package, `packages/hypergumbo-tracker/` | [`packages/hypergumbo-tracker/LICENSE`](packages/hypergumbo-tracker/LICENSE) |
| **AGPL-3.0-or-later** | Everything else: all code, including the Python files that sit beside the catalogue data, and the documentation | [`LICENSE`](LICENSE) |

The catalogue data moved from AGPL-3.0-or-later to ODbL-1.0 on 2026-12-20
(owner ruling). The ODbL is written for databases: its share-alike applies
when a database derived from this one is used publicly, and it binds as a
contract as well as through copyright, which suits data whose copyright
protection is uncertain. Splitting by file, with each file's header naming its
license, keeps the terms of every file unambiguous. `scripts/license-headers`
checks the split.

The ODbL covers the database: the catalogue as a whole, its structure, and
taking a large part of it. It leaves the rights in each single entry to a
separate license, so the entries are under the Database Contents License
(DbCL-1.0), as OpenStreetMap does: whatever rights exist in an entry, such as
a long written note in a rule, are given on the same terms as the database.
The DbCL is not on the SPDX license list, so headers name it
`LicenseRef-DbCL-1.0`.

What `hypergumbo social` shares is catalogue data too, so its records are
offered the same way, the database under ODbL-1.0 and its contents under
DbCL-1.0 (ADR-0069).
